#!/bin/bash
set -euo pipefail

src="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/package"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT

print_ok "Building the moalgebry-branding package..."
dpkg-deb --root-owner-group --build "$src" "$tmp/moalgebry-branding.deb"
print_ok "Installing the moalgebry-branding package..."
dpkg -i "$tmp/moalgebry-branding.deb"
