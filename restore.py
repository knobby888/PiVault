"""Local macOS restore. Only the explicitly authorized worker opens raw media."""
import argparse
import contextlib
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid

CHUNK = 1024 * 1024
DISK = re.compile(r"disk[1-9][0-9]*\Z")
HASH = re.compile(r"[0-9a-f]{64}\Z")
JOB = re.compile(r"[0-9a-f]{32}\Z")
FINAL = {"Complete", "Failed", "Cancelled", "Expired"}
HERE = Path(__file__).resolve()

def run(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=30).stdout

def diskutil(*args):
    return plistlib.loads(run("/usr/sbin/diskutil", *args))

def media_registry():
    entries = plistlib.loads(run("/usr/sbin/ioreg", "-a", "-r", "-c", "IOMedia", "-d", "1"))
    return {x.get("BSD Name"): x for x in entries if isinstance(x, dict)}

def apfs_disks():
    # Refuse all APFS physical stores, including any external startup disk.
    listing = diskutil("apfs", "list", "-plist")
    if not isinstance(listing.get("Containers"), list):
        raise ValueError("Could not identify APFS physical stores; refusing restore.")
    found = set()
    for container in listing["Containers"]:
        stores = container.get("PhysicalStores")
        if not isinstance(stores, list) or not stores:
            raise ValueError("Could not identify APFS physical stores.")
        for store in stores:
            match = re.fullmatch(r"(disk[0-9]+)(?:s[0-9]+)*", store.get("DeviceIdentifier", ""))
            if not match:
                raise ValueError("Unrecognized APFS physical store.")
            found.add(match.group(1))
    return found

def eligible(info, registry, identifier, protected):
    if not isinstance(identifier, str) or not DISK.fullmatch(identifier) or identifier in protected:
        return None
    # Apple's built-in USB SD reader can be classified as internal even
    # though the inserted medium is removable. Allow only this specifically
    # identified reader, never general internal disks. All other checks
    # (including the independent IOMedia flags) still apply.
    built_in_sd = (
        info.get("Internal") is True
        and info.get("MediaName") == "SD Card Reader"
        and info.get("BusProtocol") == "USB"
        and info.get("VirtualOrPhysical") != "Virtual"
    )
    if (info.get("DeviceIdentifier") != identifier or info.get("WholeDisk") is not True
        or (info.get("Internal") is not False and not built_in_sd)
        or info.get("RemovableMedia") is not True
        or info.get("WritableMedia") is not True or info.get("Writable") is not True
        or info.get("VirtualOrPhysical") == "Virtual" or info.get("ParentWholeDisk") != identifier):
        return None
    rid = registry.get("IORegistryEntryID")
    capacity = info.get("TotalSize")
    block = info.get("DeviceBlockSize")
    if (registry.get("BSD Name") != identifier or registry.get("Whole") is not True
        or registry.get("Removable") is not True or registry.get("Writable") is not True
        or type(rid) is not int or rid <= 0 or type(capacity) is not int or capacity <= 0
        or registry.get("Size") != capacity or type(block) is not int or block not in (512, 4096)):
        return None
    return {"id":identifier, "registry":str(rid), "size":capacity, "block":block,
            "name":str(info.get("MediaName") or registry.get("IORegistryEntryName") or "Removable media")[:120]}

def confirmed_smb_path(path, df_line):
    """Independently verify SMB mount identity in the privileged writer."""
    if not df_line.startswith("//"):
        return False
    try:
        resolved = Path(path).resolve(strict=True)
        for line in run("/sbin/mount").decode().splitlines():
            match = re.fullmatch(r"(//.*?) on (/Volumes/[^/]+) \(smbfs(?:,.*)?\)", line)
            if not match:
                continue
            source, raw_root = match.groups()
            root = Path(raw_root)
            if (not df_line.startswith(source + " ") or root.is_symlink()
                    or not root.is_mount() or root not in resolved.parents):
                continue
            if (resolved.stat().st_dev == root.stat().st_dev
                    and root.stat().st_dev != root.parent.stat().st_dev):
                return True
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        return False
    return False

def protected_paths(paths):
    protected = apfs_disks()
    for path in paths:
        line = run("/bin/df", "-P", str(path)).decode().strip().splitlines()[-1]
        dev = line.split()[0]
        if not re.fullmatch(r"/dev/disk[0-9]+(?:s[0-9]+)*", dev):
            # SMB shares do not correspond to a local physical disk. Skip
            # only a path on a positively identified macOS SMB mount, never
            # an unknown filesystem. Local disk protections stay unchanged.
            if confirmed_smb_path(path, line):
                continue
            raise ValueError("Cannot safely identify the filesystem containing "+str(path))
        info = diskutil("info", "-plist", dev)
        parent = info.get("ParentWholeDisk")
        if not isinstance(parent, str) or not re.fullmatch(r"disk[0-9]+",parent):
            raise ValueError("Cannot identify protected disk.")
        protected.add(parent)
    return protected

def scan(paths):
    if sys.platform != "darwin":
        raise ValueError("SD card restoration is available only on macOS.")
    listing = diskutil("list", "-plist", "physical")
    if not isinstance(listing.get("WholeDisks"), list):
        raise ValueError("Could not identify physical disks.")
    protected = protected_paths(paths)
    registry = media_registry()
    result = []
    for name in listing["WholeDisks"]:
        if not isinstance(name,str) or not DISK.fullmatch(name) or name in protected:
            continue
        try:
            info = diskutil("info", "-plist", name)
            disk = eligible(info, registry.get(name,{}), name, protected)
            if disk:
                result.append(disk)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return result

def validate_size(disk, size):
    if type(size) is not int or size <= 0 or size > disk["size"] or size % disk["block"]:
        raise ValueError("Card too small or incompatible block size. Use a card at least as large as the original.")

def matching_disk(expected, paths, size):
    current = next((d for d in scan(paths) if d["id"] == expected["id"]), None)
    if current != expected:
        raise ValueError("Destination changed, disappeared or is no longer eligible. Scan again.")
    validate_size(current, size)
    return current

def progress(stage, done, total, start, emit, force=False):
    emit({"stage":stage,"done":done,"total":total,
          "speed":done/max(time.monotonic()-start,.01)})

def image_pass(source, total, expected, emit, stage, output=None):
    source.seek(0)
    digest = hashlib.sha256()
    count = 0
    start = last = time.monotonic()
    progress(stage,0,total,start,emit)
    with gzip.GzipFile(fileobj=source,mode="rb") as gz:
        while True:
            data = gz.read(CHUNK)
            if not data: break
            count += len(data)
            if count > total: raise ValueError("Image is larger than its recorded size.")
            digest.update(data)
            if output is not None:
                pos = 0
                while pos < len(data):
                    n = os.write(output,data[pos:])
                    if n <= 0: raise IOError("Short write to card.")
                    pos += n
            if time.monotonic()-last >= .4:
                progress(stage,count,total,start,emit)
                last = time.monotonic()
    if count != total or digest.hexdigest() != expected:
        raise ValueError("Backup image size or SHA-256 mismatch.")
    progress(stage,count,total,start,emit)

def readback(fd,total,expected,emit):
    os.lseek(fd,0,os.SEEK_SET)
    count=0; digest=hashlib.sha256(); start=last=time.monotonic()
    progress("Verifying card",0,total,start,emit)
    while count < total:
        data=os.read(fd,min(CHUNK,total-count))
        if not data: raise IOError("Card read ended early.")
        count+=len(data); digest.update(data)
        if time.monotonic()-last >= .4:
            progress("Verifying card",count,total,start,emit);last=time.monotonic()
    if digest.hexdigest()!=expected: raise ValueError("Card read-back SHA-256 mismatch.")
    progress("Verifying card",count,total,start,emit)

def valid_request(req):
    if not JOB.fullmatch(req.get("job","")) or not HASH.fullmatch(req.get("sha256","")):
        raise ValueError("Invalid restore request.")
    if req.get("expiry",0)<time.time(): raise ValueError("Restore request expired.")
    disk=req["disk"]
    if not DISK.fullmatch(disk.get("id","")):
        raise ValueError("Invalid destination.")
    if req.get("shrink",False) is True:
        if (type(req["bytes"]) is not int or req["bytes"] <= disk["size"]
                or req["bytes"] % 512 or disk["block"] != 512):
            raise ValueError("Fit-to-card requires a smaller 512-byte-sector card.")
        validate_size(disk,disk["size"])
    else:
        validate_size(disk,req["bytes"])
    if "original_image" in req and (not isinstance(req["original_image"],str)
            or not Path(req["original_image"]).is_absolute()):
        raise ValueError("Invalid original image path.")
    if not isinstance(req.get("image"),str) or not Path(req["image"]).is_absolute():
        raise ValueError("Invalid source image.")
    if any(str(req.get(key, "")).endswith(".tar.gz") for key in ("image", "original_image")):
        raise ValueError("LibreELEC settings archives cannot be written to a disk.")


def worker(req,emit):
    if sys.platform!="darwin" or os.geteuid()!=0:
        raise ValueError("The writer requires macOS administrator authorization.")
    valid_request(req)
    if req.get("shrink"):
        raise ValueError("The writer accepts only fully prepared images that fit.")
    target=req["disk"]; total=req["bytes"]; expected=req["sha256"]
    source_path=Path(req["image"])
    paths=[Path("/"),source_path,Path(req["state"]),HERE]
    if req.get("original_image"):
        paths.append(Path(req["original_image"]))
    # A second root-side check, independent from the dashboard.
    matching_disk(target,paths,total)
    rawfd=os.open(source_path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        with os.fdopen(rawfd,"rb") as source:
            rawfd=None
            before=os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size!=req["compressed"]:
                raise ValueError("Source is not the selected regular backup file.")
            image_pass(source,total,expected,emit,"Checking backup")
            after=os.fstat(source.fileno())
            if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
                raise ValueError("Backup changed during verification.")
            matching_disk(target,paths,total)
            emit({"stage":"Unmounting card","done":0,"total":total,"speed":0})
            # No force: fail if any volume is in use.
            run("/usr/sbin/diskutil","unmountDisk","/dev/"+target["id"])
            matching_disk(target,paths,total)
            raw="/dev/r"+target["id"]
            node=os.lstat(raw)
            if not stat.S_ISCHR(node.st_mode): raise ValueError("Destination is not a raw character device.")
            fd=os.open(raw,os.O_RDWR|os.O_NOFOLLOW|os.O_EXCL)
            try:
                if os.fstat(fd).st_rdev!=node.st_rdev or not stat.S_ISCHR(os.fstat(fd).st_mode):
                    raise ValueError("Raw device changed.")
                matching_disk(target,paths,total)
                block=struct.unpack("=I",fcntl.ioctl(fd,0x40046418,b"\0"*4))[0]
                blocks=struct.unpack("=Q",fcntl.ioctl(fd,0x40086419,b"\0"*8))[0]
                if block!=target["block"] or block*blocks!=target["size"]:
                    raise ValueError("Opened device geometry changed.")
                os.lseek(fd,0,os.SEEK_SET)
                image_pass(source,total,expected,emit,"Writing card",fd)
                # Raw device writes are synchronous at the driver boundary;
                # ask the kernel to flush the device before rereading.
                fcntl.ioctl(fd,0x20006416,0)  # DKIOCSYNCHRONIZECACHE
                readback(fd,total,expected,emit)
            finally:
                os.close(fd)
            # Do not eject a different device if the identifier was recycled.
            matching_disk(target,paths,total)
            try:
                run("/usr/sbin/diskutil","eject","/dev/"+target["id"])
                message="Written and SHA-256 verified. Card ejected; safe to remove."
            except subprocess.SubprocessError:
                message="Written and SHA-256 verified. Eject the card in Finder before removing."
            if req.get("resized"):
                message="Fitted image: "+message+" Original backup unchanged."
            emit({"stage":"Complete","done":total,"total":total,"speed":0,"message":message})
    finally:
        if rawfd is not None: os.close(rawfd)

def atomic(path,data):
    temp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
    try:
        with temp.open("x") as f: json.dump(data,f)
        os.replace(temp,path)
    finally: temp.unlink(missing_ok=True)

def launcher_path(directory, job):
    if not JOB.fullmatch(job):
        raise ValueError("Invalid restore job identifier.")
    return directory/("restore-"+job+".command")

def askpass_path():
    return HERE.parent/"PiVaultAskPass"

def launch_terminal(request, job, graphical=False):
    if sys.platform!="darwin" or os.geteuid()==0:
        raise ValueError("Run Pi Vault as your normal macOS user.")
    if graphical and not os.access(askpass_path(),os.X_OK):
        raise ValueError("Password window helper not installed. Use the complete Mac build or Terminal approval.")
    path=launcher_path(request.parent,job)
    command=shlex.join([sys.executable,str(HERE),"--authorize",str(request),job])
    # Both modes originate from Terminal, whose disk access worked on Big Sur.
    # open -g -j requests a background/hidden launch; Terminal preferences may
    # still make its window visible. No Apple Events or Accessibility needed.
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o700)
    with os.fdopen(fd,"w") as script:
        script.write("#!/bin/bash\nexec "+command+"\n")
    try:
        args=["/usr/bin/open"]
        if graphical: args.extend(["-g","-j"])
        subprocess.run(args+["-a","Terminal",str(path)],check=True,
                       stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
    except Exception:
        path.unlink(missing_ok=True)
        raise

def launch_native(request,job):
    launch_terminal(request,job,graphical=True)

def sudo_worker_args(graphical):
    args=["/usr/bin/sudo","-k"]
    env=None
    if graphical:
        helper=askpass_path()
        if not os.access(helper,os.X_OK):
            raise ValueError("Password window helper unavailable. Choose Terminal approval.")
        # sudo invokes this helper as the interactive password reader, with
        # its own private stdout pipe. Pi Vault's server never sees the password.
        args.append("-A")
        env={**os.environ,"SUDO_ASKPASS":str(helper)}
    return args+[sys.executable,"-I",str(HERE),"--worker"],env

class Restore:
    def __init__(self,manager):
        self.m=manager
        self.request=manager.state_dir/"restore-request.json"
        self.status_file=manager.state_dir/"restore-status.json"
        self.lockfile=manager.state_dir/"restore.lock"

    def status(self):
        try:
            req=json.loads(self.request.read_text())
            state=json.loads(self.status_file.read_text())
            if state.get("job")!=req.get("job"): return {}
            if state.get("stage")=="Awaiting authorization" and req["expiry"]<time.time():
                state.update(stage="Expired",message="Request expired. Start again.")
            elif state.get("stage") not in FINAL|{"Awaiting authorization"}:
                with self.lockfile.open("a") as lock:
                    try:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        state.update(stage="Failed",message="Restore process stopped. The card may be incomplete.")
                    except BlockingIOError: pass
            state.pop("command",None)
            return state
        except (OSError,ValueError,KeyError): return {}

    def busy(self):
        s=self.status()
        return bool(s and s.get("stage") not in FINAL)

    def disks(self):
        return scan([Path("/"),self.m.state_dir,self.m.backup_dir,HERE])

    def prepare(self,body):
        with self.m.lock,self.lockfile.open("a") as guard:
            try: fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise ValueError("A restore is already running.")
            # We own the lock. Only a still-pending request (not a stale
            # crashed worker's status) can prevent a new request.
            if self.status().get("stage")=="Awaiting authorization" or any(self.m.is_active(d["id"]) for d in self.m.devices):
                raise ValueError("Finish all backup or restore jobs first.")
            device=self.m.get(body["device"])
            meta=next((b for b in self.m.backups(device) if b["file"]==body["file"] and b.get("location","local")==body.get("location","local")),None)
            if not meta: raise ValueError("Backup no longer available.")
            if (device.get("platform") == "libreelec" or meta.get("platform") == "libreelec"
                    or not meta["file"].endswith(".img.gz")):
                raise ValueError("LibreELEC settings archives must be restored in LibreELEC, not written to a disk.")
            disk=next((d for d in self.disks() if d["id"]==body.get("disk") and d["registry"]==body.get("registry")),None)
            if not disk: raise ValueError("Card changed or is not eligible. Scan again.")
            if body.get("confirm")!="ERASE "+disk["id"]: raise ValueError("Type the exact erase confirmation.")
            mode=body.get("authorization","terminal")
            if mode not in ("native","terminal"):raise ValueError("Invalid authorization mode.")
            req={"job":uuid.uuid4().hex,"disk":disk,"bytes":meta["raw_bytes"],"authorization":mode,
                 "sha256":meta["sha256_uncompressed"],"compressed":meta["compressed_bytes"],
                 "image":str(self.m.source_path(device,meta)),"state":str(self.m.state_dir),
                 "expiry":time.time()+1200}
            if body.get("shrink") is True and req["bytes"] > disk["size"]:
                from shrink import tools_available
                if not tools_available():
                    raise ValueError("Fit-to-card tools are not installed. Use the complete Pi Vault Mac build.")
                req["shrink"]=True
            valid_request(req)
            atomic(self.request,req)
            atomic(self.status_file,{"job":req["job"],"stage":"Awaiting authorization","done":0,
                "total":req["bytes"],"speed":0,"authorization":mode,
                "message":"Opening Pi Vault password window through the background restore launcher." if mode=="native" else "Opening Mac Terminal automatically for administrator approval.",
                "target":disk["id"],"name":disk["name"],
                "source_name":meta.get("device_name") or device["name"],
                "source_file":meta["file"],
                "source_location":meta.get("location","local"),
                "target_registry":disk["registry"],
                "source_created":meta.get("created") or meta.get("started_at")})
        # Release the lock before launching Terminal: the authorized client
        # must acquire this same lock. The pending request reserves the job.
        try:
            (launch_native if mode=="native" else launch_terminal)(self.request,req["job"])
        except Exception as exc:
            with self.m.lock,self.lockfile.open("a") as guard:
                try:
                    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    state=self.status()
                    if state.get("job")==req["job"] and state.get("stage")=="Awaiting authorization":
                        state.update(stage="Failed",message="Could not start administrator approval: "+str(exc))
                        atomic(self.status_file,state)
                except BlockingIOError:
                    pass
            return self.status()
        return self.status()

    def cancel(self):
        with self.m.lock,self.lockfile.open("a") as lock:
            try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise ValueError("Restore is running; do not unplug the card.")
            s=self.status()
            if s.get("stage")!="Awaiting authorization": raise ValueError("No pending request.")
            s.update(stage="Cancelled",message="Pending request cancelled.")
            s.pop("command",None);atomic(self.status_file,s)
            launcher_path(self.request.parent,s["job"]).unlink(missing_ok=True)

def authorize(request,job):
    if sys.platform!="darwin" or os.geteuid()==0:
        raise ValueError("Run this command as your normal Mac user, not with sudo.")
    if not JOB.fullmatch(job): raise ValueError("Invalid job identifier.")
    directory=request.parent
    status=directory/"restore-status.json"
    with (directory/"restore.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        req=json.loads(request.read_text()); old=json.loads(status.read_text())
        if job!=req["job"] or job!=old["job"] or old["stage"]!="Awaiting authorization":
            raise ValueError("Request no longer pending.")
        valid_request(req)
        launcher_path(directory,job).unlink(missing_ok=True)
        def emit(data):
            info={**old,"message":"",**data};info.pop("command",None);atomic(status,info)
            print(info["stage"], str(info.get("done",0))+"/"+str(info.get("total",0)),info.get("message",""),flush=True)
        proc=None
        caf=None
        staging=None
        try:
            capacity_check=req["disk"]["size"] if req.get("shrink") else req["bytes"]
            matching_disk(req["disk"],[Path("/"),Path(req["image"]),directory,HERE],capacity_check)
            print("Pi Vault restore — destination:",req["disk"]["id"],req["disk"]["name"],req["disk"]["size"],"bytes")
            print("ALL DATA ON THIS CARD WILL BE ERASED. The erase confirmation was entered in Pi Vault.")
            caf=subprocess.Popen(["/usr/bin/caffeinate","-i","-m","-w",str(os.getpid())])
            if req.get("shrink"):
                from shrink import prepare_image
                staging=tempfile.TemporaryDirectory(prefix="fit-card-",dir=directory)
                req=prepare_image(req,staging.name,emit)
                # The original user confirmation is still reserved by this
                # lock. Refresh only the writer's short authorization window.
                req["expiry"]=time.time()+1200
                valid_request(req)
                matching_disk(req["disk"],[Path("/"),Path(req["image"]),Path(req["original_image"]),directory,HERE],req["bytes"])
            graphical=req.get("authorization")=="native"
            if graphical:
                emit({"stage":"Authorizing","message":"Enter your Mac login password in the Pi Vault password window. Terminal runs in the background where supported."})
            else:
                print("Enter the Mac administrator password to authorize. You may minimize this window afterwards.")
                emit({"stage":"Authorizing","message":"Enter your Mac administrator password in the Terminal window that opened automatically."})
            args,env=sudo_worker_args(graphical)
            proc=subprocess.Popen(args,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                proc.stdin.write(json.dumps(req));proc.stdin.close()
            except BrokenPipeError:
                # A cancelled/denied prompt can exit before it reads the request.
                with contextlib.suppress(BrokenPipeError):proc.stdin.close()
            complete=None; failure=None
            for line in proc.stdout:
                item=json.loads(line)
                if item.get("stage")=="Complete": complete=item
                elif item.get("stage")=="Failed": failure=item.get("message")
                else: emit(item)
            if proc.wait()!=0 or complete is None:
                message=failure or ("Password approval cancelled or failed; no successful restore was reported." if graphical else "Restore writer failed. Check the Terminal output; card may be incomplete.")
                if graphical: message+=" Rescan and choose Terminal approval to retry after the job stops."
                raise RuntimeError(message)
            emit(complete)
        except (Exception,KeyboardInterrupt) as exc:
            if proc and proc.poll() is None:
                proc.terminate()
                with contextlib.suppress(Exception): proc.wait(timeout=10)
            emit({"stage":"Failed","message":str(exc) or "Restore interrupted. Card may be incomplete."})
        finally:
            if caf: caf.terminate()
            if staging: staging.cleanup()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--authorize",nargs=2)
    p.add_argument("--worker",action="store_true")
    a=p.parse_args()
    os.umask(0o077)
    if a.worker:
        try:
            if sys.platform!="darwin" or os.geteuid()!=0: raise ValueError("Not an authorized macOS writer.")
            fd=os.open("/var/run/pi-vault-restore.lock",os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,"w") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                req=json.load(sys.stdin)
                worker(req,lambda e: print(json.dumps(e),flush=True))
        except (Exception,KeyboardInterrupt) as exc:
            message=str(exc) or "Interrupted"
            print(message,file=sys.stderr)
            print(json.dumps({"stage":"Failed","message":message}),flush=True)
            sys.exit(1)
    elif a.authorize:
        authorize(Path(a.authorize[0]),a.authorize[1])
    else: p.error("Use the Restore tab to generate a request.")
if __name__=="__main__": main()
