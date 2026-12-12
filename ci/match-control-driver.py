"""Select the historical BIOS navigation for the exact published control."""
from pathlib import Path
import sys

manifest = Path(sys.argv[1]).read_text(encoding='utf-8').splitlines()
rows = [line.split() for line in manifest if line.split()[:1] == ['anduinos-installer-beta']]
if rows != [['anduinos-installer-beta', '2.1.0-25+resolute']]:
    raise SystemExit(f'Unexpected upstream installer in control manifest: {rows!r}')
path = Path(sys.argv[2])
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
