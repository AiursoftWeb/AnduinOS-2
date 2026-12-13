"""Select the historical BIOS navigation for the exact published control."""
from pathlib import Path
import sys

variant, manifest_path, driver_path = sys.argv[1:]
versions = {'control': ('anduinos-installer-beta', '2.1.0-25+resolute'),
            'replacement': ('moalgebry-installer', '2.1.0-25+resolute.moalgebry1')}
manifest = [line.split() for line in Path(manifest_path).read_text(encoding='utf-8').splitlines() if line.strip()]
rows = [row for row in manifest if row[0] in {item[0] for item in versions.values()}]
if rows != [list(versions[variant])]:
    raise SystemExit(f'Unexpected installer in {variant} manifest: {rows!r}')
if ['anduinos-about', '2.1.0-1+resolute'] not in manifest:
    raise SystemExit('The pinned About package is missing from this ISO')
manifest_comparison = sorted(' '.join(row) for row in manifest if row not in rows)
reference = Path('test-results/control-package-versions.txt')
if variant == 'control':
    reference.write_text('\n'.join(manifest_comparison) + '\n', encoding='utf-8')
elif reference.read_text(encoding='utf-8').splitlines() != manifest_comparison:
    raise SystemExit('Control and replacement package manifests differ beyond the installer')
path = Path(driver_path)
source = path.read_text(encoding='utf-8')
changes = (
    ('    elif firmware == "bios":\n        next_page = "uefi_recommendation"\n', ''),
    ('    elif firmware == "bios":\n        wait_page("uefi_recommendation")\n        click("skip")\n', ''),
)
for original, replacement in changes:
    if source.count(original) != 1:
        raise SystemExit('Driver changed: could not apply the version-specific match')
    source = source.replace(original, replacement)
compile(source, str(path), 'exec')
path.write_text(source, encoding='utf-8')
print('Using the pre-2.1.0-38 BIOS navigation on verified installer 2.1.0-25.')

# Upstream performs an exact dpkg query and checks the original name after
# reboot. Check the selected real package name, with no weakened assertions.
assertions = Path('tests/assertions/install.py')
report = assertions.read_text(encoding='utf-8')
original = "installer_version=$(dpkg-query -W -f='${Version}' anduinos-installer-beta)"
expected = original.replace('anduinos-installer-beta', versions[variant][0])
if variant == 'replacement':
    assert report.count(original) == 1
    report = report.replace(original, expected)
    key = '    "anduinos-installer-beta",\n'
    assert report.count(key) == 1
    report = report.replace(key, key + '    "moalgebry-installer",\n')
    compile(report, str(assertions), 'exec')
    assertions.write_text(report, encoding='utf-8')
