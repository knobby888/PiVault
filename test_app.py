import datetime as dt
import gzip
import hashlib
import http.client
import http.server
import json
import pathlib
import sys
import tempfile
import threading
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
    def test_backup(self):
        self.assertEqual(self.runjob(),"Complete")
        backups=self.m.backups(self.d)
        self.assertEqual(len(backups),1)
        b=backups[0]
        self.assertEqual(b["sha256_uncompressed"],hashlib.sha256(DATA).hexdigest())
        self.assertEqual(gzip.decompress((self.m.folder(self.d)/b["file"]).read_bytes()),DATA)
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
    def test_cancel_stream(self):
        target=self.m.backup_dir/"cancel.partial"
        stop=threading.Event()
        stop.set()
        with self.assertRaises(app.Cancelled):
            app.read_image(self.d,target,len(DATA),lambda *a:None,stop,self.m.backup_dir)
    def test_test_connection(self):
        self.assertEqual(self.runjob("test"),"Complete")
        self.assertEqual(self.m.get(self.i)["info"]["disk"],"/dev/mmcblk0")
    def test_schedule_only_once(self):
        self.m.upsert({**self.d,"enabled":True})
        morning=dt.datetime(2026,12,22,1,59)
        self.m.scheduler_tick(morning)
        self.assertTrue(self.m.q.empty())
        self.m.scheduler_tick(morning.replace(hour=3))
        self.assertEqual(self.m.q.qsize(),1)
        self.m.run_job(self.m.q.get_nowait())
        self.m.scheduler_tick(morning.replace(hour=4))
        self.assertTrue(self.m.q.empty())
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
            conn.close()
        finally:
            server.shutdown();server.server_close();thread.join()

if __name__=="__main__":
    unittest.main(verbosity=2)
