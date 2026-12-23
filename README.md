# Pi Vault 2.0.0-beta.2 — native Mac app

**Development beta.** The stable v1.2.1 remains available on main and in Releases. See [Mac app installation, build and rollback instructions](MAC_APP.md). Intel Mac installer targets macOS 11 (Big Sur) or newer. New native AppKit/WebKit window, bundled Python, and local background service; the original backup and restore engine is unchanged.

---

## Original Pi Vault 1.2.1 documentation (legacy launcher)

A private, local Raspberry Pi backup manager for macOS. It creates compressed full-disk images over SSH while your Pi is running. The Mac performs compression and verification. No accounts, cloud services, Python packages, subscriptions or port forwarding are needed.

## Quick start

1. Unzip this archive into a **permanent local folder**, for example `~/Applications/PiVault`. Do not run it from inside the ZIP or move the folder after installing the optional background service.
2. Open Terminal and run `python3 --version`. Python 3.9 or newer is required. If unavailable, install Python 3 from https://www.python.org/downloads/macos/ or use your existing Homebrew Python. Nothing from pip is required.
3. Double-click **Start Pi Vault.command**. It launches the dashboard at **http://127.0.0.1:8765**.
4. Double-click **Connect a Raspberry Pi.command** once for **each Pi**. Enter its IPv4 address or hostname, existing SSH username and port (usually 22). Follow the SSH and sudo prompts. Enter passwords only in Terminal; Pi Vault never stores them.
5. In the dashboard, select **Add Raspberry Pi**. Enter the same connection details. Give it a friendly name, such as Homebridge, Pi-hole, Docker or Zigbee2MQTT.
6. Click **Test connection**, then **Back up now**. Wait for both Imaging and Verifying to finish.
7. Repeat for all your Pis. You can use **Back up all** to queue them one after another.
8. Test a restore on a spare SD card before relying on any backup. You may then enable each Pi's daily schedule.

If double-clicking a script is blocked by macOS, open Terminal, type `bash ` (with a space), drag the desired .command file into Terminal, then press Return. This runs the local script without changing system security settings. Review the included source scripts before running them. If `Start` reports that port 8765 is already in use, close the other application or check whether Pi Vault is already running.

## SSH and network requirements

- Your Mac must be able to connect to the Pi's SSH port on your LAN. With UniFi VLANs, permit only the necessary Mac-to-Pi SSH traffic; no internet-facing port or new forwarding is required.
- SSH must already be enabled. Use the Pi's actual existing login name (modern Raspberry Pi OS may not have a user named pi).
- First-time SSH setup normally asks you to trust a host key. Check the fingerprint from a trusted Pi session: `sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the Pi. Match the key type/fingerprint shown by SSH; if SSH negotiates a different key type, check that key's public file instead. If a trusted host key changes, investigate before replacing the known-hosts entry.
- The setup script installs a dedicated Ed25519 backup key on your Mac at `~/.ssh/pi-vault_ed25519`. Its matching authorized key on the Pi is forced to a narrow command wrapper with OpenSSH's `restrict` option. Only `info` and `image` are accepted. The wrapper permits neither a normal shell nor port forwarding.
- The script adds root-owned helpers at `/usr/local/sbin/pi-vault-backup` and `/usr/local/bin/pi-vault-ssh`, and a sudoers rule for those two exact operations. This is required because reading a whole disk needs root access. Ordinary SSH remains unchanged.
- This assumes a conventional Raspberry Pi OS/Debian setup with root and boot partitions on the same single physical disk. Standard microSD and USB SSD installs are supported by the detection logic. Separate boot disks, encrypted/mapper devices, LVM, RAID, network boot/root, overlay roots and other unusual storage layouts are not supported. The helper attempts to reject those layouts. Check the detected disk in the dashboard.
- IPv4 and normal hostnames are supported. Use DHCP reservations or stable hostnames. If you need to change connection details after verified images exist, register a new Pi rather than mixing backup histories.

## Storage and retention

Default backup directory (not inside Documents, Desktop or iCloud):

`~/PiBackups/`

Each registered Pi gets a unique ID directory, with image files named by UTC time. Use Backup history → Copy path to locate the image in Finder. The adjacent .json sidecar contains its source disk, device name, byte count, completion time, compressed size and SHA-256 of the uncompressed data.

Settings and recent activity are stored in:

`~/Library/Application Support/Pi Vault/`

The default retention is seven verified images **per Pi**. It is configurable from 1 to 90. After a successful new backup, old managed image/sidecar pairs above the retention limit are deleted. A failed or cancelled backup does not delete older backups. Removing a registered Pi from the dashboard leaves all its existing files on disk; that device's files no longer appear in inventory or managed retention.

Raw disk size includes free and unused sectors. Compression savings depend on existing disk contents; allow room for an image approaching the entire source disk's capacity, as well as the other retained backups. Pi Vault requires at least 2 GiB free to start and stops streaming when its periodic free-space check falls below 1 GiB. These are conservative guards, not a guarantee against simultaneous writes by other applications.

If you want to use a locally attached drive rather than the internal Mac SSD, stop Pi Vault first and choose a new location, for example:

```bash
cd ~/Applications/PiVault
PIVAULT_BACKUP_DIR="/Volumes/PiBackupDrive/PiBackups" python3 app.py --open
```

The external volume must be mounted; use an encrypted APFS drive if these images include confidential information. Pi Vault does not move existing images automatically. To install the background service with the same external destination, stop the foreground app and run:

```bash
PIVAULT_BACKUP_DIR="/Volumes/PiBackupDrive/PiBackups" python3 app.py --install-agent
```

Do not put the backup path inside a cloud-synced folder. A raw image contains the entire Pi, including credentials, private keys and databases. Backups themselves are **not application-encrypted**. Use FileVault and/or an encrypted external disk. Keep the Mac key private. A backup on the Mac is not a substitute for a separate offline copy if both machines are lost or damaged.

## Automatic backups

Use the device's Edit button to turn on Daily automatic backup, choose a local Mac time and set retention. Jobs queue serially, including manual jobs. Scheduling checks every 20 seconds. When the Mac wakes up after today's scheduled time and Pi Vault is running, today's job queues once. If the Pi is offline or a job fails, it records failure; click Back up now to retry. It will try again the next scheduled day. Days during which the Mac never ran Pi Vault are not replayed.

To keep the manager running without leaving a Terminal window open:

1. Wait for all current jobs to finish.
2. Stop Pi Vault in its Terminal window with Control-C.
3. Double-click **Install Background Service.command**. Approve the prompt. It installs a user-level macOS LaunchAgent, which starts at login.
4. Visit http://127.0.0.1:8765 whenever you need the dashboard.

Pi Vault attempts to keep the Mac awake during imaging and verification using macOS caffeinate. Closing a laptop lid or shutting down can interrupt backups. Neither the scheduler nor the LaunchAgent wakes a sleeping or powered-off Mac. Keep the Mac plugged in/open if you want overnight jobs. The Mac and Pi must both have LAN connectivity.

The background service writes its process log to `~/Library/Application Support/Pi Vault/service.log`. The dashboard records the last 300 job events locally and displays the most recent 50 on Backup history. Failed backups also attempt a local macOS notification; notification visibility depends on macOS permissions and settings. No emails or external alerts are sent.

To stop automatic startup, finish current jobs and double-click **Remove Background Service.command**. Existing images and configuration are retained.

## What verification does and does not mean

The helper flushes pending writes with sync just before reading the disk; it does not freeze the filesystem. This is a read-only, **non-atomic live disk image**, not a point-in-time snapshot.

The manager:
- detects the disk size through SSH;
- streams exactly that many raw bytes from the physical disk;
- checks SSH/dd exit status and rejects short or oversized streams;
- computes SHA-256 while compressing and writing the image;
- reads the entire gzip file back, checks gzip integrity, length and the raw SHA-256;
- saves a success sidecar only after that check passes.

Verification proves the received image matches the image written on the Mac at creation. It **does not** prove the source filesystem was consistent, its application databases were healthy, or that it will boot. Scheduled images may still be corrupted logically if changes occur during imaging. Keep services running if that is important, but use application-aware backups alongside this app: Homebridge's built-in backup, Pi-hole's Teleporter export, Zigbee2MQTT coordinator/network and data backups, and each Docker application's supported database/export process (such as the medication tracker database's supported backup method). Follow the applications' backup procedures and test them regularly. If you can briefly quiesce specific write-heavy services during an imaging window, consistency improves but is still not guaranteed. Pi Vault never stops your services automatically.

Do not interrupt a backup by closing Terminal or quitting the background service. Use Cancel in the dashboard first and wait for it to finish. If the Mac crashes or is powered off during backup, incomplete .partial files may remain. They are not counted as verified images. After stopping Pi Vault, you can manually remove orphaned .partial files to free space. Do not delete a valid .img.gz unless you intend to lose that backup.

## Restore a verified image on a spare SD card

**Restoring overwrites the entire destination SD card.** Double-check that it is the correct removable card. Do not test a restore on your original Pi card. Use an SD card or USB disk with actual capacity at least as large as the original source disk, not merely the same advertised size.

1. Open Backup history; copy the image path and locate its .json sidecar.
2. In Terminal, set the path using the actual copied file path (paste it between the quotes):

```bash
image="/absolute/path/to/the-backup.img.gz"
mkdir -p "$HOME/PiRestore"
gzip -t "$image"
(set -o noclobber; gzip -dc "$image" > "$HOME/PiRestore/restore.img")
shasum -a 256 "$HOME/PiRestore/restore.img"
```

If gzip reports an error, stop. The decompression writes the full raw image; check that you have enough free space. The noclobber option stops if restore.img already exists. Compare the SHA-256 with `sha256_uncompressed` in the sidecar. If either fails, do not write that image.
3. Open Raspberry Pi Imager on the Mac, choose **Use custom**, and pick `~/PiRestore/restore.img`.
4. Select the correct blank SD card/USB device. Do not apply OS customisation that might change your existing account or settings.
5. Write and verify the card using Imager. Try booting it in a spare Pi of a compatible model or with the original Pi disconnected. Avoid two copies of the same hostname, MAC-dependent network configuration, Homebridge instance or Zigbee network operating simultaneously. Check service data and configuration, not just whether the operating system boots.
6. After a successful restore test, dispose of temporary decompressed images securely if they are no longer needed.

## Troubleshooting

- **Connection failed:** check the IP/hostname and SSH port, VLAN/firewall access and username. Run the Connect script again; read the exact SSH error. A dedicated key will not work for an ordinary shell by design.
- **Permission denied:** ensure setup completed and the existing Pi user was allowed to use sudo. Never make all commands passwordless just to fix this.
- **Host key verification failed:** verify the Pi's fingerprint via a trusted access path before updating the correct known-hosts entry. Never disable StrictHostKeyChecking.
- **Unexpected storage layout:** do not force imaging of a guessed drive. This release only supports conventional single-disk installations.
- **No progress:** large full-disk reads are slow, and verification rereads the entire compressed image. A 120-second data stall or broken SSH connection causes a failure. Check link quality and Pi load.
- **Low storage:** prune unneeded backups intentionally or move the backup storage to a larger local encrypted drive.
- **Stop access on a Pi:** remove only the authorized_keys line ending in `pi-vault` for this key from that account, then remove the corresponding `/etc/sudoers.d/pi-vault-USERNAME` rule with sudo. If no other Pi Vault users are configured, remove the two installed helper files. Be careful not to remove your usual SSH key or sudo rules. The Mac's dedicated private/public keys can be removed after all Pis have been disconnected.

## Validation and scope

Sixteen automated Python tests are included (run from the PiVault folder using `python3 -m unittest -v test_app`). They exercise synthetic image transfers, SHA verification, errors, cancellation, retention, persistence, scheduling, request protections and input validation. They do not run on actual Pi hardware, macOS, Apple notification services or SD cards. A live browser could not be launched in the build environment; the dashboard JavaScript and local HTTP endpoints were checked separately.

Version 1.2.1 is a starting implementation. It is not a substitute for a tested, application-consistent disaster recovery plan.

## Restore directly to an SD card (updated in version 1.2.1)

This feature uses a separate administrator-authorized writer, launched automatically in Mac Terminal. The ordinary dashboard and backup processes remain unprivileged. No password is stored or sent to the web app.

1. Complete all backup jobs. Insert a spare SD card using an external USB reader, and disconnect other removable drives. Do not use your original Pi card.
2. Open **Restore** in Pi Vault. Select a verified image then click **Scan for SD cards**.
3. Select the card by its name, device identifier and exact capacity. It must be at least as large in actual bytes as the original and have compatible sector alignment. The displayed card must be the one you intend to erase.
4. Type the exact confirmation shown (for example, ERASE disk5). Click **Start restore**.
5. A Terminal window opens automatically. Enter your Mac administrator password when sudo prompts you. No commands need to be copied or pasted. Pi Vault does not receive the password. The authorization request expires after 20 minutes if it hasn't reached the privileged writer.
6. Keep Pi Vault and the automatically opened Terminal window running; minimize the Terminal window and watch the dashboard. Pi Vault verifies the complete compressed backup against its SHA-256 and size BEFORE it unmounts or writes the card. It rechecks the disk's eligibility and registry identity, unmounts without force, streams the image, flushes the raw device and reads back every written byte. A SHA-256 mismatch or an error is not a successful restore.
7. Wait for **Complete** and the eject result. If automatic eject fails, eject the card using Finder/Disk Utility before removal; if macOS asks to initialize an unrecognized Linux filesystem, choose Ignore, not Initialize. Do not remove the card while a write or verification is running.
8. Test the card in the Pi with the original card set aside. A larger replacement card may require expanding its root filesystem separately.

**Protection and compatibility:** Pi Vault accepts only whole, writable physical disks with explicit removable-media properties (external, or the recognized built-in USB SD Card Reader) and matching I/O Registry identity. It excludes disk0, APFS physical stores, the system disk, and the disks holding its files and backup storage. The privileged writer independently repeats these checks, compares the opened device's actual sector geometry, and keeps the same raw device descriptor throughout writing and verification. No forced unmount or automatic passwordless sudo rule is added. The scan intentionally refuses ambiguous media, including unrecognized built-in SD readers or USB adapters; try an external removable SD reader. An unsupported cache-flush operation is treated as a failure, not a verified success. These checks reduce risk but are not a substitute for carefully identifying the card and disconnecting other removable devices.

To cancel before the Terminal writer starts, use Cancel pending restore. At the password prompt you can press Control-C before authorizing. Once approved, interruption can leave the card incomplete; never close the restore Terminal or unplug the card during writing. Scheduled and manual backup jobs are paused/rejected while a restore request is pending or running and resume their usual scheduling afterward. Your existing backup files are only read, not modified by restore.

The tests are synthetic: 16 existing backup tests plus 26 restore tests cover guard conditions, changed device identity, size/alignment checks, pre-write verification, read-back, confirmation, cancellation, and existing backup behavior. The real macOS hardware path, Terminal launch and administrator prompts and USB reader behavior have not been exercised in the build environment. Terminal auto-launch and privileged writing are mocked in tests. Test with a disposable spare card first. If detection or authorization fails, the existing manual Raspberry Pi Imager route remains available.

## 1.1.1 — Built-in SD reader fix

The built-in Mac SD Card Reader may report its location as Internal even when its SD card is removable. This version recognizes the exact USB SD Card Reader hardware name while keeping the disk0, APFS, system/source disk, physical whole-disk, writable/removable and I/O Registry checks intact. Detection was tested against synthetic records matching the reported 30.9 GB reader; hardware validation is still required.

## 1.2.1 — Automatic Terminal authorization

The native AppleScript administrator launch in 1.2 could be denied raw disk access even after administrator approval. This version opens a locally generated private Terminal command automatically and returns to the original sudo-based writer. No passwords are stored and no broad permission is granted by Pi Vault. If you granted Python Full Disk Access while debugging version 1.2, try removing that extra grant before using this version. Do not change SIP or system privacy databases.
