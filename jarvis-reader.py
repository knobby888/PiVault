#!/usr/bin/env python3
import os,re,sys
from pathlib import Path
root=Path.home()/'.local/share/jarvis-recovery'
pattern=re.compile(r'(jarvis|system|safety)-[0-9]{8}-[0-9]{6}-[a-f0-9]{8}\.jbackup\Z')
cmd=os.environ.get('SSH_ORIGINAL_COMMAND','')
if cmd=='list':
    for p in sorted(root.glob('*.jbackup')):
        if pattern.fullmatch(p.name) and p.is_file() and not p.is_symlink(): print(p.name)
elif cmd.startswith('get ') and pattern.fullmatch(cmd[4:]):
    import stat
    fd=os.open(root/cmd[4:],os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as f:
        s=os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size>128*1024*1024: sys.exit(1)
        sys.stdout.buffer.write(f.read(128*1024*1024+1))
else: sys.exit(1)
