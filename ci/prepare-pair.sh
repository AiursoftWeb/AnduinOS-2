#!/usr/bin/env bash
# Recreate the shared test inputs from immutable upstream inputs.
set -euo pipefail
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
about_ref=4f7d92610a28cb55c8c908252f8abc5a673eed98
installer_ref=595f996ac3ab687a7524fd8fac05a6e3c53b5571
repo=https://github.com/AiursoftWeb/AnduinOS-Packages.git
git init -q "$work/source"
for ref in "$about_ref" "$installer_ref"; do
    git -C "$work/source" fetch -q --depth=1 "$repo" "$ref"
    test "$(git -C "$work/source" rev-parse FETCH_HEAD)" = "$ref"
done
mkdir "$work/about" "$work/installer"
git -C "$work/source" archive "$about_ref" LICENSE anduinos-about | tar -xC "$work/about"
git -C "$work/source" archive "$installer_ref" LICENSE anduinos-installer-beta | tar -xC "$work/installer"
bash "$work/about/anduinos-about/compile-locales.sh"
mod=mods/79-ci-installer-pair
mkdir "$mod"
python3 ci/build-about.py "$work/about/anduinos-about" "$work/about/LICENSE" "$PWD/$mod/anduinos-about.deb"
mkdir "$work/installer-build"
cp ci/replacement/* "$work/installer-build/"
ln -s "$work/installer/anduinos-installer-beta" "$work/installer-build/upstream"
cp "$work/installer/LICENSE" "$work/installer/anduinos-installer-beta/LICENSE"
url=https://packages.anduinos.com/artifacts/anduinos/pool/resolute-addon/main/a/anduinos-installer-beta/anduinos-installer-beta_2.1.0-25+resolute_amd64.deb
curl -fLsS --retry 2 --max-time 60 "$url" -o "$mod/upstream.deb"
bash "$work/installer-build/build.sh" "$mod/upstream.deb" "$mod/moalgebry-installer.deb"
cp ci/install-pair-stage.sh "$mod/install.sh"
echo control > "$mod/variant"
