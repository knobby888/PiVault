"""Synthetic tests: never access or write a real disk."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import app
import restore
import test_app

INFO={"DeviceIdentifier":"disk5","WholeDisk":True,"Internal":False,
      "RemovableMedia":True,"WritableMedia":True,"Writable":True,
      "ParentWholeDisk":"disk5","VirtualOrPhysical":"Physical",
      "TotalSize":64*1024*1024,"DeviceBlockSize":512,"MediaName":"SD Card"}
REG={"BSD Name":"disk5","IORegistryEntryID":123456,"Size":INFO["TotalSize"],
     "Whole":True,"Removable":True,"Writable":True}
CARD=restore.eligible(INFO,REG,"disk5",set())
DATA=b"abcdefgh"*1024
DIGEST=hashlib.sha256(DATA).hexdigest()

class GuardTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(CARD["id"],"disk5")
    def test_internal_sd_reader(self):
        info={**INFO,"DeviceIdentifier":"disk2","ParentWholeDisk":"disk2",
              "Internal":True,"MediaName":"SD Card Reader","BusProtocol":"USB",
              "TotalSize":30945574912}
        reg={**REG,"BSD Name":"disk2","Size":30945574912}
        result=restore.eligible(info,reg,"disk2",set())
        self.assertEqual(result["size"],30945574912)
        # The observed disk2 is never hard-coded in production.
        self.assertIsNone(restore.eligible(info,reg,"disk2",{"disk2"}))
        for field,value in [("RemovableMedia",False),("WritableMedia",False),
                           ("BusProtocol","SATA"),("MediaName","APPLE SSD"),
                           ("VirtualOrPhysical","Virtual"),("Internal",None)]:
            self.assertIsNone(restore.eligible({**info,field:value},reg,"disk2",set()),field)
        for field,value in [("Removable",False),("Writable",False),("IORegistryEntryID",None)]:
            self.assertIsNone(restore.eligible(info,{**reg,field:value},"disk2",set()),field)

    def test_scan_includes_internal_reader_not_internal_ssd(self):
        sd={**INFO,"DeviceIdentifier":"disk2","ParentWholeDisk":"disk2",
            "Internal":True,"MediaName":"SD Card Reader","BusProtocol":"USB",
            "TotalSize":30945574912}
        sreg={**REG,"BSD Name":"disk2","Size":sd["TotalSize"]}
        def diskutil(*args):
            if args==("list","-plist","physical"):
                return {"WholeDisks":["disk0","disk2","disk3","disk5"]}
            if args==("info","-plist","disk2"): return sd
            if args==("info","-plist","disk3"):
                return {**INFO,"DeviceIdentifier":"disk3","ParentWholeDisk":"disk3",
                        "Internal":True,"MediaName":"APPLE SSD","BusProtocol":"SATA"}
            if args==("info","-plist","disk5"): return INFO
            raise AssertionError(args)
        with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore,"diskutil",side_effect=diskutil),mock.patch.object(restore,"protected_paths",return_value={"disk0"}),mock.patch.object(restore,"media_registry",return_value={"disk2":sreg,"disk3":{**REG,"BSD Name":"disk3"},"disk5":REG}):
            self.assertEqual([d["id"] for d in restore.scan([])],["disk2","disk5"])

    def test_internal_and_unknown(self):
        for field,value in [("Internal",True),("Internal",None),("WholeDisk",False),
             ("RemovableMedia",False),("Writable",False),("WritableMedia",False),
             ("VirtualOrPhysical","Virtual"),("ParentWholeDisk","disk4")]:
            self.assertIsNone(restore.eligible({**INFO,field:value},REG,"disk5",set()),field)
    def test_protected_and_invalid_id(self):
        for name in ["disk0","disk5s1","/dev/disk5","disk5;rm","disk5"]:
            self.assertIsNone(restore.eligible(INFO,REG,name,{"disk5"}))
    def test_registry_identity_required(self):
        for field,value in [("IORegistryEntryID",None),("BSD Name","disk4"),("Whole",False),
                            ("Removable",False),("Writable",False),("Size",123)]:
            self.assertIsNone(restore.eligible(INFO,{**REG,field:value},"disk5",set()))
    def test_capacity_and_alignment(self):
        restore.validate_size(CARD,512)
        for size in [0,-1,513, CARD["size"]+512,True]:
            with self.assertRaises(ValueError):restore.validate_size(CARD,size)
    def test_card_reinserted(self):
        with mock.patch.object(restore,"scan",return_value=[{**CARD,"registry":"123457"}]):
            with self.assertRaises(ValueError):restore.matching_disk(CARD,[],512)
    def test_apfs_physical_store(self):
        with mock.patch.object(restore,"diskutil",return_value={"Containers":[{"PhysicalStores":[{"DeviceIdentifier":"disk5s2"}]}]}):
            self.assertEqual(restore.apfs_disks(),{"disk5"})
    def test_apfs_unknown_fails_closed(self):
        with mock.patch.object(restore,"diskutil",return_value={"Containers":[{}]}):
            with self.assertRaises(ValueError):restore.apfs_disks()
    def test_non_mac_refuses(self):
        with mock.patch.object(restore.sys,"platform","linux"):
            with self.assertRaises(ValueError):restore.scan([])

class ImageTests(unittest.TestCase):
    def test_stream_and_readback(self):
        with tempfile.TemporaryFile() as source,tempfile.TemporaryFile() as target:
            source.write(gzip.compress(DATA));source.seek(0)
            events=[]
            restore.image_pass(source,len(DATA),DIGEST,events.append,"Checking backup")
            restore.image_pass(source,len(DATA),DIGEST,events.append,"Writing card",target.fileno())
            restore.readback(target.fileno(),len(DATA),DIGEST,events.append)
            self.assertEqual(events[-1]["done"],len(DATA))
            self.assertEqual(events[-1]["stage"],"Verifying card")
    def test_corrupt_source(self):
        with tempfile.TemporaryFile() as source:
            source.write(gzip.compress(DATA));source.seek(0)
            with self.assertRaises(ValueError):
                restore.image_pass(source,len(DATA),"0"*64,lambda x:None,"Checking backup")
    def test_bad_readback(self):
        with tempfile.TemporaryFile() as target:
            target.write(b"x"*len(DATA));target.flush()
            with self.assertRaises(ValueError):
                restore.readback(target.fileno(),len(DATA),DIGEST,lambda x:None)
    def test_short_readback(self):
        with tempfile.TemporaryFile() as target:
            with self.assertRaises(IOError):
                restore.readback(target.fileno(),len(DATA),DIGEST,lambda x:None)
    def test_worker_rejects_without_root(self):
        with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501):
            with self.assertRaises(ValueError):restore.worker({},lambda x:None)
    def test_precheck_failure_prevents_unmount(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"backup.img.gz";path.write_bytes(gzip.compress(DATA))
            req={"job":"1"*32,"sha256":"0"*64,"bytes":len(DATA),"disk":CARD,"image":str(path),
                 "state":tmp,"expiry":time.time()+100,"compressed":path.stat().st_size}
            with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=0),mock.patch.object(restore,"matching_disk",return_value=CARD),mock.patch.object(restore,"run") as run:
                with self.assertRaises(ValueError):restore.worker(req,lambda x:None)
                run.assert_not_called()

class Integration(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        base=Path(self.tmp.name)
        self.m=app.Manager(base/"state",base/"backup",start=False)
        self.d=self.m.upsert({"name":"Pi","host":"192.168.0.50","user":"pi","port":22,"keep":7,"time":"02:00","enabled":False})
        folder=self.m.folder(self.d);folder.mkdir()
        self.file="20260101T123456123456Z-12345678.img.gz"
        path=folder/self.file;path.write_bytes(gzip.compress(DATA))
        path.with_name(path.name+".json").write_text(json.dumps({"file":self.file,"device_id":self.d["id"],"verified":True,
            "raw_bytes":len(DATA),"compressed_bytes":path.stat().st_size,"sha256_uncompressed":DIGEST}))
        self.body={"device":self.d["id"],"file":self.file,"disk":CARD["id"],"registry":CARD["registry"],"confirm":"ERASE disk5"}
        self.launch=mock.patch.object(restore,"launch_terminal")
        self.launch_mock=self.launch.start()
    def tearDown(self):
        self.launch.stop();self.tmp.cleanup()
    def test_native_approval_selects_graphical_launcher(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]),mock.patch.object(restore,"launch_native") as native:
            result=self.m.restore.prepare({**self.body,"authorization":"native"})
            self.assertEqual(result["authorization"],"native")
            self.assertEqual(result["stage"],"Awaiting authorization")
            native.assert_called_once_with(self.m.restore.request,result["job"])
            self.launch_mock.assert_not_called()
            self.assertEqual(json.loads(self.m.restore.request.read_text())["authorization"],"native")
    def test_graphical_approval_runs_same_verified_worker(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]),mock.patch.object(restore,"launch_native"):
            result=self.m.restore.prepare({**self.body,"authorization":"native"})
        caf=mock.Mock()
        writer=mock.Mock()
        writer.stdout=iter([json.dumps({"stage":"Writing card","done":512}),json.dumps({"stage":"Complete","message":"Verified"})])
        writer.wait.return_value=0
        with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501),mock.patch.object(restore.os,"access",return_value=True),mock.patch.object(restore,"matching_disk"),mock.patch.object(restore.subprocess,"Popen",side_effect=[caf,writer]) as popen:
            restore.authorize(self.m.restore.request,result["job"])
        args=popen.call_args_list[1].args[0]
        self.assertEqual(args[:3],["/usr/bin/sudo","-k","-A"])
        payload=json.loads(writer.stdin.write.call_args.args[0])
        self.assertEqual(payload["sha256"],DIGEST)
        self.assertEqual(payload["disk"],CARD)
        self.assertEqual(payload["bytes"],len(DATA))
        self.assertNotIn("password",payload)
        self.assertEqual(self.m.restore.status()["stage"],"Complete")

    def test_unknown_approval_mode_refused(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]),mock.patch.object(restore,"launch_native") as native:
            with self.assertRaisesRegex(ValueError,"Invalid authorization"):
                self.m.restore.prepare({**self.body,"authorization":"unknown"})
            native.assert_not_called()
            self.launch_mock.assert_not_called()

    def test_prepare_cancel_and_backup_gate(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            result=self.m.restore.prepare(self.body)
            self.assertEqual(result["stage"],"Awaiting authorization")
            self.assertNotIn("command",result)
            self.assertEqual(result["source_name"],self.d["name"])
            self.assertEqual(result["source_file"],self.file)
            self.assertTrue(result["source_created"].startswith("2026-01-01"))
            self.launch_mock.assert_called_once_with(self.m.restore.request,result["job"])
            with self.assertRaises(ValueError):self.m.enqueue(self.d["id"],"backup")
            with self.assertRaises(ValueError):self.m.restore.prepare(self.body)
            self.m.restore.cancel()
            self.assertEqual(self.m.restore.status()["stage"],"Cancelled")
            self.m.enqueue(self.d["id"],"backup")
    def test_named_image_uses_captured_name_and_exact_file(self):
        filename="Homebridge_2026-01-02_12-34-56-123456Z-12345678.img.gz"
        folder=self.m.folder(self.d)
        original=folder/self.file
        path=folder/filename
        path.write_bytes(original.read_bytes())
        meta=json.loads(original.with_name(original.name+".json").read_text())
        meta.update(file=filename,device_name="Homebridge",created="2026-01-02T12:34:56+00:00")
        path.with_name(path.name+".json").write_text(json.dumps(meta))
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            with self.assertRaises(ValueError):
                self.m.restore.prepare({**self.body,"file":"../"+filename})
            result=self.m.restore.prepare({**self.body,"file":filename})
            self.assertEqual(result["source_name"],"Homebridge")
            self.assertEqual(result["source_file"],filename)
            self.assertEqual(result["source_created"],meta["created"])
            self.launch_mock.assert_called_once()

    def test_smaller_card_requires_explicit_fit_and_tools(self):
        smaller={**CARD,"size":len(DATA)-512}
        with mock.patch.object(self.m.restore,"disks",return_value=[smaller]):
            with self.assertRaises(ValueError):
                self.m.restore.prepare(self.body)
            with mock.patch("shrink.tools_available",return_value=False):
                with self.assertRaisesRegex(ValueError,"tools are not installed"):
                    self.m.restore.prepare({**self.body,"shrink":True})
            with mock.patch("shrink.tools_available",return_value=True):
                result=self.m.restore.prepare({**self.body,"shrink":True})
            self.assertEqual(result["stage"],"Awaiting authorization")
            request=json.loads(self.m.restore.request.read_text())
            self.assertTrue(request["shrink"])
            self.assertEqual(request["bytes"],len(DATA))
            self.assertEqual(request["sha256"],DIGEST)
            self.launch_mock.assert_called_once()
    def test_wrong_confirmation(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            with self.assertRaises(ValueError):self.m.restore.prepare({**self.body,"confirm":"yes"})
    def test_busy_backup_blocks_restore(self):
        self.m.enqueue(self.d["id"],"backup")
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            with self.assertRaises(ValueError):self.m.restore.prepare(self.body)
    def test_changed_identity_blocks_restore(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[{**CARD,"registry":"other"}]):
            with self.assertRaises(ValueError):self.m.restore.prepare(self.body)
    def test_expired_request(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            self.m.restore.prepare(self.body)
            req=json.loads(self.m.restore.request.read_text());req["expiry"]=time.time()-1
            restore.atomic(self.m.restore.request,req)
            self.assertEqual(self.m.restore.status()["stage"],"Expired")
    def test_launch_failure_reported(self):
        self.launch_mock.side_effect=RuntimeError("Terminal could not open")
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            result=self.m.restore.prepare(self.body)
            self.assertEqual(result["stage"],"Failed")
            self.assertIn("Terminal could not open",result["message"])
    def test_wrong_confirmation_does_not_launch(self):
        with mock.patch.object(self.m.restore,"disks",return_value=[CARD]):
            with self.assertRaises(ValueError):self.m.restore.prepare({**self.body,"confirm":"yes"})
            self.launch_mock.assert_not_called()

class NativeApprovalTests(unittest.TestCase):
    def test_graphical_launcher_uses_background_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            request=Path(tmp)/"restore-request.json"
            job="a"*32
            with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501),mock.patch.object(restore.os,"access",return_value=True),mock.patch.object(restore.subprocess,"run") as run:
                restore.launch_native(request,job)
                path=restore.launcher_path(request.parent,job)
                self.assertEqual(path.stat().st_mode&0o777,0o700)
                self.assertEqual(run.call_args.args[0],["/usr/bin/open","-g","-j","-a","Terminal",str(path)])
                self.assertIn("--authorize",path.read_text())
                self.assertNotIn("sudo",path.read_text())
    def test_graphical_sudo_uses_only_bundled_askpass(self):
        with mock.patch.object(restore.os,"access",return_value=True):
            args,env=restore.sudo_worker_args(True)
        self.assertEqual(args,["/usr/bin/sudo","-k","-A",restore.sys.executable,"-I",str(restore.HERE),"--worker"])
        self.assertEqual(env["SUDO_ASKPASS"],str(restore.askpass_path()))
        self.assertEqual(restore.sudo_worker_args(False),(["/usr/bin/sudo","-k",restore.sys.executable,"-I",str(restore.HERE),"--worker"],None))
    def test_missing_askpass_fails_without_opening_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            request=Path(tmp)/"restore-request.json"
            with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501),mock.patch.object(restore.os,"access",return_value=False),mock.patch.object(restore.subprocess,"run") as run:
                with self.assertRaisesRegex(ValueError,"helper not installed"):
                    restore.launch_native(request,"a"*32)
                run.assert_not_called()
                with self.assertRaisesRegex(ValueError,"helper unavailable"):
                    restore.sudo_worker_args(True)

class TerminalLauncherTests(unittest.TestCase):
    def test_open_private_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            request=Path(tmp)/"restore-request.json"
            job="a"*32
            with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501),mock.patch.object(restore.subprocess,"run") as run:
                restore.launch_terminal(request,job)
                p=restore.launcher_path(request.parent,job)
                self.assertEqual(p.stat().st_mode&0o777,0o700)
                self.assertIn("--authorize",p.read_text())
                self.assertIn(job,p.read_text())
                self.assertEqual(run.call_args.args[0],["/usr/bin/open","-a","Terminal",str(p)])
    def test_launcher_removed_when_open_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            request=Path(tmp)/"restore-request.json"
            job="b"*32
            with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=501),mock.patch.object(restore.subprocess,"run",side_effect=RuntimeError("open failed")):
                with self.assertRaises(RuntimeError):restore.launch_terminal(request,job)
                self.assertFalse(restore.launcher_path(request.parent,job).exists())

if __name__=="__main__":unittest.main()
