# Pi Vault 2.0 beta 17 — macOS application

**Keep v1.2.1 as your tested recovery option.** The image format and raw-card writer are unchanged; SSH cancellation is improved. The native interface and bundled Python require real Mac
testing, especially SD-card permissions. Do not erase an original Pi card.

## Install
1. Finish all backups and restores in the old Pi Vault.
2. For a previous native beta, select **Pi Vault → Stop Backup Service and Quit…**. Keep your start-at-login preference. For the older launcher, use **Remove Background Service.command** or Control-C in its Terminal after jobs finish.
3. Download the Intel (x86_64) DMG inside the ZIP from the GitHub Actions build. The current build targets Intel Macs running macOS 11 (Big Sur) or newer.
   In Apple menu → About This Mac, check Processor or Chip.
4. Open the DMG and drag **Pi Vault** to Applications. Eject the DMG.
5. Open Pi Vault from Applications. This beta is ad-hoc signed, not notarized.
   If blocked, verify the ZIP/DMG source and checksum, then use macOS's
   System Preferences → Security & Privacy → General → Open Anyway approval if offered. Do not turn off Gatekeeper.
6. Your existing device list, SSH keys and backups remain in their existing default
   locations. If you previously selected a non-default backup location using
   environment variables, use the old app for now; the beta defaults to ~/PiBackups.

## Usage
- There is no separate Python installation and no browser required.
- Use the **Devices → Connect a Raspberry Pi…** menu for the original setup script.
- Backup history and Restore show the captured Pi name, date, filename, compressed size,
  original disk size and creation verification. Filter by Pi and explicitly select an image.
- New filenames contain a safe Pi name, UTC timestamp and unique suffix. Old image files
  and metadata are not renamed or rewritten. Versions before Beta 5 cannot catalogue named filenames.
- The configured retention count is unchanged. The oldest verified images are deleted
  only after a new verified backup succeeds. The Cancel button requests a safe stop during connection, imaging or verification and shows Cancelling until cleanup completes; it is disabled during final image commit. Failed or cancelled jobs discard their
  partials; on service start, abandoned recognised partials are cleaned up and logged.
  Unverified final images without metadata are left untouched and cannot be restored.
- Restore works as before: select image/card, enter the exact erase phrase, approve
  the Pi Vault password window (or select Terminal compatibility fallback), and wait for verification.
- Close the main window to keep the macOS menu bar monitor running. **Quit Pi Vault**
  exits the monitor but leaves the backup service active.
- **Launch Pi Vault at login** is an optional menu toggle, off by default. When enabled,
  the service and menu bar monitor run at login; existing enabled preferences are retained.
- **Stop Backup Service and Quit…** gracefully refuses to stop while a job is active.
- Each Pi can use a daily, weekly or monthly schedule at your Mac's local time.
  Monthly days 29–31 use the last day in shorter months. Missed runs catch up once
  instead of replaying every missed day. Failed scheduled jobs retry every 15 minutes;
  only verified completion satisfies the run. Cancelling skips the due occurrence.
- **Check for Updates…** checks completed successful builds for a newer version for
  this Mac's architecture and offers the exact download link. Automatic checks run
  once per day while the monitor is open and can be disabled from the app or menu bar.
  Only public GitHub metadata is queried; no credentials or backup data are transmitted.
  GitHub artifact downloads require sign-in. The unsigned beta is not silently installed:
  verify the DMG, finish jobs, stop the service, then replace the application.
- If the previous version is still running at the same install path, the native app asks it
  to stop through its authenticated local shutdown API. It never interrupts jobs or
  force-kills a different installation.

## Roll back
Finish active jobs, turn off **Launch Pi Vault at login**, then use **Stop Backup
Service and Quit…**. Disable automatic schedules before reopening an older app that supports only daily schedules. No backup data migration is required, but versions before Beta 5 cannot catalogue the new named images. Use Beta 5 or newer for those images.
Do not remove your backups, SSH keys or application support folder.

## Build from source on a Mac
Install Apple's free Xcode Command Line Tools if needed (`xcode-select --install`).
From this source folder, run `bash build-macos.sh`. This downloads a checksum-pinned
CPython 3.12.15 runtime from Astral's Python Build Standalone release 20261021,
compiles the native window and icon, runs all tests, ad-hoc signs the bundle, and
creates a DMG and SHA-256 checksum in dist/. No paid Apple account is required.
Use a Mac with the architecture you wish to build. The app targets macOS 11 or later. The current CI builds only Intel; the source retains support for an Apple Silicon build when needed.

## Scope
Live backup images are not atomic filesystem snapshots. A checksum verifies the
transfer, not that active application data is consistent. Always test a spare
card and keep application-aware backups. The beta's native launch and real Mac
permissions must be validated on Mac hardware before treating it as stable.

In Beta 8, use **Edit → Include in Back up all** to skip selected Pis in a group backup. Existing and new devices default to included. Manual and scheduled backups remain independent.

In Beta 7, **Show Backup in Finder** on each Overview tile highlights the latest verified image. If no verified image exists, the button is disabled. The user-level macOS service reveals only registered, catalogue-verified files, never caller-supplied paths.

## NAS backup destinations (Beta 9)

Select Mac storage or a mounted SMB share per Pi in Edit. Use Finder to connect and save the NAS password in Keychain. Pi Vault refuses to write when the configured share is unavailable, retains the existing backup catalogue, and retries scheduled backups when the share returns. See README for setup and limitations.

## Beta 10

- Edit a Pi to choose Mac, NAS, or Mac + NAS. Dual mode saves and verifies locally first, then queues a verified NAS copy with retries and independent retention.
- Restore lists all accessible verified images for registered devices, with Mac/NAS filters and unavailable location diagnostics.
- The overview displays total, used and free space per registered NAS share.
- **Start minimised at login** controls whether the login-launched dashboard is hidden; manual launches behave normally.
- Pending local copies can exceed retention until replication succeeds. Test a NAS restore on a spare SD card.

## Beta 11 — restore to a slightly smaller card

Select a verified backup and scan for SD cards. If the card is smaller, the
Restore page shows the exact byte shortfall. Enable **Safely fit compatible
backup to this smaller card**, enter the usual erase phrase and start the
restore. Pi Vault verifies the original gzip image, prepares a temporary copy
on your Mac, checks its ext filesystem, shrinks it if needed and checks it
again. Only then is administrator approval requested to write.
The usual removable-disk checks, full write and SHA-256 read-back verification
still apply. The verified original backup is never changed.

Supported: standard Raspberry Pi two-primary-partition MBR images (FAT boot,
ext Linux root, 512-byte logical sectors). GPT, encrypted, additional
partitions, malformed images, unsupported ext features and filesystems that
cannot fit are refused before any destination write. Live disk backups may
require offline filesystem repairs; if automatic safe checking cannot repair
an image, this operation stops without erasing the card. Local temporary
space is required (in the user state directory; up to the raw image plus the
fitted compressed image), even when the backup lives on a NAS. Normal
same-size and larger-card restores are unchanged. Test booting the restored
card before relying on it.

The Mac build compiles e2fsprogs 1.47.3 from a pinned, checked upstream source
archive for macOS 11.0, includes the source/license, and runs an offline ext4
file-preservation test. No Homebrew installation is required in the completed
Mac build. The login menu is now **Launch Pi Vault at login**; existing
settings and scheduling behaviour are unchanged.

## Beta 12 — compact backups and native approval

New compatible images automatically attempt safe offline compaction by up to 1 GiB (about 5% for smaller images). The original verified full image is retained if preparation or derivative verification fails. No existing images, Pi settings or retention preferences are changed. Mac working space is required even with a NAS destination. The Restore layout also wraps the fit-to-card label correctly.

Beta 12 introduced a native AppleScript administrator dialog. Big Sur can deny its raw disk access even after approval; Beta 13 replaces that route.

## Beta 13 — Big Sur password approval compatibility

The Pi Vault password window is a separate, short-lived AppKit sudo askpass helper. Both modes launch the same Terminal-based writer. The password goes directly from the secure field to sudo through its own pipe; the dashboard never receives it and it is not saved. Terminal is requested to open hidden/in the background, but macOS and Terminal preferences may still make its window visible. Keep that session running until completion. If the graphical mode fails, select Terminal (compatibility fallback) and retry after the job stops. No system privacy or sudo configuration is changed. The new GUI approval requires a physical Mac test.

## Beta 14 — faster daily backups

Automatic compaction is now optional and defaults to off, including on upgrade. The global toggle is in Setup & recovery → Backup settings. It is saved locally and applies to newly started backup jobs. With it off, backups are still compressed and SHA-256 verified; only the additional offline resize is skipped. Existing full and compact images, NAS replication, retention and scheduled backups are unchanged. Restore can still prepare a fitted copy when the destination card is smaller. The proven Beta 13 graphical approval and Terminal fallback are unchanged.

## Beta 15 — optional per-Pi reboot and shutdown

Run Devices → Connect a Raspberry Pi again and opt in to power controls on each Pi. No new Pi Vault entries are needed. Overview offers confirmed Reboot and Shut down buttons, blocked during any active job. Reboot verifies a changed boot ID; shutdown reports acceptance and requires a manual restart. No arbitrary remote commands or unrestricted sudo were added. Existing schedules, restore approval and optional compaction are unchanged.


## Beta 16 — clear old menu bar warnings

Click the Pi Vault menu bar icon and choose **Clear warning** to acknowledge
the displayed failed backup or restore. The normal idle icon returns unless
there is an overdue backup or an available update. Acknowledgment survives
restarts. The original failure and backup history are unchanged, and any new
failure raises a fresh warning. Active jobs, overdue backups and service
unavailability cannot be dismissed this way. No Raspberry Pi setup changes
are required for this update.


## Beta 17 — LibreELEC settings backups (no Jarvis integration)

Enable SSH in LibreELEC settings → Services. In the Mac app choose
**Devices → Connect LibreELEC…** and enter its address and SSH port. Use the
existing root SSH credentials and verify the host fingerprint. The installer
writes a backup-only forced-command key and Python helper under /storage.
Normal SSH access and the read-only system partitions remain unchanged.
Add a device with type LibreELEC / Kodi, user root, then Test connection.

The helper creates a standard GNU tar containing /storage/.kodi,
/storage/.config and /storage/.cache. Pi Vault compresses the stream on the
Mac and verifies both SHA-256 and archive structure before listing it.
Archive creation is unattended and uses the same format as LibreELEC's
native backup; it does not operate Kodi's interactive backup dialog.
Addon package and temporary directories, Pi Vault helper, mounted folders,
SSH keys and local media outside those settings directories are excluded.
Private configuration may contain passwords or VPN keys: protect backups
and NAS access. No packages, reboot, stop-Kodi or disk imaging required.
Live backups are not atomic; pause Kodi playback and downloads for the
best consistency.

For recovery, install the same LibreELEC version, copy the verified .tar.gz
from Backup history or Show Backup in Finder, then use LibreELEC settings →
System → Restore Backup. If the file picker only allows .tar, decompress
a copy using gzip -d first (leave the TAR intact). Reconnect Pi Vault after
restoring so the helper and key are present. Test on a spare installation.
Before rolling back to Beta 16, disable the LibreELEC entry’s schedule (or remove that entry without deleting its files).
There is no automatic remotely triggered restore. LibreELEC archives are
never offered in the SD-card writer. Existing Raspberry Pi entries and
schedules stay unchanged.
