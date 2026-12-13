"""Name the exact failing command of the installed About contract in CI."""
from pathlib import Path

path = Path('tests/assertions/install.py')
text = path.read_text(encoding='utf-8')
if 'about-failed:' in text:
    raise SystemExit(0)
query = "anduinos-about | grep '^ii '"
index = text.index(query)
start = text.rindex('set -euo pipefail', 0, index)
end = start + len('set -euo pipefail')
trap = (
    '\n'
    'trap \'printf "about-failed: %s\\n" "$BASH_COMMAND"\' ERR'
)
text = text[:end] + trap + text[end:]
compile(text, str(path), 'exec')
path.write_text(text, encoding='utf-8')
print('About diagnostics enabled for this disposable run.')
