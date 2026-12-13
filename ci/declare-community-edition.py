"""Declare the edition this image really is: community.

The case matrix omits `pro_entitlement`, and the harness default is True, so
the About contract expects a Pro build with /etc/anduinos/pro-edition. An
image assembled from public inputs is the community edition: no published
package ships that marker and the build has no Pro switch. Declare community
so the contract runs its community branch, which is strictly asserted, rather
than inventing a Pro marker in the image.
"""
import json
from pathlib import Path

path = Path('tests/cases/install.json')
data = json.loads(path.read_text(encoding='utf-8'))
changed = 0
for case in data['cases']:
    if case['id'] == 'bios-offline-btrfs':
        if case.get('pro_entitlement') is not False:
            case['pro_entitlement'] = False
            changed += 1
if changed == 0 and not any(
    case['id'] == 'bios-offline-btrfs' for case in data['cases']
):
    raise SystemExit('bios-offline-btrfs case is missing')
if changed > 1:
    raise SystemExit('bios-offline-btrfs case declared twice')
path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
print('Declared the community edition for the disposable run.')
