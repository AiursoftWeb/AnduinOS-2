#!/bin/bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
test "$(dpkg-query -W -f='${Version}' anduinos-installer-beta)" = 2.1.0-25+resolute
# Explicitly installed in both variants, not left as an auto-removable dep.
apt-get -y --no-install-recommends install ./anduinos-about.deb
# The status database, not dpkg-query: our package Provides the vendor name,
# so a name query would resolve the virtual package and never be absent.
vendor_record() { grep -qx 'Package: anduinos-installer-beta' /var/lib/dpkg/status; }
if grep -qx replacement variant; then
    dpkg -i ./moalgebry-installer.deb
    test "$(dpkg-query -W -f='${db:Status-Abbrev}' moalgebry-installer)" = 'ii '
    # dpkg replaces the vendor package but leaves its record in config-files
    # state, and the image manifest lists every recorded package. Clear it so
    # the image carries exactly one installer.
    if vendor_record; then
        dpkg --purge anduinos-installer-beta
    fi
    if vendor_record; then
        echo 'The vendor installer record survived purge' >&2
        exit 1
    fi
    dpkg-query -W -f='${Package} ${Version}\n' moalgebry-installer
else
    grep -qx control variant
fi
