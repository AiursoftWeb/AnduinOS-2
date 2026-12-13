"""Dump the guest storage state when the installer UI driver fails.

Two of three runs stopped on the installer's disk page with "Storage devices
could not be loaded: [Errno 1] Operation not permitted". Record what the same
session sees, including the installer's own probe with a traceback, so the next
occurrence is diagnosable instead of guesswork. Disposable run only.
"""
from pathlib import Path

PROBE = '''

def _ci_disk_probe() -> None:
    """Print what this session can see about storage after a driver failure."""
    import subprocess

    program = (
        "import traceback\\n"
        "from installer_core.storage_inventory import probe_storage_inventory\\n"
        "try:\\n"
        "    inventory = probe_storage_inventory()\\n"
        "    print('inventory-ok', len(getattr(inventory, 'disks', ())))\\n"
        "except BaseException:\\n"
        "    traceback.print_exc()\\n"
    )
    Path('/tmp/ci-disk-probe.py').write_text(program, encoding='utf-8')
    commands = [
        ['id'],
        ['lsblk', '--json', '--bytes', '--paths', '--tree', '--output',
         'PATH,SIZE,TYPE,FSTYPE,MOUNTPOINTS'],
        ['bash', '-c', 'ls -l /dev/sd* /dev/vd* 2>&1 | head -20'],
        ['bash', '-c',
         'command -v lsblk parted pkexec; '
         'ls -ld /usr/libexec/anduinos-installer-beta 2>&1'],
        ['bash', '-c',
         "journalctl -b --no-pager -n 400 | "
         "grep -iE 'installer|seccomp|apparmor|denied|polkit|udisks|parted' | tail -40"],
        ['bash', '-c',
         'PYTHONPATH=/usr/lib/anduinos-installer-beta '
         'python3 /tmp/ci-disk-probe.py 2>&1 | tail -40'],
    ]
    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=90)
            print('ci-disk-probe:', ' '.join(command)[:90], 'rc', result.returncode)
            print((result.stdout or '').strip()[-2000:])
            if result.stderr:
                print('stderr:', (result.stderr or '').strip()[-1500:])
        except BaseException as error:  # diagnostics only
            print('ci-disk-probe failed:', type(error).__name__, error)
'''

path = Path('tests/assertions/guest/ui/main.py')
text = path.read_text(encoding='utf-8')
if '_ci_disk_probe' in text:
    raise SystemExit(0)
anchor = 'def main() -> int:'
if text.count(anchor) != 1:
    raise SystemExit('Driver entry point changed')
text = text.replace(anchor, PROBE.strip() + '\n\n\n' + anchor)
call = 'install(json.loads(args.config.read_text(encoding="utf-8")), args.evidence)'
if text.count(call) != 1:
    raise SystemExit('Driver install dispatch changed')
text = text.replace(
    call,
    'try:\n                ' + call + '\n'
    '            except BaseException:\n'
    '                _ci_disk_probe()\n'
    '                raise',
)
compile(text, str(path), 'exec')
path.write_text(text, encoding='utf-8')
print('Installer disk diagnostics enabled for this disposable run.')
