import hashlib,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import app
from jarvis_backup import validate
class RecoveryTests(unittest.TestCase):
    def test_collection_and_retention(self):
        with tempfile.TemporaryDirectory() as d:
            m=app.Manager(Path(d)/'state',Path(d)/'backup',start=False)
            c=m.jarvis;c.config['keep']=1
            payload=b'example';data=b'JARVIS-PLAIN-1\0'+hashlib.sha256(payload).digest()+payload
            names=['jarvis-20261230-000000-12345678.jbackup','jarvis-20261230-000001-12345678.jbackup','system-20261230-000000-12345678.jbackup']
            with patch.object(c,'ssh',side_effect=lambda cmd: '\n'.join(names).encode() if cmd=='list' else data): c.collect()
            self.assertEqual(c.config['status'],'Verified collection complete')
            self.assertEqual(sorted(p.name for p in (m.backup_dir/'JARVIS-Recovery').glob('*.jbackup')),names[1:])
            self.assertEqual(m.devices,[])
    def test_bad_checksum(self):
        with self.assertRaises(ValueError): validate(b'JARVIS-PLAIN-1\0'+b'x'*40)
