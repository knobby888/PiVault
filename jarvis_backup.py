"""Independent, read-only JARVIS recovery collection."""
import contextlib, hashlib, json, os, re, subprocess, threading, time, uuid
from pathlib import Path
import nas_storage
NAME = re.compile(r'(jarvis|system|safety)-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.jbackup\Z')
MAX = 128*1024*1024
KEY = Path.home()/'.ssh/pi-vault-jarvis_ed25519'
NAS_ID = 'a4e7c992d1e74f35b68749c36c591afe'

def digest(data): return hashlib.sha256(data).hexdigest()

def validate(data):
    magic = b'JARVIS-PLAIN-1\0'
    if len(data)>MAX or not data.startswith(magic):
        raise ValueError('Only password-free JARVIS recovery archives are supported.')
    n=len(magic)
    if len(data)<=n+32 or hashlib.sha256(data[n+32:]).digest()!=data[n:n+32]:
        raise ValueError('JARVIS archive checksum mismatch.')

class Collector:
    def __init__(self, manager):
        self.m=manager; self.path=manager.state_dir/'jarvis.json'; self.busy=False; self.retry=0
        self.config=dict(host='192.168.0.49',user='knobby',enabled=False,keep=7,nas='',last=0,status='Not run')
        if self.path.exists(): self.config.update(json.loads(self.path.read_text()))
    def save(self):
        from app import atomic_json
        atomic_json(self.path,self.config)
    def configure(self, raw):
        if self.busy: raise ValueError('Collection is running.')
        host=str(raw['host']); user=str(raw['user']); keep=int(raw['keep']); nas=str(raw.get('nas','')).strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}',host) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,62}',user) or not 1<=keep<=90: raise ValueError('Invalid host, user or retention.')
        if nas: nas=nas_storage.canonical_url(nas)
        self.config.update(host=host,user=user,keep=keep,nas=nas,enabled=raw.get('enabled') is True,last=0); self.save()
    def ssh(self, command):
        c=self.config
        return subprocess.run(['/usr/bin/ssh','-T','-F','/dev/null','-i',str(KEY),'-o','IdentitiesOnly=yes','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=12','-o','ServerAliveInterval=10','-o','ServerAliveCountMax=2','-l',c['user'],c['host'],command],capture_output=True,check=True,timeout=120).stdout
    @contextlib.contextmanager
    def folder(self):
        self.m.check_storage(); p=self.m.backup_dir/'JARVIS-Recovery'; p.mkdir(mode=0o700,exist_ok=True)
        if p.is_symlink(): raise ValueError('Unsafe recovery folder.')
        yield p
    def store(self, folder, name, data):
        target=folder/name
        if target.is_symlink(): raise ValueError('Unsafe archive path.')
        if target.exists():
            with target.open('rb') as f: old=f.read(MAX+1)
            if digest(old)!=digest(data): raise ValueError('Existing archive differs: '+name)
            return
        tmp=folder/('.partial-'+uuid.uuid4().hex)
        try:
            with (os.fdopen(os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'wb') if isinstance(tmp,Path) else tmp.open('xb')) as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            with tmp.open('rb') as f:
                if digest(f.read(MAX+1))!=digest(data): raise ValueError('Read-back failed.')
            tmp.replace(target)
        finally: tmp.unlink(missing_ok=True)
    def prune(self, folder):
        for prefix in ('jarvis','system','safety'):
            files=sorted((p for p in folder.glob('*.jbackup') if NAME.fullmatch(p.name) and p.name.startswith(prefix+'-') and not p.is_symlink()),key=lambda p:p.name,reverse=True)
            for p in files[self.config['keep']:]: p.unlink()
    def collect(self):
        try:
            names=self.ssh('list').decode().splitlines()
            if not names or len(names)>1000 or any(not NAME.fullmatch(n) for n in names): raise ValueError('No valid recovery archives or invalid listing.')
            with self.folder() as local:
                with contextlib.ExitStack() as stack:
                    folders=[local]
                    if self.config['nas']: folders.append(stack.enter_context(nas_storage.ShareFolder(self.config['nas'],NAS_ID,create=True)))
                    for name in sorted(set(names)):
                        data=self.ssh('get '+name); validate(data)
                        for folder in folders: self.store(folder,name,data)
                    for folder in folders: self.prune(folder)
            self.config.update(last=time.time(),status='Verified collection complete')
        except Exception as e:
            self.config['status']='Failed: '+str(e)[:300]; self.retry=time.time()+900
        finally:
            with self.m.lock:
                self.busy=False; self.save()
    def start(self):
        if self.busy: raise ValueError('Collection already running.')
        self.busy=True; self.config['status']='Collecting'; threading.Thread(target=self.collect,daemon=True).start()
    def tick(self):
        if self.config['enabled'] and not self.busy and time.time()>=max(self.retry,self.config['last']+86400): self.start()
    def status(self): return {**self.config,'busy':self.busy,'folder':str(self.m.backup_dir/'JARVIS-Recovery')}
