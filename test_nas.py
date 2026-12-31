"""Simulated SMB lifecycle tests; no actual NAS, SSH host or SD card required."""
import contextlib
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import app
import nas_storage as nas
import restore
from test_app import DATA, fake_cmd, settings_tar, settings_cmd

URL = "smb://nas.example/Backups"
OTHER = "smb://other.example/Backups"


class NasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "volumes" / "Backups"
        self.root.mkdir(parents=True)
        self.m = app.Manager(self.base / "state", self.base / "local", start=False)
        self.d = self.m.upsert({"name":"Test Pi", "host":"pi.example", "user":"pi", "keep":1})
        self.connected = True
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(app, "ssh_cmd", side_effect=fake_cmd))
        self.stack.enter_context(mock.patch.object(app, "MIN_FREE", 1))
        self.reconnect = self.stack.enter_context(mock.patch.object(nas, "connect"))
        original_stat = Path.stat
        original_mount = Path.is_mount
        # Filesystem boundary is simulated only at the mountpoint's parent;
        # writes, rename, listing, verification and directory descriptors are real.
        def stat_path(path, *args, **kwargs):
            result = original_stat(path, *args, **kwargs)
            if path == self.root.parent:
                fields = list(result)
                fields[2] += 1
                return os.stat_result(fields)
            return result
        def is_mount(path):
            return self.connected if path == self.root else original_mount(path)
        self.stack.enter_context(mock.patch.object(Path, "stat", stat_path))
        self.stack.enter_context(mock.patch.object(Path, "is_mount", is_mount))
        self.stack.enter_context(mock.patch.object(nas, "mounts",
            side_effect=lambda: {URL:[self.root]} if self.connected else {}))

    def configure(self):
        self.d = self.m.upsert({**self.m.get(self.d["id"]), "destination":"nas", "nas_url":URL})
        return self.d

    def job(self):
        self.m.enqueue(self.d["id"], "backup")
        self.m.run_job(self.m.q.get_nowait())
        return self.m.jobs[self.d["id"]]["stage"]

    def test_existing_local_then_nas_keeps_both_and_retention_per_destination(self):
        self.assertEqual(self.job(), "Complete")
        local = self.m.backups(self.d)[0]
        self.configure()
        self.assertEqual(self.job(), "Complete")
        self.assertEqual(self.job(), "Complete")
        rows = self.m.backups(self.d)
        self.assertEqual(len(rows), 2)
        self.assertEqual({b["location"] for b in rows}, {"local", URL})
        self.assertTrue(Path(local["path"]).is_file())
        network = next(b for b in rows if b["location"] == URL)
        self.assertEqual(gzip.decompress(Path(network["path"]).read_bytes()), DATA)
        self.assertEqual(self.m.source_path(self.d, network), Path(network["path"]))
        self.d = self.m.upsert({**self.d, "destination":"local"})
        self.assertEqual(len(self.m.backups(self.d)), 2)
        self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        self.assertEqual(len(self.m.backups(self.m.get(self.d["id"]))), 2)

    def both(self):
        self.d = self.m.upsert({**self.d, "destination":"both","nas_url":URL,
                                "keep":1,"nas_keep":2})
        return self.d

    def replicate(self):
        self.m.scheduler_tick()
        self.m.run_job(self.m.q.get_nowait())
        return self.m.jobs[self.d["id"]]["stage"]

    def test_libreelec_both_and_nas_only_retention(self):
        self.d = self.m.upsert({"name":"Kodi","host":"kodi.example","user":"root","platform":"libreelec",
                                "destination":"both","nas_url":URL,"keep":1,"nas_keep":1})
        data = settings_tar(self.base/"settings")
        source = self.base/"settings.tar"
        source.write_bytes(data)
        with mock.patch.object(app,"ssh_cmd",side_effect=settings_cmd(source)):
            self.assertEqual(self.job(),"Complete")
            self.assertEqual(self.replicate(),"Complete")
            self.assertEqual({row["location"] for row in self.m.backups(self.d)},{URL,"local"})
            self.configure()
            self.assertEqual(self.job(),"Complete")
        rows=self.m.backups(self.d)
        self.assertEqual(len(rows),2)
        for row in rows:
            self.assertTrue(row["file"].endswith(".tar.gz"))
            self.assertEqual(gzip.decompress(Path(row["path"]).read_bytes()),data)

    def test_dual_mode_one_image_and_independent_retention(self):
        self.both()
        for _ in range(3):
            self.assertEqual(self.job(), "Complete")
            self.assertEqual(len(self.m.pending_copies(self.d)), 1)
            with mock.patch.object(app,"remote_info",side_effect=AssertionError("Must not contact Pi")):
                self.assertEqual(self.replicate(), "Complete")
        rows=self.m.backups(self.d)
        self.assertEqual(sum(r["location"]=="local" for r in rows),1)
        self.assertEqual(sum(r["location"]==URL for r in rows),2)
        for row in rows:
            self.assertEqual(gzip.decompress(Path(row["path"]).read_bytes()),DATA)
        self.assertEqual(self.m.pending_copies(self.d),[])

    def test_dual_mode_offline_pending_survives_restart_and_retention(self):
        self.both()
        self.connected=False
        for _ in range(2):
            self.assertEqual(self.job(),"Complete")
        self.assertEqual(len(self.m.pending_copies(self.d)),2)
        self.assertEqual(self.replicate(),"Failed")
        self.assertEqual(len(self.m.backups(self.d,"local")),2)
        self.m=app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
        self.d=self.m.get(self.d["id"])
        self.assertEqual(len(self.m.pending_copies(self.d)),2)
        self.connected=True
        self.d["replication_retry_at"]=0
        self.assertEqual(self.replicate(),"Complete")
        self.assertEqual(self.replicate(),"Complete")
        self.assertEqual(len(self.m.backups(self.d,"local")),1)
        self.assertEqual(len(self.m.backups(self.d,URL)),2)

    def test_cancelled_replica_retains_local_and_defers_retry(self):
        self.both()
        self.assertEqual(self.job(),"Complete")
        self.m.scheduler_tick()
        self.m.action(self.d["id"],"cancel")
        self.m.run_job(self.m.q.get_nowait())
        self.assertEqual(self.m.jobs[self.d["id"]]["stage"],"Cancelled")
        self.assertEqual(len(self.m.pending_copies(self.d)),1)
        self.assertGreater(self.m.get(self.d["id"])["replication_retry_at"],0)

    def test_catalogue_counts_in_both_locations_and_disconnected(self):
        self.assertEqual(self.job(),"Complete")
        self.configure()
        self.assertEqual(self.job(),"Complete")
        self.d.pop("nas_history",None)  # migrated configuration still scans current NAS
        rows, reports=self.m.catalogue(self.d)
        self.assertEqual(len(rows),2)
        self.assertEqual({r["location"]:r["verified"] for r in reports},{"local":1,URL:1})
        local=self.m.folder(self.d)
        (local/app.backup_filename("Unlisted")).write_bytes(b"not verified")
        rows,reports=self.m.catalogue(self.d)
        self.assertEqual(reports[0]["image_files"],2)
        self.assertEqual(reports[0]["verified"],1)
        self.connected=False
        rows,reports=self.m.catalogue(self.d)
        self.assertEqual(len(rows),1)
        self.assertEqual(reports[1]["status"],"unavailable")
        self.assertFalse(self.m.snapshot()["storage"]["locations"][1]["online"])

    def test_replica_verification_failure_never_commits_nas_image(self):
        self.both()
        self.assertEqual(self.job(),"Complete")
        with mock.patch.object(app,"verify_image",side_effect=RuntimeError("checksum mismatch")):
            self.assertEqual(self.replicate(),"Failed")
        self.assertEqual(len(self.m.pending_copies(self.d)),1)
        self.assertEqual(self.m.backups(self.d,URL),[])
        self.assertFalse(list((self.root/"PiVault"/self.d["id"]).glob("*.partial")))

    def test_disconnected_share_no_local_fallback_and_retry_reconnect(self):
        self.configure()
        self.connected = False
        self.assertEqual(self.job(), "Failed")
        self.assertEqual(self.job(), "Failed")
        self.reconnect.assert_called_once_with(URL)
        self.assertFalse(self.m.folder(self.d).exists())
        self.assertFalse((self.root / "PiVault").exists())
        self.assertFalse(self.m.snapshot()["devices"][0]["destination_status"]["online"])
        self.connected = True
        self.assertEqual(self.job(), "Complete")

    def test_disconnect_during_verification_preserves_old_backup(self):
        self.configure()
        self.assertEqual(self.job(), "Complete")
        original = self.m.backups(self.d)[0]["path"]
        verify = app.verify_image
        def disconnect(*args):
            self.connected = False
            return verify(*args)
        with mock.patch.object(app, "verify_image", side_effect=disconnect):
            self.assertEqual(self.job(), "Failed")
        self.assertTrue(Path(original).exists())
        self.assertFalse(self.m.folder(self.d).exists())
        self.connected = True
        self.assertEqual(self.job(), "Complete")
        self.assertEqual(len(self.m.backups(self.d)), 1)
        self.assertFalse(list((self.root/"PiVault"/self.d["id"]).glob("*.partial")))

    def test_directory_replacement_cannot_redirect_pinned_writes(self):
        self.configure()
        with nas.ShareFolder(URL, self.d["id"], create=True) as folder:
            original = self.root.with_name("old")
            self.root.rename(original)
            self.root.mkdir()
            (self.root/"PiVault"/self.d["id"]).mkdir(parents=True)
            with self.assertRaises((OSError, RuntimeError)):
                with (folder/"wrong.img.gz").open("xb"):
                    pass
            self.assertFalse((self.root/"PiVault"/self.d["id"]/"wrong.img.gz").exists())

    def test_symlink_device_folder_rejected(self):
        self.configure()
        outside = self.base/"outside"
        outside.mkdir()
        (self.root/"PiVault").mkdir()
        (self.root/"PiVault"/self.d["id"]).symlink_to(outside, target_is_directory=True)
        self.assertEqual(self.job(), "Failed")
        self.assertEqual(list(outside.iterdir()), [])

    def test_offline_due_schedule_retries_after_mount(self):
        start = dt.datetime(2027,1,1,1,59)
        with mock.patch.object(app,"local_now",return_value=start):
            self.d=self.m.upsert({**self.d, "destination":"nas", "nas_url":URL, "enabled":True})
        due = dt.datetime(2027,1,1,2,0)
        self.connected=False
        with mock.patch.object(app,"local_now",return_value=due):
            self.m.scheduler_tick(due)
            self.m.run_job(self.m.q.get_nowait())
        self.assertEqual(self.m.jobs[self.d["id"]]["stage"],"Failed")
        self.connected=True
        retry = due+dt.timedelta(minutes=15)
        with mock.patch.object(app,"local_now",return_value=retry):
            self.m.scheduler_tick(retry)
            self.m.run_job(self.m.q.get_nowait())
        self.assertEqual(self.m.jobs[self.d["id"]]["stage"],"Complete")

    def test_restore_selects_correct_destination(self):
        self.configure()
        self.assertEqual(self.job(), "Complete")
        image=self.m.backups(self.d)[0]
        disk={"id":"disk5","registry":"123","size":len(DATA)+4096,"block":512,"name":"SD"}
        # Align the test image size for the protected restore API.
        disk.update(size=len(DATA)+4096,block=512)
        path=Path(image["path"])
        sidecar=path.with_name(path.name+".json")
        meta=json.loads(sidecar.read_text())
        meta["raw_bytes"]=512
        sidecar.write_text(json.dumps(meta))
        body={"device":self.d["id"],"file":image["file"],"location":URL,
              "disk":"disk5","registry":"123","confirm":"ERASE disk5"}
        with mock.patch.object(self.m.restore,"disks",return_value=[disk]), mock.patch.object(restore,"launch_terminal"):
            with self.assertRaises(ValueError):
                self.m.restore.prepare({**body,"location":"local"})
            result=self.m.restore.prepare(body)
            self.assertEqual(result["stage"],"Awaiting authorization")
            self.assertEqual(json.loads(self.m.restore.request.read_text())["image"],str(path))

    def test_protected_disk_check_recognises_only_confirmed_smb(self):
        image=self.root/"data"
        image.write_bytes(b"x")
        df="//user@nas.example/Backups 100 50 50 50% "+str(self.root)
        mount=("//user@nas.example/Backups on "+str(self.root)+" (smbfs, nodev)\n").encode()
        # The privileged detector only accepts /Volumes/... paths, unlike the fixture.
        with mock.patch.object(restore,"run",return_value=mount):
            self.assertFalse(restore.confirmed_smb_path(image,df))


class NasParsingTests(unittest.TestCase):
    def test_valid_url_and_mount_parser(self):
        self.assertEqual(nas.canonical_url("smb://NAS.Example/My%20Backups"),"smb://nas.example/My%20Backups")
        text="//user@nas.example/My%20Backups on /Volumes/My Backups (smbfs, nodev, nosuid)\n/dev/disk2 on /Volumes/USB (exfat, local)"
        self.assertEqual(nas.parse_mounts(text),{"smb://nas.example/My%20Backups":[Path("/Volumes/My Backups")]})
    def test_credentials_and_traversal_rejected(self):
        for url in ("smb://user:pass@nas.example/share","smb://nas.example","smb://nas.example/a/b",
                    "smb://nas.example/%2e%2e","smb://nas.example/a%2Fb","https://nas.example/a",
                    "smb://nas.example/a?q=x","smb://nas.example:445/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                nas.canonical_url(url)
    def test_privileged_restore_accepts_only_verified_smb_mount(self):
        from types import SimpleNamespace
        root=Path("/Volumes/Backups")
        image=root/"PiVault"/("a"*32)/"image.img.gz"
        line="//user@nas.example/Backups 100 50 50 50% /Volumes/Backups"
        mount=b"//user@nas.example/Backups on /Volumes/Backups (smbfs, nodev)\n"
        def stat_path(path, *args, **kwargs):
            return SimpleNamespace(st_dev=10 if path==root.parent else 20)
        with mock.patch.object(Path,"resolve",lambda path, **kwargs:path), \
             mock.patch.object(Path,"stat",stat_path), \
             mock.patch.object(Path,"is_symlink",return_value=False), \
             mock.patch.object(Path,"is_mount",return_value=True), \
             mock.patch.object(restore,"run",return_value=mount):
            self.assertTrue(restore.confirmed_smb_path(image,line))
            self.assertFalse(restore.confirmed_smb_path(image,"//other/share 100 50 50 50% /Volumes/Backups"))
            self.assertFalse(restore.confirmed_smb_path(Path("/tmp/image"),line))
            with mock.patch.object(Path,"is_mount",return_value=False):
                self.assertFalse(restore.confirmed_smb_path(image,line))
        with mock.patch.object(restore,"apfs_disks",return_value={"disk0"}), \
             mock.patch.object(restore,"run",return_value=("Filesystem 1024-blocks Used Available Capacity Mounted on\n"+line).encode()), \
             mock.patch.object(restore,"confirmed_smb_path",return_value=True):
            self.assertEqual(restore.protected_paths([image]),{"disk0"})
        with mock.patch.object(restore,"apfs_disks",return_value={"disk0"}), \
             mock.patch.object(restore,"run",return_value=("Filesystem 1024-blocks Used Available Capacity Mounted on\n"+line).encode()), \
             mock.patch.object(restore,"confirmed_smb_path",return_value=False):
            with self.assertRaises(ValueError):
                restore.protected_paths([image])

    def test_ambiguous_mount_rejected(self):
        with mock.patch.object(nas,"mounts",return_value={URL:[Path("/Volumes/A"),Path("/Volumes/B")]}):
            with self.assertRaises(RuntimeError):
                nas.mount_root(URL)
