# Pi Vault 2.0 beta 3 — macOS application

**Keep v1.2.1 as your tested recovery option.** The backup engine and raw-card
writer are unchanged. The native interface and bundled Python require real Mac
testing, especially SD-card permissions. Do not erase an original Pi card.

## Install
1. Finish all backups and restores in the old Pi Vault.
2. If the old background service is installed, double-click its **Remove Background Service.command**.
   Otherwise press Control-C in the old dashboard Terminal to stop it.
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
- Restore works as before: select image/card, enter the exact erase phrase, approve
  your Mac password in the automatically opened Terminal window, and wait for verification.
- **Quit Pi Vault** closes the native window; the background backup service remains active.
- **Start backups at login** is an optional menu toggle, off by default.
- **Stop Backup Service and Quit…** gracefully refuses to stop while a job is active.
- **Check for Updates…** opens the GitHub Actions installer build page. No automatic update,
  network request, or code installation occurs in the background.

## Roll back
Finish active jobs, turn off **Start backups at login**, then use **Stop Backup
Service and Quit…**. Reopen your original v1.2.1 app. No migration is required.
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
