"""Add screenshot hooks to the disposable replacement test checkout only."""
from pathlib import Path


def edit(filename, old, new):
    path = Path(filename)
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit(f'Screenshot insertion anchor changed in {filename}')
    text = text.replace(old, new)
    compile(text, filename, 'exec')
    path.write_text(text)


ui = 'tests/assertions/guest/ui/installer.py'
edit(ui, 'def wait_page(key:', '''def ci_capture_screen(key):
    event("ci-screen", page=key)
    # The host captures the real frame before the guest advances.
    time.sleep(2)


def wait_page(key:''')
edit(ui, '    event("page", page=key, accessible_name=name(node))', '''    event("page", page=key, accessible_name=name(node))
    ci_capture_screen(key)''')
edit(ui, '    choose_chinese()\n    click("next")', '    choose_chinese()\n    ci_capture_screen("welcome")\n    click("next")')
edit(ui, '            event("installation-complete")', '            ci_capture_screen("complete")\n            event("installation-complete")')
for page in ('edition', 'software_sources'):
    old = f'event("page", page="{page}", accessible_name=name(next_page))'
    edit(ui, old, old + f'\n        ci_capture_screen("{page}")')
protocol = 'tests/business/install/protocol.py'
edit(protocol, '    handled: set[str] = set()\n', '    handled: set[str] = set()\n    captured: set[str] = set()\n')
edit(protocol, '        for line in lines:\n', '''        for line in lines:
            match = re.search(r'\\{"event": "ci-screen", "page": "([a-z_]+)"\\}', line)
            if match:
                page = match.group(1)
                # Capture the account page before the test fills any fields.
                if page not in captured:
                    captured.add(page)
                    try:
                        vm.screenshot(f"ci-screen-{len(captured):02d}-{page}")
                    except (ProtocolError, OSError) as error:
                        print(f"Screenshot unavailable for {page}: {type(error).__name__}")
                continue
''')
phases = 'tests/business/install/phases.py'
edit(phases, '                vm.screenshot("installed-desktop")', '''                vm.screenshot("installed-desktop")
                try:
                    vm.qmp.send_key("meta_l-a")
                    time.sleep(3)
                    vm.screenshot("ci-desktop-01-application-grid")
                finally:
                    vm.qmp.send_key("esc")
                for sequence, title, command in (
                    ("02", "settings", "gnome-control-center"),
                    ("03", "system-about", "gnome-control-center system about"),
                    ("04", "installed-system-emblem-file", "xdg-open /usr/share/pixmaps/ubuntu-logo.svg"),
                ):
                    try:
                        vm.serial.run(_desktop_command(self.defaults.username, (
                            "systemd-run", "--user", "--collect", "--quiet", *command.split(),
                        )), timeout=75)
                        time.sleep(4)
                        vm.screenshot(f"ci-desktop-{sequence}-{title}")
                    except (ProtocolError, TestFailure, OSError) as error:
                        print(f"Screenshot unavailable for {title}: {type(error).__name__}")
                    finally:
                        vm.qmp.send_key("alt-f4")''')
