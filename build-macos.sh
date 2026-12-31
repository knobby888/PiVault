#!/bin/bash
# Build a native, self-contained Mac application on a Mac or GitHub macOS runner.
set -euo pipefail
cd "$(dirname "$0")"
[[ "$(uname -s)" == Darwin ]] || { echo "A macOS Mac or runner is required."; exit 1; }
command -v swiftc >/dev/null || { echo "Install Xcode Command Line Tools: xcode-select --install"; exit 1; }
arch="$(uname -m)"
case "$arch" in
 arm64) triple=aarch64; digest=a18cc33862b53bd54a148c710def5375c1b47470cccedf817a19c2d211764584 ;;
 x86_64) triple=x86_64; digest=869e0b30959beccc616ce14907439f4d0b3170c5830a2362dade07f07b0ed3b8 ;;
 *) echo "Unsupported Mac architecture."; exit 1 ;;
esac
version=2.0.0-beta.17
pyver=3.12.15
date=20261021
archive="cpython-${pyver}+${date}-${triple}-apple-darwin-install_only.tar.gz"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
/usr/bin/curl --fail --location --retry 2 --proto '=https' --tlsv1.2 \
  "https://github.com/astral-sh/python-build-standalone/releases/download/$date/$archive" -o "$temp/python.tar.gz"
printf '%s  %s\n' "$digest" "$temp/python.tar.gz" | /usr/bin/shasum -a 256 -c -
# The source and checksum are pinned to the published Astral release.
mkdir -p "$temp/staging/Pi Vault.app/Contents/"{MacOS,Resources/Engine}
bundle="$temp/staging/Pi Vault.app"
resources="$bundle/Contents/Resources"
tar -xzf "$temp/python.tar.gz" -C "$resources"
py="$resources/python/bin/python3"
test -x "$py"
"$py" -I -c 'import sys; assert sys.version_info[:3] == (3, 12, 15); print(sys.version)'
for f in app.py nas_storage.py restore.py shrink.py app.js index.html styles.css pi-setup.sh libreelec-setup.sh "Connect a Raspberry Pi.command" "Connect LibreELEC.command" README.md native_backend.py native_service.py native_updates.py MAC_APP.md; do
  cp "$f" "$resources/Engine/"
done
chmod +x "$resources/Engine/"*.command "$resources/Engine/pi-setup.sh"
# Build pinned upstream ext filesystem tools from source for Big Sur; do
# not copy a Homebrew bottle targeting the runner's newer macOS release.
e2ver=1.47.3
e2archive="e2fsprogs-$e2ver.tar.xz"
e2hash=5d83a47d24f28fb4e0a6e8a145b146e6ff0de4463a16720790041f6fe750e595d749e730016bc3a9255c9ed3172b15e37f0fa8af4e8463f724f6bd221a9fa161
/usr/bin/curl --fail --location --retry 2 --proto '=https' --tlsv1.2 \
  "https://www.kernel.org/pub/linux/kernel/people/tytso/e2fsprogs/v$e2ver/$e2archive" -o "$temp/$e2archive"
"$py" -I - "$temp/$e2archive" "$e2hash" <<'E2HASH'
import hashlib, pathlib, sys
assert hashlib.blake2b(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() == sys.argv[2], "e2fsprogs source checksum mismatch"
E2HASH
tar -xf "$temp/$e2archive" -C "$temp"
mkdir "$temp/e2build"
(
  cd "$temp/e2build"
  export MACOSX_DEPLOYMENT_TARGET=11.0
  export CC=/usr/bin/clang
  export CFLAGS="-O2 -arch $arch -mmacosx-version-min=11.0"
  export LDFLAGS="-arch $arch -mmacosx-version-min=11.0"
  "$temp/e2fsprogs-$e2ver/configure" --disable-nls --disable-uuidd --disable-fsck
  make -j"$(sysctl -n hw.ncpu)"
)
mkdir -p "$resources/Engine/e2fsprogs" "$resources/ThirdPartySources"
cp "$temp/e2build/e2fsck/e2fsck" "$temp/e2build/resize/resize2fs" "$resources/Engine/e2fsprogs/"
# Distribute corresponding upstream source and licenses alongside the tools.
cp "$temp/$e2archive" "$resources/ThirdPartySources/"
cp "$temp/e2fsprogs-$e2ver/NOTICE" "$resources/ThirdPartySources/e2fsprogs-NOTICE"
for f in "$resources/Engine/e2fsprogs/"*; do
  # The tools must not depend on runner-only third party shared libraries.
  /usr/bin/otool -L "$f"
  if /usr/bin/otool -L "$f" | tail -n +2 | grep -Ev '^[[:space:]]+(/usr/lib/|/System/Library/)' ; then
    echo "Unexpected external filesystem-tool dependency"; exit 1
  fi
  /usr/bin/codesign --force --sign - "$f"
done

cp Info.plist "$bundle/Contents/Info.plist"
/usr/bin/plutil -lint "$bundle/Contents/Info.plist"
# Icon is built locally with AppKit; no online image dependency.
swiftc -target "$arch-apple-macos11.0" -framework AppKit MakeIcon.swift -o "$temp/make-icon"
"$temp/make-icon" "$temp/AppIcon.iconset"
/usr/bin/iconutil -c icns "$temp/AppIcon.iconset" -o "$resources/AppIcon.icns"
swiftc -O -target "$arch-apple-macos11.0" -framework AppKit -framework WebKit PiVaultMac.swift -o "$bundle/Contents/MacOS/PiVault"
# Build the standalone sudo askpass helper for Big Sur; it is not privileged.
swiftc -O -target "$arch-apple-macos11.0" -framework AppKit PiVaultAskPass.swift -o "$resources/Engine/PiVaultAskPass"
/usr/bin/codesign --force --sign - "$resources/Engine/PiVaultAskPass"
# A direct invocation with stdout redirected must fail without a password UI.
if "$resources/Engine/PiVaultAskPass" > "$temp/askpass-probe"; then
  echo "Askpass unexpectedly accepted a non-pipe output"; exit 1
fi
test ! -s "$temp/askpass-probe"
# Fail the build if any Mach-O binary (including Python and its libraries)
# targets a macOS release later than Big Sur. Also check the correct architecture.
"$py" -I - "$bundle" "$arch" <<'PYCOMPAT'
import pathlib, plistlib, re, subprocess, sys
bundle, arch = pathlib.Path(sys.argv[1]), sys.argv[2]
target = (11, 0, 0)
with (bundle / "Contents/Info.plist").open("rb") as f:
    assert plistlib.load(f)["LSMinimumSystemVersion"] == "11.0"
mach_magic = {bytes.fromhex(m) for m in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe",
    "bebafeca", "cafebabf", "bfbafeca")}
checked = 0
for p in bundle.rglob("*"):
    if not p.is_file() or p.is_symlink():
        continue
    with p.open("rb") as f:
        if f.read(4) not in mach_magic:
            continue
    info = subprocess.check_output(["/usr/bin/otool", "-arch", arch, "-l", str(p)], text=True)
    versions = re.findall(r"cmd LC_BUILD_VERSION\s+cmdsize \d+\s+platform \S+\s+minos ([\d.]+)", info)
    versions += re.findall(r"cmd LC_VERSION_MIN_MACOSX\s+cmdsize \d+\s+version ([\d.]+)", info)
    if not versions:
        raise SystemExit(f"No macOS deployment target found: {p}")
    for v in versions:
        parts = tuple(map(int, v.split(".")))
        parts += (0,) * (3 - len(parts))
        if parts > target:
            raise SystemExit(f"Incompatible minimum macOS {v}: {p}")
    checked += 1
assert checked >= 2, "Expected native app and embedded Python Mach-O binaries"
print(f"Verified {checked} Mach-O binaries target macOS 11.0 or earlier ({arch}).")
PYCOMPAT
# Test the exact bundled runtime before sealing it.
PIVAULT_E2FS_TOOLS="$resources/Engine/e2fsprogs" \
PIVAULT_MKE2FS="$temp/e2build/misc/mke2fs" \
PIVAULT_DEBUGFS="$temp/e2build/debugfs/debugfs" \
PYTHONDONTWRITEBYTECODE=1 "$py" -m unittest -v test_app test_restore test_native test_updates test_nas test_shrink
"$py" -I -m compileall -q "$resources/python/lib/python3.12"
# Ad-hoc signing is free: it is NOT Developer ID or notarization.
while IFS= read -r -d '' f; do
  if /usr/bin/file -b "$f" | grep -q 'Mach-O'; then
    /usr/bin/codesign --force --sign - "$f"
  fi
done < <(find "$resources/python" -type f -print0)
/usr/bin/codesign --force --sign - "$bundle"
/usr/bin/codesign --verify --strict "$bundle"
"$bundle/Contents/MacOS/PiVault" --self-test
ln -s /Applications "$temp/staging/Applications"
mkdir -p dist
out="$PWD/dist/PiVault-${version}-${arch}.dmg"
if [[ -e "$out" ]]; then echo "Remove or move existing $out first."; exit 1; fi
# The hosted macOS runner occasionally reports a transient "Resource busy".
# Retry packaging only; the signed bundle and all tests have already passed.
for attempt in 1 2 3; do
  if /usr/bin/hdiutil create -volname "Pi Vault 2.0 Beta" -srcfolder "$temp/staging" -format UDZO "$out"; then
    break
  fi
  rm -f "$out"
  if [[ "$attempt" == 3 ]]; then exit 1; fi
  sleep 10
done
/usr/bin/hdiutil verify "$out"
(cd dist; /usr/bin/shasum -a 256 "$(basename "$out")" > "$(basename "$out").sha256")
echo "Built: $out"
