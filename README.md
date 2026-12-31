# Pi Vault

**Back up running Raspberry Pis to your Mac — and restore verified images directly to a spare SD card.**

Pi Vault is a local-only macOS backup manager. It streams full-disk images over SSH, compresses them on your Mac, verifies them with SHA-256, and lets you manage multiple Pis from one dashboard. Your Pis can remain running; there is no cloud storage, subscription or port forwarding required.

## Download the Mac app

| | Current Mac app |
|---|---|
| Version | **2.0.0 Beta 9** |
| Mac | Intel (x86_64) |
| macOS | Big Sur 11.0 or newer, including 11.7.11 |
| Installer | Drag-and-drop DMG inside a ZIP |
| Python | Included — no separate installation |
| Status | Development beta; retain v1.2.1 as a tested fallback |

**[Download the latest successful Pi Vault Intel Mac build](https://github.com/knobby888/PiVault/actions/workflows/mac-beta.yml)**

Sign in to GitHub, choose the latest successful build of Beta 9 or newer, scroll down to **Artifacts**, and select **PiVault-Mac-beta-x86_64**. The ZIP contains the versioned DMG and its SHA-256 checksum. The [previous Beta 6 installer](https://github.com/knobby888/PiVault/actions/runs/51744955276/artifacts/17832516992) remains available as a fallback. Do not install an unfinished or failed build.

For future versions, see [Mac app builds](https://github.com/knobby888/PiVault/actions/workflows/mac-beta.yml). Choose a successful build on the `mac-app-beta` branch and download its Intel artifact. GitHub Actions artifacts have a retention period and can expire. Apple Silicon is not currently built automatically.

The native app is ad-hoc signed, not Apple Developer ID signed or notarized. No paid Apple Developer membership is required for personal use. If your browser reports a dangerous download, **do not disable Safe Browsing or override an unexplained warning**. Verify the source and checksum, investigate the warning, or build the app from the published source if appropriate. A successful build and matching checksum do not guarantee malware-free software.

## Install or upgrade

1. If you already use Pi Vault, wait for **all backups and restores to finish**. Keep the older application and its backups.
2. Stop the old version:
   - For the v2 beta, choose **Pi Vault → Stop Backup Service and Quit…**. Keep your start-at-login preference if you want it to remain enabled.
   - For v1.2.1, double-click **Remove Background Service.command** if you installed its background service. Otherwise press Control-C in the old dashboard's Terminal window after jobs finish.
3. Unzip the downloaded ZIP, then double-click the `PiVault-2.0.0-beta.17-x86_64.dmg` file.
4. Drag **Pi Vault.app** into **Applications**. If upgrading, replace the existing Pi Vault app. Eject the disk image.
5. Open Pi Vault from Applications; optionally drag its icon to your Dock for easy access.
6. If macOS reports an unidentified developer, first verify the download. On Big Sur, the per-app approval is in **System Preferences → Security & Privacy → General → Open Anyway**, if offered. Do not disable Gatekeeper or SIP. Do not open software that macOS identifies as malicious.

Existing registered Pis, SSH keys, backup images and default settings remain in their existing locations. You do **not** need to reinstall the helpers on Pis that already work.

**Custom backup folders:** If you used non-default paths set via environment variables in v1.2.1, keep using that version until you have verified your storage configuration. The beta defaults to `~/PiBackups/`; it does not move your images.

## First-time Raspberry Pi setup

Repeat once for each Pi you want to back up. Previously configured Pis can skip this step.

### On the Raspberry Pi

- Make sure it boots normally and runs a supported Raspberry Pi OS/Debian single-disk installation.
- Enable SSH if it is disabled (Raspberry Pi OS configuration, or `sudo raspi-config` → Interface Options → SSH).
- Find the Pi's IP address or hostname, its actual existing SSH username and password, and SSH port (normally 22). The account needs permission to use sudo during setup.
- Your Mac must be able to reach that Pi over your local network. For VLANs, allow Mac-to-Pi SSH traffic only as needed.

### In Pi Vault on your Mac

1. Open **Devices → Connect a Raspberry Pi…** from the app menu bar.
2. The setup Terminal opens automatically. Enter the Pi IP address/hostname, SSH username and port.
3. If prompted to trust a new SSH host, verify the fingerprint through a trusted Pi session first. Enter the **Pi's** normal SSH and sudo passwords only when prompted in Terminal.
4. Wait for **Success** from the restricted backup-key test.
5. Return to Pi Vault and click **Add Raspberry Pi**. Supply the same address, username and port and a descriptive name.
6. Click **Test connection**. Then click **Back up now**.

The setup installs a dedicated restricted SSH key, two root-owned backup helpers and narrowly scoped sudo permissions. It does not enable unrestricted passwordless sudo or store your Pi password. See the [detailed v1.2.1 SSH and security documentation](https://github.com/knobby888/PiVault/blob/v1.2.1/README.md#ssh-and-network-requirements).

## Backing up

- **Back up now** starts the selected Pi's backup. **Back up all** queues only included, idle Pis in turn. Use **Edit → Include in Back up all** to exclude an individual Pi. Existing and new Pis are included by default. This switch does not affect individual backups, scheduled backups, existing images or retention.
- Watch the progress through imaging and verification. Wait until both stages succeed.
- On each Overview device tile, **Show Backup in Finder** highlights the latest verified image on your Mac; it is disabled when the Pi has no verified image. This is read-only.
- **Backup history** and **Restore** show the original Pi name, date, exact filename, compressed and original disk sizes, and creation verification status. Restore can filter by Pi; no image is selected automatically.
- New backups use readable filenames such as `Homebridge_2026-12-25_03-00-00-123456Z-a1b2c3d4.img.gz` (UTC timestamp and unique suffix). Earlier timestamp-only files are recognised using their existing metadata; they are not renamed or rewritten. Keep image and JSON sidecar together.
- Retention keeps the configured number of most recent verified images per Pi, regardless of filename format. Older images and their JSON sidecars are removed only after a new successful verified backup. No saved retention settings change on upgrade.
- Cancel immediately requests a safe stop during connection, imaging or verification and shows Cancelling until cleanup is complete. Once a verified image is being saved, cancellation is disabled to protect it. Disk I/O may take time to return. Failed or cancelled jobs discard their partial files and preserve good images. On service start, abandoned Pi Vault partials in registered Pi folders are cleaned up and logged. Unrelated files and complete images without verification metadata are not deleted or listed for restore.
- Use a device's **Edit** settings to enable **Automatic backups**, choose daily, weekly or monthly, the day, local time and retention count (default: seven images per Pi).
- Each Pi has an independent schedule. Weekly backups use your selected weekday; monthly backups use days 1–31, clamping to the last day in shorter months.
- The next due date persists across restarts. If the Mac or Pi is unavailable, one catch-up backup runs once the service is available; failed attempts retry every 15 minutes. A verified manual backup after the due time satisfies that run. Cancelling a due backup skips that occurrence only.
- Existing daily schedules and times are retained. The dashboard shows the next due backup or retry time.
- Keep your Mac awake and on the local network during jobs. Pi Vault attempts to prevent idle sleep during imaging and verification but cannot wake a sleeping or powered-off Mac. Closing the laptop lid can interrupt a job.

### Back up to a local NAS (SMB)

1. Create a dedicated SMB share on your NAS and grant your Mac account read/write access. Use a protected share, not guest access.
2. On your Mac, open Finder → Go → Connect to Server. Enter the share address, e.g. `smb://nas.local/Backups`. Sign in with your NAS credentials and choose to remember them in Keychain.
3. In Pi Vault, select **Edit** on the Pi, set **Backup destination → Local NAS (SMB share)**, enter the same share address and click **Save Raspberry Pi**. The **Connect NAS in Finder** button can open the same connection. No username/password belongs in the URL.
4. The overview shows the selected destination, connection status and available NAS space. Click **Back up now** to test. Images and verification sidecars are archived under `PiVault/<device ID>/` on the selected share.

- Pi Vault only writes to a uniquely mounted SMB share matching its configured address. A disconnect fails safely; no local fallback or local mount directory is created. If Finder can reconnect with Keychain credentials, scheduled retries catch up automatically. If macOS prompts for credentials, sign in before retrying. The generic scheduler retains its 15-minute retry interval.
- Existing Mac images and images on previously configured shares remain in the history and restore list whenever those locations are available. Switching destination does not move or delete files. Retention applies separately to the selected destination after successful verification; disconnected or inactive destinations are not pruned.
- Select an available NAS image in Restore as usual. Keep the NAS mounted throughout verification, SD writing and read-back; network loss can leave the destination SD card incomplete. The same strict removable-disk checks remain in force.
- Pi Vault does not store NAS passwords. Finder/Keychain manages authentication. The app does not encrypt disk images; secure the NAS and restrict access. Use only one Pi Vault writer per device folder.
- This is beta functionality. Test with a spare card and a non-critical Pi before relying on NAS restores. SMB mounting and the native SD writer require testing on your actual Mac/NAS.

### Background service

| App menu | What it does |
|---|---|
| **Launch Pi Vault at login** | Optional user-level backup service and menu bar monitor; off by default |
| **Quit Pi Vault (keep backups running)** | Closes the app window while the backup service continues |
| **Stop Backup Service and Quit…** | Stops the local service when no job is active |
| **Check for Updates…** | Checks successful GitHub builds for a newer compatible version and offers its exact installer link |
| **Automatically check for updates** | Once daily while Pi Vault is open; toggle off to disable public GitHub update checks |
| **Menu bar icon** | Shows active backup or SD restoration progress, queue, due runs, failures and update availability; click to reopen the dashboard |

Close the window to keep the menu bar icon visible; quitting the full app leaves the backup service running but removes the icon. With Launch Pi Vault at login enabled, both start when you log in. You do not need a Terminal window open for normal backups.

Update checks only read the public GitHub repository metadata (no backup data, keys or Pi addresses). Installer download uses GitHub's signed-in browser session. Installation remains explicit because the beta is not notarized. Finish jobs, stop the service, verify the DMG and replace the app. If an older version from the same installation path is running, the native app gracefully requests shutdown; it refuses to interrupt active jobs or stop unrelated installations.

## Restore directly to an SD card

> **WARNING:** Restoring erases the entire selected destination card. Use a spare card, not your original Raspberry Pi card. Disconnect unrelated removable drives before starting.

1. Finish active backup jobs. Insert the spare SD card in your Mac.
2. Open Pi Vault's **Restore** tab and select a verified backup image.
3. Click **Scan for SD cards** and select the correct removable card by name, disk identifier and exact byte capacity. It must hold the verified image, or you can select the safe fit-to-card option if eligible.
4. Type the exact confirmation displayed by Pi Vault, for example `ERASE disk5`. Do not use the example unless it matches the actual selected card.
5. Select **Pi Vault password window** and click **Start restore**. Enter the password for your current Mac administrator account in the separate Pi Vault dialog. It uses sudo’s graphical askpass interface, not the web page or AppleScript elevation. Terminal is launched in the background where supported. If approval fails, choose **Terminal (compatibility fallback)** after the job stops.
6. Keep the restore Terminal session running, even if its window is hidden or minimized. Watch the progress in Pi Vault as it verifies the image, writes the card and reads back the data for post-write verification.
7. Wait for **Complete** and the eject result. If automatic eject fails, eject it through Finder or Disk Utility before removal. If macOS offers to initialize the Linux filesystem, choose **Ignore**, not Initialize.
8. Test booting the replacement card in a compatible Pi, with the original card and original Pi kept safe. Avoid running two identical Pi installations simultaneously on the same network.

**Built-in SD readers:** the recognized removable USB SD Card Reader is supported even when macOS reports its location as Internal. Other ambiguous readers may be intentionally excluded. Pi Vault excludes the internal system disk, APFS physical stores and disks holding its own files or backups. It independently rechecks target identity, capacity, sector geometry and removability before the administrator-authorized write. These protections do not replace careful card identification.

**Permission errors:** Beta 13 replaces the Beta 12 AppleScript authorization path, which could fail on Big Sur. Both approval choices now use the same sudo-based Terminal writer, not a root-level backup service. Do not disable system security or grant broad permissions to fix a restore. Check the error, choose Terminal approval and try a supported spare card/reader. If needed, use the proven v1.2.1 restore flow or [manual Raspberry Pi Imager recovery](https://github.com/knobby888/PiVault/blob/v1.2.1/README.md#restore-a-verified-image-on-a-spare-sd-card).

## Where your files are stored

| Data | Default location |
|---|---|
| Backup images and JSON checksum sidecars | `~/PiBackups/` |
| Device list, settings and activity | `~/Library/Application Support/Pi Vault/` |
| Restricted SSH key | `~/.ssh/pi-vault_ed25519` |
| Native service log | `~/Library/Application Support/Pi Vault/native-service.log` |

Backups contain the entire Pi disk, including credentials and databases; they are not encrypted by Pi Vault. Keep them on protected local storage and maintain a separate offline copy. Do not delete these folders when upgrading or rolling back.

## Troubleshooting

- **The app requires macOS 12:** you have the older Beta 1 installer. Download Beta 9 or later above, which targets macOS 11.
- **Pi Vault cannot start / port 8765 busy:** finish current jobs and stop the old Pi Vault service before launching the new app. Do not force-stop during a restore.
- **SSH connection failed:** check the IP, username, port, SSH service and VLAN/firewall configuration. Re-run the Pi setup menu if needed.
- **SSH host key changed:** verify the Pi's actual fingerprint over a trusted path before updating the Mac's known-hosts entry. Never disable strict host verification.
- **No SD card detected:** confirm the card appears in Disk Utility, is removable and writable, and check the reader. Try an external USB SD reader.
- **Backup or restore verification failed:** do not rely on that image/card. Check available space, card health and network connectivity; run another backup or restore to a spare card.

### Mac + NAS backups (Beta 10)

Edit a Pi, select **Mac + NAS (two verified copies)**, enter the SMB share and set independent Mac and NAS retention. Pi Vault reads the Pi once, saves and verifies the Mac image, then automatically queues a copy to the NAS (normally within 20 seconds). The copy is verified by decompressing it and checking its SHA-256. If the share is offline, the local image stays verified, the copy is pending and retries every 15 minutes without another SSH imaging run. Pending local images are protected from automatic retention and may temporarily exceed the configured count; ensure adequate Mac space. Cancelling a copy defers it, not the original backup. Existing NAS-only and Mac-only choices are unchanged.

Restore scans Mac and all configured or previously registered NAS shares, with counts, location filters, and search. An unavailable share or unreadable folder is shown separately. Images must have a matching valid verification sidecar and registered Pi ID; unlisted files are not treated as verified. If an old image is absent, check the Mac storage path, whether the corresponding Pi is still registered, and whether both image and JSON sidecar exist. Keep the NAS mounted through a NAS restore. The same image checksum and disk protection checks run before SD writing.

The overview shows space used/free for each registered NAS share; shares on the same physical NAS may report the same underlying capacity, so totals are not added together.

**Start minimised at login** controls the background dashboard launch when **Launch Pi Vault at login** is enabled. It defaults on to preserve the existing behaviour. Manual launches still show the window.

## Important limitations and testing

Live full-disk backups are **not atomic filesystem snapshots**. SHA-256 verifies the captured bytes, not that databases or filesystems were consistent while the Pi was running. Retain application-specific exports (for example, Homebridge, Pi-hole and Docker database backups) as well. Always test a spare SD card before relying on a backup for disaster recovery.

Beta 10 adds Mac + NAS copies, NAS capacity and restore catalogue diagnostics. Beta 9 adds per-Pi SMB NAS destinations and destination-specific retention, with no silent local fallback. Beta 8 added per-Pi inclusion in Back up all. Beta 7 added Show Backup in Finder to the Beta 6 overview. Automated tests cover the Finder request and existing behaviour. The Intel installer build checks Mach-O deployment targets, bundled runtime, DMG and checksum. Actual native app behaviour on Big Sur hardware still needs to be validated. The image format and protected SD-card writer remain compatible; SSH cancellation is now responsive.

## Source, legacy version and rollback

- [Native Mac app source and build instructions](https://github.com/knobby888/PiVault/blob/mac-app-beta/MAC_APP.md)
- [Mac app development branch](https://github.com/knobby888/PiVault/tree/mac-app-beta)
- [Stable v1.2.1 release (original launcher)](https://github.com/knobby888/PiVault/releases/tag/v1.2.1)
- [Complete original launcher documentation](https://github.com/knobby888/PiVault/blob/v1.2.1/README.md)

The default branch retains the original v1.2.1 launcher source; the native beta is developed separately. To roll back, finish all jobs, turn off **Launch Pi Vault at login** and use **Stop Backup Service and Quit…** in the native app. Reopen your original v1.2.1 launcher without deleting your backups, settings or SSH keys. Disable automatic schedules before rolling back to an earlier version that understands daily schedules only. Versions before Beta 5 do not catalogue named images; use Beta 5 or newer to restore them. Do not manually rename images or sidecars.

Built for local use; Pi Vault does not send backups, settings or passwords to a cloud service. Only optional version checks contact GitHub.

### Restoring to a smaller SD card (Beta 11)

Even two cards labelled 32 GB can differ by tens or hundreds of megabytes.
Select the verified backup and destination in Restore. If the smaller card
is eligible, Pi Vault shows the exact shortfall and offers **Safely fit
compatible backup to this smaller card**. Confirm the erase phrase as usual.
Pi Vault prepares and verifies a temporary fitted copy before authorizing
any card write. Normal disk protection and post-write SHA-256 verification
remain active; the original Mac/NAS backup and its metadata are untouched.

This feature supports standard Raspberry Pi MBR FAT + ext Linux images only.
It refuses unsupported layouts and filesystem errors that cannot be safely
repaired, or a root filesystem with too much data to fit. You need sufficient
local working space for the extracted temporary filesystem and compressed
fitted copy, even with a NAS backup; a disk-full error aborts before writing.
The native build includes the necessary ext tools from pinned upstream
e2fsprogs source. See [MAC_APP.md](MAC_APP.md) for limitations.

### Optional automatic compact backups (Beta 14)

Automatic compaction is off by default, including on upgrade. Daily backups save and verify the full original disk image without the extra resize step. To opt in for all Pis, open Setup & recovery → Backup settings → Automatically compact new backups. The setting is saved locally and applies to backup jobs that start after the change. With compaction enabled, compatible backups attempt to reduce the required card capacity by about 5%, up to 1 GiB, without changing the running Pi. Pi Vault prepares a temporary copy, checks its filesystem and verifies the resulting image before saving it. When space, layout or filesystem checks prevent safe compaction, the verified full-size image is retained instead. Existing backups are never rewritten. Compaction uses additional Mac working space and time, including for NAS-only backups. Both-location mode copies the verified result to the NAS. Actual fit depends on the source layout and used space; test a spare card before relying on any live backup.

Regardless of this setting, the Restore tab still offers safe fit-to-card preparation when a selected card is smaller than the image. Equal or larger eligible cards are written directly. Previously saved full-size and compacted images are unchanged.

### LibreELEC / Kodi settings backup (Beta 17)

Use Devices → Connect LibreELEC, then Add device → LibreELEC / Kodi and
root as the SSH user. The separate restricted key streams a standard TAR
of Kodi settings, system configuration and cache. Pi Vault creates a
verified .tar.gz compatible with LibreELEC's own Restore Backup flow.
Use the normal Mac/NAS destinations, schedules and retention. No disk
image, OS, SSH keys or media outside the settings directories are copied.
Reinstall the same LibreELEC version and restore using its settings GUI
(decompress to .tar first if needed). See MAC_APP.md for details.

### Clear old menu bar warnings (Beta 16)

Click the Pi Vault menu bar icon and select **Clear warning** to acknowledge a
failed backup or restore. The acknowledgement survives Mac restarts. The
original result stays in history, new failures show a fresh warning, and
overdue backups and service problems remain visible.

### Optional Raspberry Pi power controls (Beta 15)

Use Devices → Connect a Raspberry Pi again for each registered Pi; answer yes when asked to enable power controls. Reuse its exact SSH hostname, username and port. No changes to the existing Pi Vault entry, backups or schedule are needed. Answer no to keep or restore backup-only permissions. The Pi-side setup limits its existing SSH key to exact commands; a root-owned per-user opt-in marker and exact sudoers entries enable power-status, reboot and shutdown. It does not grant unrestricted passwordless sudo.

In Overview, Reboot and Shut down require confirmation and are disabled whenever a backup, restore or other job is active. The remote helper shares the imaging lock and refuses a new image while poweroff or reboot is pending. Reboot checks the Pi's Linux boot ID for up to about three minutes and reports whether a new boot was observed. Shutdown confirms systemd accepted the request, not that power has been removed. Restart manually. A failed or interrupted command is never resent automatically. Scheduled backups remain enabled and retry when the Pi becomes available.

For older helpers or unsupported systems, power controls fail without sending a power command; normal backups retain their original protocol. Enable the controls only on Pis you administer.
