import datetime as dt
import gzip
import hashlib
import io
import tarfile
import http.client
import http.server
import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import app

DATA = b"Raspberry Pi test data" * 10000

def fake_cmd(device, kind):
    if kind == "info":
        code = "print('test-pi\\t/dev/mmcblk0\\t"+str(len(DATA))+"')"
    else:
        code = "import sys;sys.stdout.buffer.write("+repr(DATA[:100])+"*"+str(len(DATA)//100)+")"
        # Produce exactly the same bytes on every test.
        code = "import sys;sys.stdout.buffer.write(b'Raspberry Pi test data'*10000)"
    return [sys.executable,"-c",code]

def settings_tar(storage):
    """Run the exact shipped remote archive function on a harmless fixture."""
    source = pathlib.Path(__file__).with_name("libreelec-setup.sh").read_text()
    helper = source.split("<<'HELPER'\n",1)[1].split("\nHELPER\n",1)[0]
    ns = {"__name__":"helper"}
    exec(compile(helper,"libreelec-helper","exec"),ns)
    for name in (".kodi", ".config", ".cache", ".ssh"):
        (storage/name).mkdir(parents=True,exist_ok=True)
        (storage/name/"setting").write_text(name)
    (storage/".kodi/addons/packages").mkdir(parents=True,exist_ok=True)
    (storage/".kodi/addons/packages/installer.zip").write_text("excluded")
    (storage/".config/pi-vault").mkdir(exist_ok=True)
    (storage/".config/pi-vault/helper").write_text("excluded")
    (storage/".cache/mounted").mkdir(exist_ok=True)
    (storage/".cache/mounted/movie").write_text("excluded")
    result = io.BytesIO()
    ns["archive_settings"](storage,result,{str(storage/".cache/mounted")})
    return result.getvalue()

def settings_cmd(datafile):
    def command(device, kind):
        if kind == "info":
            return [sys.executable,"-c","print('Kodi\\t/storage\\t0')"]
        return [sys.executable,"-c","import sys;sys.stdout.buffer.write(open(sys.argv[1],'rb').read())",str(datafile)]
    return command


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=pathlib.Path(self.tmp.name)
        self.m=app.Manager(root/"state",root/"backup",start=False)
        self.d=self.m.upsert({"name":"Homebridge","host":"192.168.0.50","user":"pi","port":22,"keep":2,"time":"02:00","enabled":False})
        self.i=self.d["id"]
        self.p=mock.patch.object(app,"ssh_cmd",side_effect=fake_cmd)
        self.p.start()
        self.free=mock.patch.object(app,"MIN_FREE",1)
        self.free.start()
    def tearDown(self):
        self.free.stop();self.p.stop();self.tmp.cleanup()
    def runjob(self,kind="backup"):
        self.m.enqueue(self.i,kind)
        identity=self.m.q.get_nowait()
        self.m.run_job(identity)
        return self.m.jobs[identity]["stage"]
    def power_request(self,kind):
        return {"id":self.i,"action":kind,"confirm":kind.upper()+" "+self.i}

    def test_libreelec_archive_stream_verification_retention_and_restore_protection(self):
        kodi = self.m.upsert({"name":"Kodi","host":"kodi.local","user":"root","platform":"libreelec","keep":1})
        self.i = kodi["id"]
        root = pathlib.Path(self.tmp.name)
        data = settings_tar(root/"storage")
        with tarfile.open(fileobj=io.BytesIO(data),mode="r:") as archive:
            names = archive.getnames()
            for name in (".kodi",".config",".cache"):
                self.assertIn("storage/"+name+"/setting",names)
            self.assertFalse(any("installer.zip" in n or ".ssh" in n or "pi-vault" in n or "mounted" in n for n in names))
        source = root/"test.tar"
        source.write_bytes(data)
        self.m.set_backup_preferences({"automatic_compaction":True})
        with mock.patch.object(app,"ssh_cmd",side_effect=settings_cmd(source)), mock.patch.object(self.m,"compact_backup") as compact:
            self.assertEqual(self.runjob("test"),"Complete")
            self.assertEqual(self.runjob(),"Complete")
            first = self.m.backups(kodi)[0]
            self.assertEqual(self.runjob(),"Complete")
            compact.assert_not_called()
        rows = self.m.backups(kodi)
        self.assertEqual(len(rows),1)
        self.assertFalse(pathlib.Path(first["path"]).exists())
        row = rows[0]
        self.assertTrue(row["file"].endswith(".tar.gz"))
        self.assertEqual(row["sha256_uncompressed"],hashlib.sha256(data).hexdigest())
        self.assertEqual(gzip.decompress(pathlib.Path(row["path"]).read_bytes()),data)
        with mock.patch.object(self.m.restore,"disks") as scan:
            with self.assertRaisesRegex(ValueError,"must be restored in LibreELEC"):
                self.m.restore.prepare({"device":self.i,"file":row["file"]})
            scan.assert_not_called()
        with self.assertRaises(ValueError):
            self.m.power_action(self.power_request("shutdown"))
        # A corrupt/non-TAR response can never replace the verified backup.
        source.write_bytes(b"not a tar")
        with mock.patch.object(app,"ssh_cmd",side_effect=settings_cmd(source)):
            self.assertEqual(self.runjob(),"Failed")
        self.assertEqual(self.m.backups(kodi),rows)

    def test_libreelec_requires_separate_key_and_account(self):
        self.p.stop()
        try:
            kodi={"name":"Kodi","host":"kodi.local","user":"root","port":22,"platform":"libreelec"}
            self.assertIn("pi-vault-libreelec_ed25519"," ".join(app.ssh_cmd(kodi,"info")))
            self.assertEqual(app.ssh_cmd(kodi,"image")[-1],"libreelec-backup")
            self.assertEqual(app.ssh_cmd(self.d,"image")[-1],"image")
            with self.assertRaises(ValueError): app.ssh_cmd(kodi,"shutdown")
            with self.assertRaises(ValueError): self.m.upsert({**kodi,"user":"pi"})
            with self.assertRaises(ValueError): self.m.upsert({**self.d,"user":"root","platform":"libreelec"})
        finally:
            self.p.start()

    def test_power_confirmation_and_global_job_lockout(self):
        for raw in ({**self.power_request("reboot"),"confirm":"no"},self.power_request("shell"),{**self.power_request("shutdown"),"extra":1}):
            with self.assertRaises(ValueError):self.m.power_action(raw)
        with mock.patch.object(self.m.restore,"busy",return_value=True):
            with self.assertRaises(ValueError):self.m.power_action(self.power_request("shutdown"))
        other=self.m.upsert({"name":"Other","host":"192.168.0.51","user":"pi","port":22,"keep":2,"enabled":False})
        self.m.enqueue(other["id"],"backup")
        with self.assertRaises(ValueError):self.m.power_action(self.power_request("reboot"))
        self.assertNotIn(self.i,self.m.jobs)

    def test_shutdown_only_one_request_and_no_schedule_changes(self):
        self.m.power_action(self.power_request("shutdown"))
        with self.assertRaises(ValueError):self.m.action(self.i,"cancel")
        with self.assertRaises(ValueError):self.m.power_action(self.power_request("shutdown"))
        before=dict(self.m.get(self.i))
        with mock.patch.object(app,"power_boot_id",return_value="boot") as boot,mock.patch.object(app,"power_exchange",return_value="PIVAULT_POWER_ACCEPTED") as exchange:
            self.m.run_job(self.m.q.get_nowait())
        boot.assert_called_once()
        exchange.assert_called_once_with(mock.ANY,"shutdown")
        self.assertEqual(self.m.jobs[self.i]["stage"],"Complete")
        self.assertIn("Shutdown accepted",self.m.jobs[self.i]["message"])
        self.assertEqual(before,self.m.get(self.i))

    def test_reboot_checks_new_boot_id_and_does_not_repeat_command(self):
        self.m.power_action(self.power_request("reboot"))
        with mock.patch.object(app,"power_boot_id",side_effect=["old",RuntimeError("offline"),"old","new"]),mock.patch.object(app,"power_exchange",return_value="PIVAULT_POWER_ACCEPTED") as exchange,mock.patch.object(app.time,"sleep"):
            self.m.run_job(self.m.q.get_nowait())
        exchange.assert_called_once_with(mock.ANY,"reboot")
        self.assertEqual(self.m.jobs[self.i]["stage"],"Complete")
        self.assertIn("Reboot verified",self.m.jobs[self.i]["message"])

    def test_legacy_helper_does_not_send_power_command(self):
        self.m.power_action(self.power_request("shutdown"))
        with mock.patch.object(app,"power_boot_id",side_effect=RuntimeError("unsupported")),mock.patch.object(app,"power_exchange") as exchange:
            self.m.run_job(self.m.q.get_nowait())
        exchange.assert_not_called()
        self.assertEqual(self.m.jobs[self.i]["stage"],"Failed")
        self.assertIn("Connect a Raspberry Pi",self.m.jobs[self.i]["message"])

    def test_unconfirmed_power_request_is_not_repeated(self):
        self.m.power_action(self.power_request("reboot"))
        with mock.patch.object(app,"power_boot_id",return_value="old"),mock.patch.object(app,"power_exchange",side_effect=RuntimeError("connection closed")) as exchange:
            self.m.run_job(self.m.q.get_nowait())
        exchange.assert_called_once_with(mock.ANY,"reboot")
        self.assertEqual(self.m.jobs[self.i]["stage"],"Failed")
        self.assertIn("not confirmed",self.m.jobs[self.i]["message"])

    def test_pi_helper_power_opt_in_lock_and_pending_guard(self):
        # Extract the installed helper and redirect ALL power-related paths
        # and commands to a temporary sandbox. Never invoke real systemctl.
        import os,subprocess
        with tempfile.TemporaryDirectory() as work:
            root=pathlib.Path(work)
            helper=(pathlib.Path(__file__).parent/"pi-setup.sh").read_text().split("<<'HELPER'\n",1)[1].split("\nHELPER\n",1)[0]
            helper=helper.replace("PATH=/usr/sbin:/usr/bin:/sbin:/bin",f'PATH="{root}:/usr/bin:/bin"')
            for original,new in {"/etc/pi-vault-power":str(root/"enabled"),"/proc/sys/kernel/random/boot_id":str(root/"boot-id"),"/run/lock/pi-vault-backup.lock":str(root/"lock"),"/run/pi-vault-power-pending":str(root/"pending")}.items():
                helper=helper.replace(original,new)
            (root/"enabled").mkdir()
            (root/"boot-id").write_text("test-boot\n")
            (root/"helper").write_text(helper)
            (root/"flock").write_text('#!/bin/bash\n[ "$PIVAULT_TEST_LOCK" != busy ]\n')
            (root/"systemctl").write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$PIVAULT_TEST_LOG"\n')
            for name in ("flock","systemctl"):
                (root/name).chmod(0o700)
            env={**os.environ,"SUDO_USER":"pi","PIVAULT_TEST_LOG":str(root/"log"),"PIVAULT_TEST_LOCK":"free"}
            def call(action,**extra):
                return subprocess.run(["/bin/bash",str(root/"helper"),action],env={**env,**extra},capture_output=True,text=True)
            self.assertNotEqual(call("shutdown").returncode,0)
            self.assertFalse((root/"log").exists())
            (root/"enabled"/"pi").touch()
            self.assertEqual(call("power-status").stdout.strip(),"test-boot")
            self.assertNotEqual(call("reboot",PIVAULT_TEST_LOCK="busy").returncode,0)
            self.assertFalse((root/"log").exists())
            self.assertEqual(call("shutdown").stdout.strip(),"PIVAULT_POWER_ACCEPTED")
            self.assertEqual((root/"log").read_text().splitlines(),["--no-block","poweroff"])
            self.assertNotEqual(call("reboot").returncode,0)
            self.assertEqual((root/"log").read_text().splitlines(),["--no-block","poweroff"])

    def test_ssh_fixed_allowlist(self):
        self.p.stop()
        try:
            for kind in ("info","image","power-status","reboot","shutdown"):
                self.assertEqual(app.ssh_cmd(self.d,kind)[-1],kind)
            with self.assertRaises(ValueError):app.ssh_cmd(self.d,"reboot; whoami")
        finally:
            self.p.start()

    def test_default_backup_skips_compaction_but_verifies_original(self):
        self.assertFalse(self.m.snapshot()["backup_preferences"]["automatic_compaction"])
        with mock.patch.object(self.m,"compact_backup") as compact, mock.patch.object(app,"verify_image",wraps=app.verify_image) as verify:
            self.assertEqual(self.runjob(),"Complete")
            compact.assert_not_called()
            verify.assert_called_once()
        image=self.m.backups(self.d)[0]
        self.assertEqual(image["raw_bytes"],len(DATA))
        self.assertEqual(image["sha256_uncompressed"],hashlib.sha256(DATA).hexdigest())
        self.assertEqual(gzip.decompress((self.m.folder(self.d)/image["file"]).read_bytes()),DATA)
        self.assertTrue(image["verified"])

    def test_opt_in_and_opt_out_persist(self):
        self.m.set_backup_preferences({"automatic_compaction":True})
        reloaded=app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
        self.assertTrue(reloaded.snapshot()["backup_preferences"]["automatic_compaction"])
        with mock.patch.object(self.m,"compact_backup",wraps=self.m.compact_backup) as compact:
            self.assertEqual(self.runjob(),"Complete")
            compact.assert_called_once()
        self.m.set_backup_preferences({"automatic_compaction":False})
        reloaded=app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
        self.assertFalse(reloaded.snapshot()["backup_preferences"]["automatic_compaction"])
        with mock.patch.object(self.m,"compact_backup") as compact:
            self.assertEqual(self.runjob(),"Complete")
            compact.assert_not_called()

    def test_preferences_reject_non_boolean_and_preserve_saved_value(self):
        self.m.set_backup_preferences({"automatic_compaction":True})
        for raw in ({}, {"automatic_compaction":"false"}, {"automatic_compaction":1}, {"automatic_compaction":None}, {"automatic_compaction":False,"other":True}):
            with self.assertRaises(ValueError):
                self.m.set_backup_preferences(raw)
        self.assertTrue(self.m.preferences["automatic_compaction"])
        self.assertEqual(json.loads(self.m.preferences_path.read_text()),{"automatic_compaction":True})
        with mock.patch.object(app,"atomic_json",side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.m.set_backup_preferences({"automatic_compaction":False})
        self.assertTrue(self.m.preferences["automatic_compaction"])

    def test_invalid_preference_file_defaults_to_off(self):
        for contents in ("not json", "[]", '{"automatic_compaction":"true"}'):
            self.m.preferences_path.write_text(contents)
            other=app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
            self.assertFalse(other.preferences["automatic_compaction"])

    def test_compaction_replaces_only_verified_derivative(self):
        folder=self.m.folder(self.d);folder.mkdir(exist_ok=True)
        raw=b"A"*20480
        reduced=b"B"*19456
        tmp=folder/"source.img.gz.partial"
        tmp.write_bytes(gzip.compress(raw))
        original=tmp.read_bytes()
        digest=hashlib.sha256(raw).hexdigest()
        def prepare(req,work,emit,**kwargs):
            self.assertEqual(tmp.read_bytes(),original)
            self.assertEqual(req["disk"]["size"],19456)
            fit=pathlib.Path(work)/"fitted.img.gz"
            fit.write_bytes(gzip.compress(reduced))
            return {"image":str(fit),"bytes":len(reduced),"compressed":fit.stat().st_size,
                    "sha256":hashlib.sha256(reduced).hexdigest()}
        with mock.patch.object(app,"GIB",1024),mock.patch("shrink.tools_available",return_value=True),mock.patch("shrink.prepare_image",side_effect=prepare):
            n,sha,meta=self.m.compact_backup(self.d,tmp,folder,len(raw),digest,threading.Event(),lambda *args:None)
        self.assertEqual(n,len(reduced))
        self.assertEqual(sha,hashlib.sha256(reduced).hexdigest())
        self.assertTrue(meta["compacted"])
        self.assertEqual(meta["original_raw_bytes"],len(raw))
        self.assertEqual(gzip.decompress(tmp.read_bytes()),reduced)
        self.assertEqual(list(folder.iterdir()),[tmp])

    def test_compaction_verification_failure_preserves_full_image(self):
        folder=self.m.folder(self.d);folder.mkdir(exist_ok=True)
        raw=b"A"*20480
        tmp=folder/"source.img.gz.partial";tmp.write_bytes(gzip.compress(raw))
        original=tmp.read_bytes();digest=hashlib.sha256(raw).hexdigest()
        def prepare(req,work,emit,**kwargs):
            fit=pathlib.Path(work)/"fitted.img.gz"
            fit.write_bytes(gzip.compress(b"B"*19456))
            return {"image":str(fit),"bytes":19456,"compressed":fit.stat().st_size,"sha256":"0"*64}
        with mock.patch.object(app,"GIB",1024),mock.patch("shrink.tools_available",return_value=True),mock.patch("shrink.prepare_image",side_effect=prepare):
            n,sha,meta=self.m.compact_backup(self.d,tmp,folder,len(raw),digest,threading.Event(),lambda *args:None)
        self.assertEqual((n,sha),(len(raw),digest))
        self.assertFalse(meta["compacted"])
        self.assertEqual(tmp.read_bytes(),original)
        self.assertEqual(list(folder.iterdir()),[tmp])

    def test_compaction_cancel_keeps_original_until_job_cleanup(self):
        folder=self.m.folder(self.d);folder.mkdir(exist_ok=True)
        raw=b"A"*20480;tmp=folder/"source.img.gz.partial";tmp.write_bytes(gzip.compress(raw))
        original=tmp.read_bytes();stop=threading.Event()
        def prepare(req,work,emit,check,**kwargs):
            stop.set();check()
        with mock.patch.object(app,"GIB",1024),mock.patch("shrink.tools_available",return_value=True),mock.patch("shrink.prepare_image",side_effect=prepare):
            with self.assertRaises(app.Cancelled):
                self.m.compact_backup(self.d,tmp,folder,len(raw),hashlib.sha256(raw).hexdigest(),stop,lambda *args:None)
        self.assertEqual(tmp.read_bytes(),original)
        self.assertEqual(list(folder.iterdir()),[tmp])

    def test_bulk_backup_defaults_and_legacy_settings(self):
        self.assertIs(self.d["include_in_backup_all"], True)
        # Existing Beta 7 configurations do not contain this field.
        self.d.pop("include_in_backup_all")
        self.m.save()
        self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        self.assertIs(self.m.snapshot()["devices"][0]["include_in_backup_all"], True)
        self.assertEqual(self.m.backup_all(), 1)
        self.assertEqual(self.m.q.get_nowait(), self.i)

    def test_bulk_exclusion_persists_and_skips_active_devices(self):
        excluded = self.m.upsert({**self.d, "include_in_backup_all": False})
        legacy_edit = {k:v for k,v in excluded.items() if k != "include_in_backup_all"}
        self.assertIs(self.m.upsert({**legacy_edit, "keep": 3})["include_in_backup_all"], False)
        included = self.m.upsert({"name":"Other Pi", "host":"other.example", "user":"pi"})
        busy = self.m.upsert({"name":"Busy Pi", "host":"busy.example", "user":"pi"})
        self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        self.assertIs(self.m.get(self.i)["include_in_backup_all"], False)
        self.m.enqueue(busy["id"], "test")
        self.assertEqual(self.m.q.get_nowait(), busy["id"])
        self.assertEqual(self.m.backup_all(), 1)
        self.assertEqual(self.m.q.get_nowait(), included["id"])
        self.assertFalse(self.m.is_active(self.i))
        self.assertEqual(self.m.backup_all(), 0)
        self.assertTrue(self.m.q.empty())

    def test_exclusion_does_not_block_individual_backup_or_test(self):
        self.m.upsert({**self.d, "include_in_backup_all": False})
        self.assertEqual(self.m.backup_all(), 0)
        self.assertEqual(self.runjob("test"), "Complete")
        self.assertEqual(self.runjob("backup"), "Complete")
        self.assertEqual(len(self.m.backups(self.m.get(self.i))), 1)
        self.m.upsert({**self.m.get(self.i), "include_in_backup_all": True})
        self.assertEqual(self.m.backup_all(), 1)

    def test_exclusion_does_not_change_schedule_or_block_due_backup(self):
        before = dt.datetime(2026, 1, 1, 1, 59)
        d = self.configure_schedule(before)
        due = d["schedule_due"]
        with mock.patch.object(app, "local_now", return_value=before):
            d = self.m.upsert({**d, "include_in_backup_all": False})
        self.assertEqual(d["schedule_due"], due)
        self.m.scheduler_tick(dt.datetime(2026, 1, 1, 2, 0))
        self.assertEqual(self.m.q.get_nowait(), self.i)
        self.assertTrue(self.m.jobs[self.i]["automatic"])

    def test_bulk_protects_active_restore_and_validates_boolean(self):
        for invalid in ("false", 1, None):
            with self.assertRaises(ValueError):
                self.m.upsert({**self.d, "include_in_backup_all": invalid})
        with mock.patch.object(self.m.restore, "busy", return_value=True):
            with self.assertRaises(ValueError):
                self.m.backup_all()
        self.assertTrue(self.m.q.empty())
        self.assertIs(self.m.get(self.i)["include_in_backup_all"], True)

    def test_backup(self):
        self.assertEqual(self.runjob(),"Complete")
        backups=self.m.backups(self.d)
        self.assertEqual(len(backups),1)
        b=backups[0]
        self.assertEqual(b["sha256_uncompressed"],hashlib.sha256(DATA).hexdigest())
        self.assertEqual(gzip.decompress((self.m.folder(self.d)/b["file"]).read_bytes()),DATA)
    def test_readable_filename_and_dates(self):
        stamp = dt.datetime(2026, 12, 25, 3, 0, 0, 123456, tzinfo=dt.timezone.utc)
        for label, prefix in [("Homebridge", "Homebridge"), ("Pi-hole upstairs", "Pi-hole-upstairs"),
                              ("../Pí / ♡", "Pi"), ("你好", "Raspberry-Pi"), ("a"*80, "a"*60)]:
            name = app.backup_filename(label, stamp)
            self.assertTrue(name.startswith(prefix + "_2026-12-25_03-00-00-123456Z-"))
            self.assertEqual(app.backup_file_time(name), stamp)
            self.assertNotIn("/", name)
            self.assertNotEqual(name, app.backup_filename(label, stamp))
        self.assertEqual(app.backup_file_time("20261225T030000123456Z-deadbeef.img.gz"), stamp)
        with self.assertRaises(ValueError):
            app.backup_file_time("../20261225T030000123456Z-deadbeef.img.gz")
        self.assertEqual(self.runjob(), "Complete")
        image = self.m.backups(self.d)[0]
        self.assertTrue(image["file"].startswith("Homebridge_"))
        self.assertEqual(image["device_name"], "Homebridge")

    def add_fixture(self, filename, name="Old Name", verified=True):
        folder = self.m.folder(self.d)
        folder.mkdir(exist_ok=True)
        path = folder / filename
        path.write_bytes(gzip.compress(DATA))
        meta = {"file": filename, "device_id": self.i, "device_name": name,
                "verified": verified, "raw_bytes": len(DATA),
                "compressed_bytes": path.stat().st_size,
                "sha256_uncompressed": hashlib.sha256(DATA).hexdigest(),
                "created": app.backup_file_time(filename).isoformat()}
        sidecar = path.with_name(path.name+".json")
        sidecar.write_text(json.dumps(meta))
        return path, sidecar

    def test_mixed_formats_sort_and_retention(self):
        legacy, sidecar = self.add_fixture("20260102T030000123456Z-12345678.img.gz")
        old, old_json = self.add_fixture("Zebra_2026-01-01_03-00-00-123456Z-12345678.img.gz")
        new, _ = self.add_fixture("Alpha_2026-01-03_03-00-00-123456Z-12345678.img.gz")
        bad, _ = self.add_fixture("Invalid_2026-01-04_03-00-00-123456Z-12345678.img.gz", verified=False)
        old_content, old_meta = legacy.read_bytes(), sidecar.read_bytes()
        self.assertEqual([x["file"] for x in self.m.backups(self.d)], [new.name,legacy.name,old.name])
        self.assertEqual(self.m.backups(self.d)[1]["device_name"],"Old Name")
        # Reloading and listing must never rename or rewrite legacy data.
        self.m = app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
        self.assertEqual(legacy.read_bytes(),old_content)
        self.assertEqual(sidecar.read_bytes(),old_meta)
        self.assertEqual(self.m.prune(self.d),[])
        self.assertFalse(old.exists())
        self.assertFalse(old_json.exists())
        self.assertTrue(new.exists() and legacy.exists() and bad.exists())

    def test_interrupted_cleanup_preserves_finished_and_unrelated_files(self):
        good, sidecar = self.add_fixture("20260102T030000123456Z-12345678.img.gz")
        folder = good.parent
        old_partial=folder/"20260103T030000123456Z-12345678.img.gz.partial"
        new_partial=folder/"Homebridge_2026-01-04_03-00-00-123456Z-12345678.img.gz.partial"
        arbitrary=folder/"unrelated.img.gz.partial"
        orphan=folder/"Homebridge_2026-01-05_03-00-00-123456Z-12345678.img.gz"
        matching=folder/(good.name+".partial")
        for path in (old_partial,new_partial,arbitrary,orphan,matching):
            path.write_bytes(b"partial")
        link=folder/"20260106T030000123456Z-12345678.img.gz.partial"
        link.symlink_to(good)
        self.m.cleanup_interrupted_backups()
        self.assertFalse(old_partial.exists() or new_partial.exists())
        for path in (good,sidecar,arbitrary,orphan,matching,link):
            self.assertTrue(path.exists())
        self.assertEqual([b["file"] for b in self.m.backups(self.d)],[good.name])
        self.assertEqual(sum(e["stage"]=="Interrupted" for e in self.m.events),2)

    def test_verification_failure_never_prunes_existing_images(self):
        self.assertEqual(self.runjob(),"Complete")
        self.assertEqual(self.runjob(),"Complete")
        names=[b["file"] for b in self.m.backups(self.d)]
        with mock.patch.object(app,"verify_image",side_effect=RuntimeError("Verification failed")):
            self.assertEqual(self.runjob(),"Failed")
        self.assertEqual([b["file"] for b in self.m.backups(self.d)],names)
        self.assertEqual(list(self.m.folder(self.d).glob("*.partial")),[])

    def test_retention_and_failed_preservation(self):
        for _ in range(3):
            self.assertEqual(self.runjob(),"Complete")
        backup_ids=[b["file"] for b in self.m.backups(self.d)]
        self.assertEqual(len(backup_ids),2)
        def fail(d,k):
            return fake_cmd(d,k) if k=="info" else [sys.executable,"-c","import sys;sys.stdout.write('partial');sys.exit(5)"]
        with mock.patch.object(app,"ssh_cmd",side_effect=fail):
            self.assertEqual(self.runjob(),"Failed")
        self.assertEqual([b["file"] for b in self.m.backups(self.d)],backup_ids)
        self.assertEqual(list(self.m.folder(self.d).glob("*.partial")),[])
    def test_truncated_even_with_success_exit(self):
        def trunc(d,k):
            return fake_cmd(d,k) if k=="info" else [sys.executable,"-c","print('short')"]
        with mock.patch.object(app,"ssh_cmd",side_effect=trunc):
            self.assertEqual(self.runjob(),"Failed")
        self.assertIn("Incomplete image",self.m.jobs[self.i]["message"])
    def test_full_length_failed_exit(self):
        def fail(d,k):
            cmd=fake_cmd(d,k)
            if k=="image":cmd[-1]+=";sys.exit(7)"
            return cmd
        with mock.patch.object(app,"ssh_cmd",side_effect=fail):
            self.assertEqual(self.runjob(),"Failed")
        self.assertEqual(self.m.backups(self.d),[])
    def test_oversized(self):
        def over(d,k):
            cmd=fake_cmd(d,k)
            if k=="image":cmd[-1]+=";sys.stdout.buffer.write(b'x')"
            return cmd
        with mock.patch.object(app,"ssh_cmd",side_effect=over):
            self.assertEqual(self.runjob(),"Failed")
        self.assertIn("more data",self.m.jobs[self.i]["message"])
    def test_verification_rejects_bad_hash(self):
        path=self.m.backup_dir/"test.gz"
        path.write_bytes(gzip.compress(DATA))
        with self.assertRaises(RuntimeError):
            app.verify_image(path,len(DATA),"0"*64,lambda *a:None,threading.Event())
    def test_verification_rejects_corrupt_gzip(self):
        path=self.m.backup_dir/"bad.gz"
        path.write_bytes(gzip.compress(DATA)[:-5])
        with self.assertRaises((EOFError,OSError)):
            app.verify_image(path,len(DATA),hashlib.sha256(DATA).hexdigest(),lambda *a:None,threading.Event())
    def test_cancel(self):
        self.m.enqueue(self.i,"backup")
        self.m.action(self.i,"cancel")
        self.m.run_job(self.m.q.get_nowait())
        self.assertEqual(self.m.jobs[self.i]["stage"],"Cancelled")
        self.assertEqual(self.m.backups(self.d),[])
    def wait_for(self, condition, seconds=4):
        deadline=time.monotonic()+seconds
        while not condition():
            if time.monotonic()>=deadline:
                self.fail("Timed out waiting for job stage")
            time.sleep(.02)

    def test_cancel_during_stalled_connection(self):
        def slow(d,k):
            return [sys.executable,"-c","import time; time.sleep(30)"]
        with mock.patch.object(app,"ssh_cmd",side_effect=slow):
            t=threading.Thread(target=self.runjob,daemon=True);t.start()
            self.wait_for(lambda:self.m.jobs.get(self.i,{}).get("stage")=="Connecting")
            self.m.action(self.i,"cancel")
            t.join(4)
            self.assertFalse(t.is_alive())
        self.assertEqual(self.m.jobs[self.i]["stage"],"Cancelled")
        self.assertEqual(self.m.backups(self.d),[])

    def test_cancel_during_stalled_image_preserves_verified_backups(self):
        self.assertEqual(self.runjob(),"Complete")
        self.assertEqual(self.runjob(),"Complete")
        original=[b["file"] for b in self.m.backups(self.d)]
        def slow(d,k):
            return fake_cmd(d,k) if k=="info" else [sys.executable,"-c","import sys,time;sys.stdout.buffer.write(b'x'*1024);sys.stdout.flush();time.sleep(30)"]
        with mock.patch.object(app,"ssh_cmd",side_effect=slow):
            t=threading.Thread(target=self.runjob,daemon=True);t.start()
            self.wait_for(lambda:bool(list(self.m.folder(self.d).glob("*.partial"))))
            self.m.action(self.i,"cancel")
            self.assertTrue(self.m.jobs[self.i]["cancel_requested"])
            t.join(4)
            self.assertFalse(t.is_alive())
        self.assertEqual(self.m.jobs[self.i]["stage"],"Cancelled")
        self.assertEqual([b["file"] for b in self.m.backups(self.d)],original)
        self.assertEqual(list(self.m.folder(self.d).glob("*.partial")),[])

    def test_cancel_during_verification_and_finish_boundary(self):
        self.assertEqual(self.runjob(),"Complete")
        original=[b["file"] for b in self.m.backups(self.d)]
        entered=threading.Event()
        def verify(path,total,digest,update,stop):
            entered.set()
            if stop.wait(4):raise app.Cancelled("Verification cancelled")
            raise RuntimeError("Cancel not received")
        with mock.patch.object(app,"verify_image",side_effect=verify):
            t=threading.Thread(target=self.runjob,daemon=True);t.start()
            self.assertTrue(entered.wait(4))
            self.m.action(self.i,"cancel")
            t.join(4)
            self.assertFalse(t.is_alive())
        self.assertEqual(self.m.jobs[self.i]["stage"],"Cancelled")
        self.assertEqual([b["file"] for b in self.m.backups(self.d)],original)
        self.assertEqual(list(self.m.folder(self.d).glob("*.partial")),[])
        self.m.enqueue(self.i,"backup")
        self.m.update(self.i,"Finishing")
        with self.assertRaisesRegex(ValueError,"verified image"):
            self.m.action(self.i,"cancel")
        self.assertFalse(self.m.jobs[self.i]["stop"].is_set())

    def test_cancel_stream(self):
        target=self.m.backup_dir/"cancel.partial"
        stop=threading.Event()
        stop.set()
        with self.assertRaises(app.Cancelled):
            app.read_image(self.d,target,len(DATA),lambda *a:None,stop,self.m.backup_dir)
    def test_test_connection(self):
        self.assertEqual(self.runjob("test"),"Complete")
        self.assertEqual(self.m.get(self.i)["info"]["disk"],"/dev/mmcblk0")
    def configure_schedule(self, when, **kwargs):
        with mock.patch.object(app, "local_now", return_value=when):
            return self.m.upsert({**self.m.get(self.i), "enabled": True, **kwargs})

    def scheduled_job(self, current):
        with mock.patch.object(app, "local_now", return_value=current):
            self.m.run_job(self.m.q.get_nowait())

    def test_schedule_only_once(self):
        morning = dt.datetime(2026, 12, 22, 1, 59)
        self.configure_schedule(morning)
        self.m.scheduler_tick(morning)
        self.assertTrue(self.m.q.empty())
        self.m.scheduler_tick(morning.replace(hour=3))
        self.assertEqual(self.m.q.qsize(), 1)
        self.scheduled_job(morning.replace(hour=3))
        self.m.scheduler_tick(morning.replace(hour=4))
        self.assertTrue(self.m.q.empty())
        self.assertEqual(app.due_datetime(self.m.get(self.i)), dt.datetime(2026, 12, 23, 2))

    def test_weekly_day_and_missed_backup(self):
        # Monday 09:30, missed while the Mac was off for several weeks.
        start = dt.datetime(2026, 12, 22, 10)
        d = self.configure_schedule(start, frequency="weekly", weekday=0, time="09:30")
        self.assertEqual(app.due_datetime(d), dt.datetime(2026, 12, 28, 9, 30))
        later = dt.datetime(2027, 1, 14, 10)
        # Restart must recover the missed date, not set it to next week.
        self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        self.m.scheduler_tick(later)
        self.assertEqual(self.m.q.qsize(), 1)
        self.m.scheduler_tick(later)
        self.assertEqual(self.m.q.qsize(), 1)
        self.scheduled_job(later)
        self.assertEqual(app.due_datetime(self.m.get(self.i)), dt.datetime(2027, 1, 18, 9, 30))
        self.m.scheduler_tick(later)
        self.assertTrue(self.m.q.empty())

    def test_monthly_short_month_and_leap_year(self):
        d = self.configure_schedule(dt.datetime(2027, 1, 30), frequency="monthly", month_day=31, time="03:30")
        self.assertEqual(app.due_datetime(d), dt.datetime(2027, 1, 31, 3, 30))
        self.assertEqual(app.next_occurrence(d, dt.datetime(2027, 1, 31, 3, 30)), dt.datetime(2027, 2, 28, 3, 30))
        self.assertEqual(app.next_occurrence(d, dt.datetime(2028, 1, 31, 3, 30)), dt.datetime(2028, 2, 29, 3, 30))
        self.assertEqual(app.next_occurrence(d, dt.datetime(2027, 12, 31, 3, 30)), dt.datetime(2028, 1, 31, 3, 30))

    def test_failed_scheduled_backup_retries_after_restart(self):
        t = dt.datetime(2026, 12, 23, 1, 59)
        self.configure_schedule(t)
        due = t.replace(hour=2, minute=0)
        self.m.scheduler_tick(due)
        with mock.patch.object(app, "remote_info", side_effect=RuntimeError("Pi offline")):
            self.scheduled_job(due)
        d = self.m.get(self.i)
        self.assertEqual(app.due_datetime(d), due)
        self.assertEqual(d["schedule_retry_at"], due.timestamp() + app.RETRY_SECONDS)
        self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        self.m.scheduler_tick(due + dt.timedelta(minutes=14))
        self.assertTrue(self.m.q.empty())
        retry = due + dt.timedelta(minutes=15)
        self.m.scheduler_tick(retry)
        self.assertEqual(self.m.q.qsize(), 1)
        self.scheduled_job(retry)
        self.assertEqual(app.due_datetime(self.m.get(self.i)), due + dt.timedelta(days=1))
        self.assertNotIn("schedule_retry_at", self.m.get(self.i))

    def test_restore_defers_due_job(self):
        t = dt.datetime(2026, 12, 23, 1, 59)
        self.configure_schedule(t)
        due = t.replace(hour=2, minute=0)
        with mock.patch.object(self.m.restore, "busy", return_value=True):
            self.m.scheduler_tick(due)
            self.assertTrue(self.m.q.empty())
        self.m.scheduler_tick(due + dt.timedelta(hours=1))
        self.assertEqual(self.m.q.qsize(), 1)

    def test_cancel_skips_occurrence_only(self):
        t = dt.datetime(2026, 12, 23, 1, 59)
        self.configure_schedule(t)
        due = t.replace(hour=2, minute=0)
        self.m.scheduler_tick(due)
        self.m.action(self.i, "cancel")
        self.scheduled_job(due)
        self.assertEqual(app.due_datetime(self.m.get(self.i)), due + dt.timedelta(days=1))
        self.m.scheduler_tick(due + dt.timedelta(hours=1))
        self.assertTrue(self.m.q.empty())
        self.m.scheduler_tick(due + dt.timedelta(days=1))
        self.assertEqual(self.m.q.qsize(), 1)

    def test_manual_backup_fulfils_due_but_test_connection_does_not(self):
        t = dt.datetime(2026, 12, 23, 1, 59)
        self.configure_schedule(t)
        due = t.replace(hour=2, minute=0)
        self.m.action(self.i, "test")
        self.scheduled_job(due)
        self.assertEqual(app.due_datetime(self.m.get(self.i)), due)
        self.m.action(self.i, "backup")
        self.scheduled_job(due)
        self.assertEqual(app.due_datetime(self.m.get(self.i)), due + dt.timedelta(days=1))

    def test_edit_retention_preserves_due_and_disable_clears_due(self):
        t = dt.datetime(2026, 12, 23, 1, 59)
        d = self.configure_schedule(t, frequency="weekly", weekday=4)
        original = d["schedule_due"]
        with mock.patch.object(app, "local_now", return_value=t+dt.timedelta(days=10)):
            d = self.m.upsert({**d, "keep": 5})
            self.assertEqual(d["schedule_due"], original)
            d = self.m.upsert({**d, "enabled": False})
            self.assertIsNone(d["schedule_due"])
            d = self.m.upsert({**d, "enabled": True, "frequency": "monthly", "month_day": 15})
            self.assertEqual(app.due_datetime(d), dt.datetime(2027, 1, 15, 2))

    def test_migrate_legacy_daily_queued_marker_not_success(self):
        t = dt.datetime(2026, 12, 23, 10)
        d = self.m.get(self.i)
        for k in ("frequency", "weekday", "month_day", "schedule_due", "schedule_key"):
            d.pop(k, None)
        d.update(enabled=True, created="2026-12-01T00:00:00", scheduled_date="2026-12-23")
        self.m.save()
        with mock.patch.object(app, "local_now", return_value=t):
            self.m = app.Manager(self.m.state_dir, self.m.backup_dir, start=False)
        d = self.m.get(self.i)
        self.assertEqual(d["frequency"], "daily")
        self.assertEqual(app.due_datetime(d), dt.datetime(2026, 12, 23, 2))
        self.assertEqual(d["keep"], 2)
        self.m.scheduler_tick(t)
        self.assertEqual(self.m.q.qsize(), 1)

    def test_invalid_schedule(self):
        for change in ({"frequency":"hourly"}, {"month_day":32}, {"weekday":7}):
            with self.assertRaises(ValueError):
                self.m.upsert({**self.d, **change})

    def test_validate_inputs_and_duplicate(self):
        for override in [{"host":"-bad"},{"port":0},{"time":"25:00"},{"keep":0},{"user":"bad user"}]:
            with self.assertRaises(ValueError):
                self.m.upsert({**self.d,**override})
        with self.assertRaises(ValueError):
            self.m.upsert({k:v for k,v in self.d.items() if k!="id"})
    def test_remove_keeps_files(self):
        self.runjob()
        folder=self.m.folder(self.d)
        self.m.action(self.i,"remove")
        self.assertEqual(len(list(folder.glob("*.img.gz"))),1)
        self.assertEqual(self.m.devices,[])
    def test_connection_change_guard(self):
        self.runjob()
        with self.assertRaises(ValueError):
            self.m.upsert({**self.d,"host":"192.168.0.51"})
    def test_restart_load(self):
        self.runjob()
        new=app.Manager(self.m.state_dir,self.m.backup_dir,start=False)
        self.assertEqual(new.devices[0]["id"],self.i)
        self.assertEqual(len(new.snapshot()["devices"][0]["backups"]),1)
    def test_http_csrf(self):
        server=http.server.ThreadingHTTPServer(("127.0.0.1",0),app.Handler)
        server.manager=self.m;server.token="test-token"
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        port=server.server_port
        try:
            conn=http.client.HTTPConnection("127.0.0.1",port)
            conn.request("GET","/api/state",headers={"Host":"evil.com"})
            r=conn.getresponse();self.assertEqual(r.status,403);r.read()
            conn.request("POST","/api/action",body='{}',headers={"Content-Type":"application/json","Origin":"http://evil.com","X-Pi-Vault-Token":"test-token"})
            r=conn.getresponse();self.assertEqual(r.status,403);r.read()
            body=json.dumps({"id":self.i,"action":"test"})
            conn.request("POST","/api/action",body=body,headers={"Content-Type":"application/json","Origin":f"http://127.0.0.1:{port}","X-Pi-Vault-Token":"test-token"})
            r=conn.getresponse();self.assertEqual(r.status,200);r.read()
            headers={"Content-Type":"application/json","Origin":f"http://127.0.0.1:{port}","X-Pi-Vault-Token":"test-token"}
            conn.request("POST","/api/power",body=json.dumps(self.power_request("shutdown")),headers={**headers,"X-Pi-Vault-Token":"bad-token"})
            r=conn.getresponse();self.assertEqual(r.status,403);r.read()
            conn.request("POST","/api/power",body=json.dumps(self.power_request("shutdown")),headers=headers)
            r=conn.getresponse();self.assertEqual(r.status,400);r.read()
            self.assertEqual(self.m.jobs[self.i]["kind"],"test")
            conn.request("POST","/api/backup-preferences",body='{"automatic_compaction":true}',headers={**headers,"X-Pi-Vault-Token":"bad-token"})
            r=conn.getresponse();self.assertEqual(r.status,403);r.read()
            self.assertFalse(self.m.preferences["automatic_compaction"])
            conn.request("POST","/api/backup-preferences",body='{"automatic_compaction":"true"}',headers=headers)
            r=conn.getresponse();self.assertEqual(r.status,400);r.read()
            conn.request("POST","/api/backup-preferences",body='{"automatic_compaction":true}',headers=headers)
            r=conn.getresponse();self.assertEqual(r.status,200)
            self.assertTrue(json.loads(r.read())["backup_preferences"]["automatic_compaction"])
            conn.request("GET","/api/state")
            r=conn.getresponse();self.assertEqual(r.status,200)
            self.assertTrue(json.loads(r.read())["backup_preferences"]["automatic_compaction"])
            conn.close()
        finally:
            server.shutdown();server.server_close();thread.join()

if __name__=="__main__":
    unittest.main(verbosity=2)
