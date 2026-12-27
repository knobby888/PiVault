"""Offline fit-to-card preparation, using only private regular temporary files.

Supports the standard Raspberry Pi MBR layout: FAT boot then ext Linux root.
Never mounts images, changes the original backup, runs on a raw device, or
executes filesystem tools as root.
"""
import gzip
import hashlib
import os
from pathlib import Path
import stat
import struct
import subprocess
import time

CHUNK = 1024 * 1024
SECTOR = 512
TOOLS = Path(__file__).resolve().parent / "e2fsprogs"

def layout(mbr, source_size, target_size):
    if (len(mbr) != SECTOR or mbr[510:] != b"\x55\xaa"
            or source_size % SECTOR or target_size % SECTOR
            or target_size >= source_size or target_size <= SECTOR):
        raise ValueError("Fit-to-card requires a smaller 512-byte-sector MBR disk.")
    rows = [mbr[446+i*16:462+i*16] for i in range(4)]
    if (rows[0][4] not in (0x06, 0x0b, 0x0c, 0x0e) or rows[1][4] != 0x83
            or rows[2] != bytes(16) or rows[3] != bytes(16)
            or any(r[0] not in (0, 0x80) for r in rows[:2])):
        raise ValueError("Fit-to-card supports only a standard two-partition FAT + Linux MBR image (no GPT, encryption or extra partitions).")
    boot_start, boot_count = struct.unpack_from("<II", rows[0], 8)
    root_start, root_count = struct.unpack_from("<II", rows[1], 8)
    if not (0 < boot_start and boot_count > 0 and boot_start + boot_count <= root_start
            and root_count > 0 and (root_start + root_count)*SECTOR <= source_size
            and root_start*SECTOR < target_size):
        raise ValueError("Partition layout is invalid or the boot partition cannot fit.")
    return root_start*SECTOR, root_count*SECTOR

def fs_geometry(path):
    with path.open("rb") as f:
        f.seek(1024)
        sb = f.read(1024)
    if len(sb) != 1024 or sb[56:58] != b"\x53\xef":
        raise ValueError("Root partition is not an ext filesystem.")
    log = struct.unpack_from("<I", sb, 24)[0]
    if log > 6:
        raise ValueError("Unsupported ext filesystem block size.")
    block = 1024 << log
    blocks = struct.unpack_from("<I", sb, 4)[0]
    incompat = struct.unpack_from("<I", sb, 96)[0]
    if incompat & 0x80:
        blocks |= struct.unpack_from("<I", sb, 0x150)[0] << 32
    if not blocks or blocks*block > path.stat().st_size:
        raise ValueError("Filesystem geometry exceeds the root partition.")
    return block, blocks

def tools_available():
    return all((TOOLS / name).is_file() and os.access(TOOLS / name, os.X_OK)
               for name in ("e2fsck", "resize2fs"))

def tool(name, args, allowed, check=None):
    if os.geteuid() == 0:
        raise ValueError("Filesystem preparation must use the normal Mac user.")
    if not tools_available():
        raise ValueError("Fit-to-card tools are not installed. Use the complete Pi Vault Mac build.")
    if check: check()
    proc = subprocess.Popen([str(TOOLS/name), *map(str,args)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace",
                            env={"PATH":"/usr/bin:/bin", "LC_ALL":"C",
                                 "E2FSCK_CONFIG":"/dev/null"})
    deadline = time.monotonic()+7200
    try:
        while True:
            if check: check()
            if time.monotonic()>deadline:
                raise TimeoutError("Filesystem tool timed out.")
            try:
                output,_=proc.communicate(timeout=.5)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if proc.poll() is None:
            proc.terminate()
            try: proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill();proc.communicate()
    if proc.returncode not in allowed:
        raise ValueError(f"{name} could not safely prepare the image (exit {proc.returncode}): "+output[-1400:])

def emit_progress(emit, stage, done, total, start):
    emit({"stage":stage,"done":done,"total":total,"speed":done/max(time.monotonic()-start,.01)})

def sparse_write(f, data):
    if data.count(0) == len(data):
        f.seek(len(data),os.SEEK_CUR)
    else:
        f.write(data)

def prepare_image(req, directory, emit, check=None, pinned_source=None):
    """Return a new independently hashed gzip image request. No disk access."""
    directory = Path(directory)
    check_cancel = check or (lambda: None)
    def run_tool(name,args,allowed):
        check_cancel()
        if check is None: tool(name,args,allowed)
        else: tool(name,args,allowed,check=check)
        check_cancel()
    source_path = Path(req["image"])
    capacity = req["disk"]["size"]
    total = req["bytes"]
    if req["disk"]["block"] != SECTOR:
        raise ValueError("Fit-to-card supports only 512-byte logical sectors.")
    prefix = directory/"prefix.bin"
    root = directory/"root.ext4"
    out = directory/"fitted.img.gz"
    sha = hashlib.sha256()
    start = last = time.monotonic()
    emit_progress(emit,"Checking and extracting backup",0,total,start)
    # NAS backups must be opened through the existing pinned directory handle.
    if pinned_source is None or isinstance(pinned_source,Path):
        fd = os.open(source_path,os.O_RDONLY|os.O_NOFOLLOW)
        source_file = os.fdopen(fd,"rb")
    else:
        source_file = pinned_source.open("rb")
    with source_file as source, prefix.open("xb") as p, root.open("xb") as r:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size != req["compressed"]:
            raise ValueError("Source is not the selected regular backup.")
        with gzip.GzipFile(fileobj=source,mode="rb") as gz:
            mbr = gz.read(SECTOR)
            offset, length = layout(mbr,total,capacity)
            sha.update(mbr)
            p.write(mbr)
            count = SECTOR
            while True:
                check_cancel()
                data = gz.read(CHUNK)
                if not data:
                    break
                end = count+len(data)
                if end > total:
                    raise ValueError("Backup is larger than recorded.")
                sha.update(data)
                if count < offset:
                    sparse_write(p,data[:min(end,offset)-count])
                lo, hi = max(count,offset), min(end,offset+length)
                if lo < hi:
                    sparse_write(r,data[lo-count:hi-count])
                count = end
                if time.monotonic()-last >= .4:
                    emit_progress(emit,"Checking and extracting backup",count,total,start)
                    last = time.monotonic()
            if count != total or sha.hexdigest() != req["sha256"]:
                raise ValueError("Backup image size or SHA-256 mismatch.")
            p.truncate(offset)
            r.truncate(length)
        after = os.fstat(source.fileno())
        if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
            raise ValueError("Backup changed during extraction.")
    emit_progress(emit,"Checking and extracting backup",total,total,start)
    block, blocks = fs_geometry(root)
    # e2fsck/resize2fs operate on the extracted regular file, not a disk.
    emit({"stage":"Checking Linux filesystem","done":0,"total":0,"speed":0,"message":"Checking the temporary copy; the original is untouched."})
    run_tool("e2fsck",["-f","-p",root],{0,1})
    block, blocks = fs_geometry(root)
    limit = min(length,capacity-offset)
    max_blocks = limit//block
    if max_blocks <= 0:
        raise ValueError("Destination cannot hold the root filesystem.")
    if blocks > max_blocks:
        emit({"stage":"Shrinking Linux filesystem","done":0,"total":0,"speed":0,"message":"Resizing the temporary copy. This can take several minutes."})
        run_tool("resize2fs",[root,max_blocks],{0})
    new_block,new_blocks = fs_geometry(root)
    if new_block != block or new_blocks*block > limit:
        raise ValueError("Resized filesystem does not fit the destination.")
    new_length = new_blocks*block
    with root.open("r+b") as r:
        r.truncate(new_length)
    emit({"stage":"Checking resized filesystem","done":0,"total":0,"speed":0})
    run_tool("e2fsck",["-f","-n",root],{0})
    # Preserve the MBR disk signature, boot partition and root start (PARTUUIDs).
    with prefix.open("r+b") as p:
        p.seek(462+5)
        p.write(b"\xfe\xff\xff")  # saturated end CHS; LBA remains authoritative
        p.seek(462+12)
        p.write(struct.pack("<I",new_length//SECTOR))
    fitted_size = offset+new_length
    if fitted_size > capacity or fitted_size % SECTOR:
        raise ValueError("Prepared image does not fit the destination.")
    digest = hashlib.sha256()
    count = 0
    start = last = time.monotonic()
    emit_progress(emit,"Packaging fitted image",0,fitted_size,start)
    with out.open("xb") as f, gzip.GzipFile(fileobj=f,mode="wb",compresslevel=3,mtime=0) as gz:
        for path in (prefix,root):
            with path.open("rb") as src:
                for data in iter(lambda:src.read(CHUNK),b""):
                    check_cancel()
                    gz.write(data)
                    digest.update(data)
                    count += len(data)
                    if time.monotonic()-last >= .4:
                        emit_progress(emit,"Packaging fitted image",count,fitted_size,start)
                        last=time.monotonic()
    if count != fitted_size:
        raise ValueError("Prepared image length mismatch.")
    emit_progress(emit,"Packaging fitted image",count,fitted_size,start)
    return {**req,"original_image":str(source_path),"image":str(out),
            "bytes":fitted_size,"compressed":out.stat().st_size,
            "sha256":digest.hexdigest(),"shrink":False,"resized":True}
