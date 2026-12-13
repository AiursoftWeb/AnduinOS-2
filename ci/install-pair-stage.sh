#!/bin/bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
test "$(dpkg-query -W -f='${Version}' anduinos-installer-beta)" = 2.1.0-25+resolute
# Explicitly installed in both variants, not left as an auto-removable dep.
apt-get -y --no-install-recommends install ./anduinos-about.deb
if grep -qx replacement variant; then
    dpkg -i ./moalgebry-installer.deb
    test "$(dpkg-query -W -f='${db:Status-Abbrev}' moalgebry-installer)" = 'ii '
    # dpkg replaces the vendor package but leaves its record in config-files
    # state, and the image manifest lists every recorded package. Clear it so
    # the image carries exactly one installer.
    if dpkg-query -W anduinos-installer-beta >/dev/null 2>&1; then
        dpkg --purge anduinos-installer-beta
    fi
    ! dpkg-query -W anduinos-installer-beta >/dev/null 2>&1
else
    grep -qx control variant
fi
