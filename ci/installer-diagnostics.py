"""Print installer failure events omitted by the guest journal tail."""
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
count = 0
for path in sorted(root.rglob('atspi-events.jsonl')):
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        try:
            item = json.loads(line.strip())
        except ValueError:
            continue
        if isinstance(item, dict) and item.get('event') == 'failure':
            # JSON escaping keeps guest-provided text on the same line and
            # prevents it from becoming a GitHub log command.
            error = {key: str(item.get(key, ''))[:1800] for key in ('type', 'error')}
            print('Installer UI driver failure: ' + json.dumps(error, ensure_ascii=True))
            count += 1
if not count:
    print('Installer UI driver emitted no readable structured failure event.')

# The driver saves its actual accessibility tree before it raises the
# missing-target error. Expose only this screen (the guest has synthetic disks).
for path in sorted(root.rglob('disk-page.txt')):
    print('Installer disk screen:')
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines()[:80]:
        print('  ' + json.dumps(line[:400], ensure_ascii=True))
