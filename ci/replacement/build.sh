#!/usr/bin/env bash
# 2026-12-12: moalgebry packaging of the pinned upstream installer.
set -euo pipefail
export LC_ALL=C
if [[ $# != 2 ]]; then
    echo 'Usage: build.sh PINNED-UPSTREAM.deb OUTPUT.deb' >&2
    exit 2
fi
src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
input=$(realpath "$1")
output=$(realpath -m "$2")
[[ "$input" != "$output" ]]
expected=c437a1fe11e3277722333d53929918f512e550b8a0e99d0e2073723cff289963
actual=$(sha256sum "$input")
if [[ "${actual%% *}" != "$expected" ]]; then
    echo 'Input must be the pinned AnduinOS Resolute amd64 installer .deb.' >&2
    exit 1
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
root="$work/root"
dpkg-deb --raw-extract "$input" "$root"
# Require source-to-binary parity before applying moalgebry's minimal patch.
code="$root/usr/lib/anduinos-installer-beta"
diff -qr -x create-live-shortcut "$src/upstream/src" "$code"
cp -R "$src/upstream/src/." "$code/"
patch --batch --forward --fuzz=0 -d "$code" -p1 < "$src/live-cleanup.patch"
# Keep launcher, executor/probe paths, polkit, dependencies and generated assets.
sed -i -e 's/^Package: anduinos-installer-beta$/Package: moalgebry-installer/' \
    -e 's/^Version: 2.1.0-25+resolute$/Version: 2.1.0-25+resolute.moalgebry1/' \
    -e '/^Maintainer:/c\Maintainer: Moalgebry OS maintainers' \
    -e '/^Description:/c\Description: Moalgebry installer baseline (derived from the AnduinOS installer)' \
    "$root/DEBIAN/control"
printf '%s\n' 'Provides: anduinos-installer-beta (= 2.1.0-25+resolute)' \
    'Conflicts: anduinos-installer-beta' 'Replaces: anduinos-installer-beta' >> "$root/DEBIAN/control"
mkdir -p "$root/usr/share/doc/moalgebry-installer"
install -m 0644 "$src/upstream/LICENSE" "$root/usr/share/doc/moalgebry-installer/copyright"
install -m 0644 "$src/README.md" "$root/usr/share/doc/moalgebry-installer/source.md"
# Never expose group-writable Python sources behind root helpers.
find "$code" -type f -exec chmod go-w {} +
mkdir -p "$(dirname "$output")"
dpkg-deb --root-owner-group --build "$root" "$output"
