"""Capture the installed desktop for the review, in the disposable checkout.

The harness stops before its graphical exercises when an installed-system
contract fails, so the desktop, application grid, Settings and About pages are
never reached even though the install and the boot from the installed disk did
pass. When CI_DESKTOP_CAPTURE=1, log in once right after that boot, record the
frames the review asked for, and end the session again so the later checks see
the same greeter state. Capture failures are printed and never change an
acceptance result.
"""
from pathlib import Path

path = Path('tests/business/install/phases.py')
text = path.read_text(encoding='utf-8')
if 'ci-desktop-01-desktop' in text:
    raise SystemExit(0)

anchor = '''        if scenario.boot_entry_loss:
            with self._check(scenario, "boot.uefi-entry-loss-recovery"):'''

block = '''        if os.environ.get("CI_DESKTOP_CAPTURE") == "1":
            # Review captures only; every acceptance result stays untouched.
            try:
                self.status(scenario.id, "Capturing the installed desktop for review")
                time.sleep(5)
                vm.screenshot("ci-desktop-00-greeter")
                _login_gdm(
                    vm,
                    self.defaults.username,
                    self.defaults.password,
                    timeout=180,
                )
                # The greeter can keep the foreground VT after the user session
                # starts, which would photograph the login screen. Switch to the
                # session's own VT before capturing.
                switch = vm.serial.run(
                    "set -eu; user=" + self.defaults.username + "; "
                    'sid=$(loginctl list-sessions --no-legend | awk -v u="$user" '
                    "'$3==u {print $1; exit}'); "
                    'test -n "$sid"; '
                    'vt=$(loginctl show-session "$sid" -p VTNr --value); '
                    'test -n "$vt"; chvt "$vt"; '
                    'echo "session=$sid vt=$vt active="$(loginctl show-session '
                    '"$sid" -p Active --value)',
                    timeout=60,
                    check=False,
                )
                print("desktop-vt:", switch.stdout.strip()[-400:])
                time.sleep(8)
                vm.screenshot("ci-desktop-01-desktop")
                vm.qmp.send_key("meta_l-a")
                time.sleep(4)
                vm.screenshot("ci-desktop-02-app-grid")
                vm.qmp.send_key("esc")
                for sequence, title, command in (
                    ("03", "settings", ("gnome-control-center",)),
                    ("04", "system-about", ("gnome-control-center", "system", "about")),
                    ("05", "emblem-file", ("xdg-open", "/usr/share/pixmaps/ubuntu-logo.svg")),
                ):
                    try:
                        vm.serial.run(
                            _desktop_command(
                                self.defaults.username,
                                ("systemd-run", "--user", "--collect", "--quiet", *command),
                            ),
                            timeout=120,
                        )
                        time.sleep(6)
                        vm.screenshot(f"ci-desktop-{sequence}-{title}")
                    except (ProtocolError, TestFailure, OSError) as error:
                        print(f"Capture unavailable for {title}: {type(error).__name__}")
                    finally:
                        vm.qmp.send_key("alt-f4")
                        time.sleep(2)
                probe = vm.serial.run(
                    "set -eu; "
                    "dpkg-divert --list /usr/share/pixmaps/ubuntu-logo.svg || true; "
                    "readlink -f /usr/share/pixmaps/ubuntu-logo.svg; "
                    "echo '--- references to the emblem asset:'; "
                    "grep -rl --include='*.desktop' --include='*.css' --include='*.xml' "
                    "--include='*.svg' --include='*.conf' 'ubuntu-logo' /usr/share /etc "
                    "2>/dev/null | head -20; "
                    "echo '--- moalgebry icon references:'; "
                    "grep -rl 'moalgebry' /usr/share/applications /usr/share/gnome-shell "
                    "/usr/share/pixmaps /etc 2>/dev/null | head -10",
                    timeout=120,
                    check=False,
                )
                print("emblem-probe:", probe.stdout[-4000:])
                vm.serial.run(
                    f"loginctl terminate-user {self.defaults.username}",
                    timeout=60,
                    check=False,
                )
                time.sleep(5)
            except (ProtocolError, TestFailure, OSError) as error:
                print(f"Desktop capture stopped: {type(error).__name__}: {error}")
''' + anchor

if text.count(anchor) != 1:
    raise SystemExit('Installed-boot anchor changed in phases.py')
text = text.replace(anchor, block)
compile(text, str(path), 'exec')
path.write_text(text, encoding='utf-8')
print('Desktop capture enabled for this disposable run.')
