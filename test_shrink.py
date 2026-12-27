"""Offline geometry, fail-closed and optional real ext filesystem tests."""
import gzip
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

import restore
import shrink
from test_restore import CARD

def mbr(root_start=2048, root_count=65536):
    b = bytearray(512)
    b[440:444] = b"PV11"
    b[450] = 0x0c
    struct.pack_into("<II",b,454,16,root_start-16)
    b[466] = 0x83
    struct.pack_into("<II",b,470,root_start,root_count)
    b[510:] = b"\x55\xaa"
    return bytes(b)

class FitTests(unittest.TestCase):
    def test_partition_limits_and_invalid_layouts(self):
        image=mbr()
        old=(2048+65536)*512
        target=old-1024*1024
        self.assertEqual(shrink.layout(image,old,target),(2048*512,65536*512))
        for index,value in [(450,0xee),(466,0x07),(478,0x83),(510,0)]:
            bad=bytearray(image);bad[index]=value
            with self.assertRaises(ValueError):
                shrink.layout(bytes(bad),old,target)
        for size in (512,old,old-1):
            with self.assertRaises(ValueError):
                shrink.layout(image,old,size)

    def test_explicit_smaller_card_request_only_and_writer_rejects_unprepared(self):
        req={"job":"1"*32,"sha256":"0"*64,"bytes":CARD["size"]+512,
             "disk":CARD,"image":"/tmp/test.img.gz","expiry":10**12}
        with self.assertRaises(ValueError):
            restore.valid_request(req)
        req["shrink"]=True
        restore.valid_request(req)
        with mock.patch.object(restore.sys,"platform","darwin"),mock.patch.object(restore.os,"geteuid",return_value=0),mock.patch.object(restore,"run") as run:
            with self.assertRaises(ValueError):
                restore.worker(req,lambda x:None)
            run.assert_not_called()

    def fixture(self,tmp,root_bytes):
        raw=mbr(root_count=len(root_bytes)//512)+bytes(2048*512-512)+root_bytes
        f=tmp/"original.img.gz"
        f.write_bytes(gzip.compress(raw,compresslevel=1))
        return f,raw,{"image":str(f),"bytes":len(raw),"compressed":f.stat().st_size,
                      "sha256":hashlib.sha256(raw).hexdigest(),
                      "disk":{**CARD,"size":len(raw)-1024*1024},
                      "shrink":True}

    def test_failed_checksum_never_runs_tools(self):
        with tempfile.TemporaryDirectory() as d:
            tmp=Path(d)
            f,raw,req=self.fixture(tmp,bytes(4*1024*1024))
            stage=tmp/"work";stage.mkdir()
            req["sha256"]="0"*64
            with mock.patch.object(shrink,"tool") as tool:
                with self.assertRaisesRegex(ValueError,"SHA-256"):
                    shrink.prepare_image(req,stage,lambda x:None)
                tool.assert_not_called()
            self.assertEqual(gzip.decompress(f.read_bytes()),raw)

    def test_fake_ext_resize_and_original_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            tmp=Path(d)
            root=bytearray(4*1024*1024)
            struct.pack_into("<I",root,1024+4,4096)
            root[1024+56:1024+58]=b"\x53\xef"
            root[8192:8196]=b"DATA"
            f,raw,req=self.fixture(tmp,root)
            stage=tmp/"work";stage.mkdir()
            def simulate(name,args,allowed):
                if name=="resize2fs":
                    with Path(args[0]).open("r+b") as p:
                        p.seek(1024+4);p.write(struct.pack("<I",args[1]))
                        p.truncate(args[1]*1024)
            with mock.patch.object(shrink,"tool",side_effect=simulate) as tool:
                out=shrink.prepare_image(req,stage,lambda x:None)
                self.assertEqual([x.args[0] for x in tool.call_args_list],["e2fsck","resize2fs","e2fsck"])
            fitted=gzip.decompress(Path(out["image"]).read_bytes())
            self.assertEqual(len(fitted),req["disk"]["size"])
            self.assertEqual(hashlib.sha256(fitted).hexdigest(),out["sha256"])
            self.assertEqual(fitted[440:444],b"PV11")
            self.assertEqual(fitted[446:462],raw[446:462])
            self.assertEqual(fitted[2048*512+8192:2048*512+8196],b"DATA")
            self.assertEqual(struct.unpack_from("<I",fitted,474)[0],3072*2)
            self.assertEqual(gzip.decompress(f.read_bytes()),raw)

    def test_failed_resize_does_not_create_output(self):
        with tempfile.TemporaryDirectory() as d:
            tmp=Path(d)
            root=bytearray(4*1024*1024)
            struct.pack_into("<I",root,1024+4,4096);root[1080:1082]=b"\x53\xef"
            f,raw,req=self.fixture(tmp,root)
            stage=tmp/"work";stage.mkdir()
            with mock.patch.object(shrink,"tool",side_effect=[None,ValueError("not enough blocks")]):
                with self.assertRaisesRegex(ValueError,"not enough blocks"):
                    shrink.prepare_image(req,stage,lambda x:None)
            self.assertFalse((stage/"fitted.img.gz").exists())
            self.assertEqual(gzip.decompress(f.read_bytes()),raw)

    @unittest.skipUnless(os.environ.get("PIVAULT_E2FS_TOOLS"),"real tools supplied by Mac build")
    def test_real_ext4_data_survives_resize(self):
        with tempfile.TemporaryDirectory() as d:
            tmp=Path(d)
            content=tmp/"content";content.mkdir()
            (content/"marker").write_text("Pi Vault verified data")
            fs=tmp/"root.ext4"
            with fs.open("wb") as file:file.truncate(32*1024*1024)
            subprocess.run([os.environ["PIVAULT_MKE2FS"],"-q","-F","-t","ext4","-d",str(content),str(fs)],check=True)
            f,raw,req=self.fixture(tmp,fs.read_bytes())
            stage=tmp/"work";stage.mkdir()
            with mock.patch.object(shrink,"TOOLS",Path(os.environ["PIVAULT_E2FS_TOOLS"])):
                fitted=shrink.prepare_image(req,stage,lambda x:None)
            data=gzip.decompress(Path(fitted["image"]).read_bytes())
            self.assertLessEqual(len(data),req["disk"]["size"])
            self.assertEqual(hashlib.sha256(data).hexdigest(),fitted["sha256"])
            root=tmp/"fitted.ext4";root.write_bytes(data[2048*512:])
            result=subprocess.run([os.environ["PIVAULT_DEBUGFS"],"-R","cat /marker",str(root)],check=True,stdout=subprocess.PIPE,text=True)
            self.assertIn("Pi Vault verified data",result.stdout)
            self.assertEqual(gzip.decompress(f.read_bytes()),raw)
