"""Installed voice integration: real package UI, Shell shortcut and native daemon."""

from .core import *  # noqa: F403
from .core import _request_secret_delivery
from .shell_common import _desktop_frames
from gi.repository import GLib

BUS = 'com.anduinos.VoiceTyping'
OBJECT = '/com/anduinos/VoiceTyping'
DASH_TO_PANEL_SCHEMA = 'org.gnome.shell.extensions.dash-to-panel'
DASH_TO_PANEL_SCHEMA_DIR = (
    '/usr/share/gnome-shell/extensions/dash-to-panel@jderose9.github.com/schemas'
)
DASH_TO_PANEL_KEYS = (
    'intellihide',
    'intellihide-hide-from-windows',
    'panel-position',
    'panel-positions',
    'dot-position',
)
BENCHMARK_DIR = Path('/usr/share/anduinos-whisper-framework/benchmark')
REPEAT_TARGET_TITLE = 'AnduinOS Voice Dictation Target'

_GTK_TARGET_SCRIPT = """
import json, os, pathlib, sys
os.environ.setdefault("GDK_DEBUG", "no-portals")
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

state_path = pathlib.Path(sys.argv[1])
title = sys.argv[2]

class TargetApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.anduinos.AcceptanceVoiceTarget")

    def do_activate(self):
        win = Gtk.ApplicationWindow(application=self, title=title)
        win.set_default_size(520, 220)
        view = Gtk.TextView()
        view.set_hexpand(True)
        view.set_vexpand(True)
        buf = view.get_buffer()
        win.set_child(view)

        def dump(*_args):
            start, end = buf.get_bounds()
            payload = {
                "ready": True,
                "active": bool(win.is_active()),
                "focused": bool(view.has_focus()),
                "text": buf.get_text(start, end, False),
            }
            tmp = state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(state_path)
            return GLib.SOURCE_CONTINUE

        buf.connect("changed", dump)
        win.connect("notify::is-active", dump)
        view.connect("notify::has-focus", dump)
        GLib.timeout_add(50, dump)
        win.present()
        view.grab_focus()
        dump()

raise SystemExit(TargetApp().run([]))
"""


def _words(value: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", value.casefold())


def _expected_repeat_sample() -> tuple[Path, str, list[str]]:
    manifest_path = BENCHMARK_DIR / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    samples = manifest.get('samples') if isinstance(manifest, dict) else None
    entry = next(
        (
            item
            for item in (samples or ())
            if isinstance(item, dict) and item.get('file') == 'en-short.wav'
        ),
        None,
    )
    if entry is None:
        raise UiFailure(f'Missing en-short.wav entry in {manifest_path}')
    wav = BENCHMARK_DIR / str(entry['file'])
    expected_text = str(entry.get('text', '')).strip()
    expected_words = _words(expected_text)
    if not wav.is_file() or len(expected_words) < 5:
        raise UiFailure(f'Invalid en-short benchmark sample: {wav} ({expected_text!r})')
    return wav, expected_text, expected_words


def _dash_to_panel_settings():
    source = Gio.SettingsSchemaSource.new_from_directory(
        DASH_TO_PANEL_SCHEMA_DIR,
        Gio.SettingsSchemaSource.get_default(),
        False,
    )
    schema = source.lookup(DASH_TO_PANEL_SCHEMA, False)
    if schema is None:
        raise UiFailure(f'Dash to Panel schema {DASH_TO_PANEL_SCHEMA!r} is not installed')
    return Gio.Settings.new_full(schema, None, None)


def _snapshot_dash_to_panel(dtp) -> dict[str, object]:
    return {key: dtp.get_user_value(key) for key in DASH_TO_PANEL_KEYS}


def _serialized_user_values(values: dict[str, object]) -> dict[str, str | None]:
    return {
        key: value.print_(True) if value is not None else None
        for key, value in values.items()
    }


def _configure_top_autohide_panel(dtp, bus) -> list[str]:
    monitors = {'0', '1', '2'}
    primary = dtp.get_string('primary-monitor').strip()
    if primary:
        monitors.add(primary)
    for key in (
        'panel-positions',
        'panel-element-positions',
        'panel-sizes',
        'panel-anchors',
    ):
        try:
            parsed = json.loads(dtp.get_string(key))
        except ValueError:
            continue
        if isinstance(parsed, dict):
            monitors.update(str(item) for item in parsed if str(item).strip())
    try:
        display_state = bus.call_sync(
            'org.gnome.Mutter.DisplayConfig',
            '/org/gnome/Mutter/DisplayConfig',
            'org.gnome.Mutter.DisplayConfig',
            'GetCurrentState',
            None,
            None,
            Gio.DBusCallFlags.NO_AUTO_START,
            5000,
            None,
        ).unpack()
        for idx, logical in enumerate(display_state[2]):
            monitors.add(str(idx))
            for connector, vendor, _product, serial in logical[5]:
                if connector:
                    monitors.add(str(connector))
                if vendor and serial:
                    monitors.add(f'{vendor}-{serial}')
    except GLib.Error:
        pass
    ordered = sorted(monitors)
    dtp.set_string('panel-position', 'TOP')
    dtp.set_string('dot-position', 'TOP')
    dtp.set_string(
        'panel-positions',
        json.dumps({monitor: 'TOP' for monitor in ordered}),
    )
    dtp.set_boolean('intellihide-hide-from-windows', False)
    dtp.set_boolean('intellihide', True)
    Gio.Settings.sync()
    return ordered


def _restore_dash_to_panel(dtp, saved: dict[str, object]) -> None:
    for key, value in saved.items():
        if value is not None:
            dtp.set_value(key, value)
        else:
            dtp.reset(key)
    Gio.Settings.sync()
    expected = _serialized_user_values(saved)
    observed = _serialized_user_values(_snapshot_dash_to_panel(dtp))
    if observed != expected:
        raise UiFailure(
            f'Dash to Panel settings did not restore cleanly: {observed!r} != {expected!r}'
        )


def _read_target_state(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _has_top_shell_panel() -> bool:
    for actor in visible_application_nodes('gnome-shell'):
        try:
            ext = actor.get_extents(Atspi.CoordType.SCREEN)
        except Exception:
            continue
        if ext.x == 0 and ext.y == 0 and ext.width >= 320 and 24 <= ext.height <= 96:
            return True
    return False


def _inspect_top_autohide_overlay() -> dict[str, object] | None:
    lang_buttons = [
        item
        for item in visible_application_nodes('gnome-shell')
        if role(item) == 'button' and name(item).endswith(' \u25be')
    ]
    for button in lang_buttons:
        try:
            bar = button.get_parent()
            voice_root = bar.get_parent() if bar is not None else None
            ui_group = voice_root.get_parent() if voice_root is not None else None
        except Exception:
            continue
        if ui_group is None:
            continue
        siblings = list(children(ui_group))
        voice_indices = [
            idx
            for idx, sibling in enumerate(siblings)
            if showing(sibling)
            and any(
                role(desc) == 'button' and name(desc).endswith(' \u25be')
                for desc in walk(sibling, maximum=40)
                if showing(desc)
            )
        ]
        if len(voice_indices) != 1:
            continue
        voice_index = voice_indices[0]
        try:
            ext = siblings[voice_index].get_extents(Atspi.CoordType.SCREEN)
        except Exception:
            continue
        overlay_bounds = [ext.x, ext.y, ext.width, ext.height]
        if overlay_bounds[2] < 200 or overlay_bounds[3] < 32:
            continue
        top_panels = []
        for idx, sibling in enumerate(siblings):
            if idx == voice_index or not showing(sibling):
                continue
            try:
                p_ext = sibling.get_extents(Atspi.CoordType.SCREEN)
            except Exception:
                continue
            p_bounds = [p_ext.x, p_ext.y, p_ext.width, p_ext.height]
            if (
                p_bounds[0] <= overlay_bounds[0]
                and p_bounds[1] == 0
                and p_bounds[0] + p_bounds[2] >= overlay_bounds[0] + overlay_bounds[2]
                and 24 <= p_bounds[3] <= 96
            ):
                top_panels.append((idx, p_bounds))
        return {
            'overlay_bounds': overlay_bounds,
            'voice_ui_index': voice_index,
            'top_panel_indices': [idx for idx, _ in top_panels],
            'top_panel_bounds': [bounds for _, bounds in top_panels],
            'max_panel_bottom': max((b[1] + b[3] for _, b in top_panels), default=0),
        }
    return None


def voice_diagnostics(evidence: Path, phase: str) -> None:
    shell = Gio.Settings.new('org.gnome.shell')
    data = {key: shell.get_value(key).unpack() for key in
            ('enabled-extensions', 'disabled-extensions', 'disable-user-extensions')}
    data['extension_info'] = subprocess.run(
        ['gnome-extensions', 'info', 'voice-typing@anduinos.com'],
        capture_output=True, text=True).stdout
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    for label, destination, path, interface in (
        ('overlay', 'org.gnome.Shell', OBJECT + '/UI', BUS + '.UI'),
        ('daemon', BUS, OBJECT, BUS),
    ):
        try:
            data[label] = bus.call_sync(destination, path, interface, 'GetState',
                None, None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None).unpack()
        except GLib.Error as error:
            data[label] = str(error)
    data['shortcut'] = Gio.Settings.new('com.anduinos.voice-typing').get_strv('toggle-shortcut')
    (evidence / f'{phase}-diagnostics.json').write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def exercise_voice_install(evidence: Path) -> None:
    installed = subprocess.run(['dpkg-query', '-W', '-f=${db:Status-Status}',
                                'anduinos-whisper-gtk'], capture_output=True, text=True)
    if installed.stdout == 'installed':
        raise UiFailure('Voice installation must start with the optional package absent')
    # Match the existing Swap Control driver: launch in the graphical user's
    # manager so pkexec cannot select a text agent on the serial control TTY.
    environment = [
        f"--setenv={key}={value}"
        for key in ("HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                    "WAYLAND_DISPLAY", "DISPLAY", "NO_AT_BRIDGE",
                    "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP",
                    "DESKTOP_SESSION", "GDMSESSION")
        if (value := os.environ.get(key)) is not None
    ]
    unit = f"anduinos-acceptance-voice-install-{os.getpid()}"
    subprocess.run(['systemd-run', '--user', f'--unit={unit}', '--collect',
                    '--property=Type=exec', *environment, '--',
                    'anduinos-control-panel', '--topic', 'accessibility.voice-typing'],
                   check=True, capture_output=True, text=True)
    try:
        find_candidates(('Install Voice Typing', '安装语音输入'), label='voice install dialog', timeout=60)
        install = find_candidates(('Install', '安装'), label='install voice', require_enabled=True)
        if not perform_action(actionable(install), 0):
            raise UiFailure('Could not activate the installation button')
        find('polkit', timeout=30)
        _request_secret_delivery('password', 'voice-install-password', verify_character_count=False)
        event('qmp-key', request='voice-install-auth-submit', key='ret')
        wait_absent('polkit', timeout=30)
        find_candidates(('✓ Installed. Sign out and back in once, then press Super + H to start Voice Typing.',
                         '✓ 已安装。请注销并重新登录一次，然后按 Super + H 开始语音输入。'),
                        label='voice installation completed', timeout=900)
        result = subprocess.run(['dpkg-query', '-W', '-f=${Package} ${Version} ${db:Status-Status}\n',
                                 'anduinos-whisper-gtk', 'anduinos-whisper-framework',
                                 'anduinos-whisper-worker'], capture_output=True, text=True, check=True)
        (evidence / 'packages.txt').write_text(result.stdout)
        settings = Gio.Settings.new('org.gnome.shell')
        uuid = 'voice-typing@anduinos.com'
        if uuid not in settings.get_strv('enabled-extensions') or uuid in settings.get_strv('disabled-extensions'):
            raise UiFailure('Control Panel did not enable the installed extension')
        voice_diagnostics(evidence, 'installed')
        event('voice-install', status='passed', packages=result.stdout)
    finally:
        output = subprocess.run(['journalctl', '--user', '-u', unit, '--no-pager'],
                                capture_output=True, text=True)
        (evidence / 'control-panel.log').write_text(output.stdout + output.stderr)
        subprocess.run(['systemctl', '--user', 'stop', unit], check=False,
                       capture_output=True, text=True)


def wait_voice_overlay(phase: str) -> None:
    """GDM's Wayland socket can precede Shell extension/keybinding readiness."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    started = time.monotonic()
    first_error = ''
    while time.monotonic() - started < 30:
        try:
            state = bus.call_sync('org.gnome.Shell', OBJECT + '/UI', BUS + '.UI',
                'GetState', None, None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None).unpack()
            if state[0] in ('closed', 'ready'):
                event('voice-overlay-ready', phase=phase, state=state[0],
                      waited_ms=round((time.monotonic() - started) * 1000),
                      initial_error=first_error)
                return
        except GLib.Error as error:
            first_error = first_error or str(error)
        time.sleep(.2)
    raise UiFailure(f'Voice extension did not become ready after login: {first_error}')


def exercise_voice_activation(evidence: Path, phase: str) -> None:
    if phase not in ('first', 'repeat', 'relogin'):
        raise UiFailure('Unknown voice activation phase')
    cache = Path(GLib.get_user_cache_dir()) / 'anduinos-whisper/performance.json'
    first = phase == 'first'
    autohide_e2e = phase == 'repeat'
    if cache.exists() == first:
        raise UiFailure(f'{phase}: unexpected pre-activation cache existence')
    before = None if first else cache.read_bytes()
    if not first and before != (evidence / 'first-performance.json').read_bytes():
        raise UiFailure(f'{phase}: cache changed between activations')
    wav_path, expected_text, expected_words = (
        _expected_repeat_sample() if autohide_e2e else (Path(), '', [])
    )
    wait_voice_overlay(phase)
    voice_diagnostics(evidence, phase + '-before')
    settings = Gio.Settings.new('com.anduinos.voice-typing')
    if settings.get_string('recognition-backend') != 'auto':
        raise UiFailure('Voice test requires the production automatic backend default')
    # A real PipeWire source replaces unavailable physical VM microphones only.
    # The production daemon, worker, models and benchmark remain unmodified.
    audio_log = (evidence / f'{phase}-audio.log').open('w')
    audio = subprocess.Popen(['pw-loopback',
        '--capture-props=media.class=Audio/Sink node.name=acceptance_voice_sink',
        '--playback-props=media.class=Audio/Source node.name=acceptance_voice_source'],
        stdout=audio_log, stderr=audio_log)
    silence = None
    play = None
    target_proc = None
    target_log = None
    target_state_path = evidence / f'{phase}-target.json'
    dtp = _dash_to_panel_settings() if autohide_e2e else None
    saved_dtp = _snapshot_dash_to_panel(dtp) if dtp is not None else None
    dtp_restored = False
    old_microphone = settings.get_string('microphone')
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    states = []
    def signal(_connection, sender, _path, _interface, _signal, parameters):
        state, detail = parameters.unpack()
        states.append(state)
        event('voice-state', phase=phase, sender=sender, state=state, detail=detail)
    subscription = bus.signal_subscribe(BUS, BUS, 'StateChanged', OBJECT, None,
                                       Gio.DBusSignalFlags.NONE, signal)
    def spin(predicate, seconds=120):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if audio.poll() is not None:
                raise UiFailure('PipeWire microphone fixture exited')
            if 'error' in states:
                raise UiFailure(f'Voice daemon reported an error: {states}')
            if predicate():
                return
            time.sleep(.05)
        raise UiFailure(f'{phase}: timed out; states={states}')
    try:
        # Wait for the real graph node before selecting it as the microphone.
        def microphone_ready():
            nodes = json.loads(subprocess.check_output(['pw-dump'], text=True))
            return any(n.get('info', {}).get('props', {}).get('node.name') ==
                       'acceptance_voice_source' for n in nodes) and any(
                       n.get('info', {}).get('props', {}).get('node.name') ==
                       'acceptance_voice_sink' for n in nodes)
        spin(microphone_ready, 20)
        settings.set_string('microphone', 'acceptance_voice_source')
        Gio.Settings.sync()
        if autohide_e2e:
            assert dtp is not None and saved_dtp is not None
            silence = subprocess.Popen(
                [
                    'pw-cat',
                    '-p',
                    '--target=acceptance_voice_sink',
                    '--rate=16000',
                    '--channels=1',
                    '--format=s16',
                    '/dev/zero',
                ],
                stdout=audio_log,
                stderr=audio_log,
            )
            _configure_top_autohide_panel(dtp, bus)
            spin(_has_top_shell_panel, 10)
            target_state_path.unlink(missing_ok=True)
            target_log = (evidence / f'{phase}-target.log').open('w')
            target_proc = subprocess.Popen(
                [sys.executable, '-c', _GTK_TARGET_SCRIPT, str(target_state_path), REPEAT_TARGET_TITLE],
                stdout=target_log,
                stderr=target_log,
            )
            def target_ready_and_focused():
                if target_proc.poll() is not None:
                    raise UiFailure('Voice target GTK window exited unexpectedly')
                state = _read_target_state(target_state_path)
                return (
                    state.get('ready') is True
                    and state.get('active') is True
                    and state.get('focused') is True
                    and any(name(item) == REPEAT_TARGET_TITLE for item in visible_nodes())
                )
            spin(target_ready_and_focused, 20)
            spin(lambda: len(_desktop_frames()) == 1, 15)
            ding_frame = _desktop_frames()[0]
            ding_bounds = ding_frame.get_extents(Atspi.CoordType.SCREEN)
            if ding_bounds.width < 320 or ding_bounds.height < 240:
                raise UiFailure(
                    f'DING desktop frame returned unusable bounds: '
                    f'{(ding_bounds.x, ding_bounds.y, ding_bounds.width, ding_bounds.height)!r}'
                )
            click_x = round(ding_bounds.x + ding_bounds.width - 64, 3)
            click_y = round(ding_bounds.y + ding_bounds.height - 64, 3)
            event(
                'qmp-click',
                request='voice-repeat-focus-ding',
                target='desktop-background',
                accessible_name=name(ding_frame),
                role=role(ding_frame),
                application=owning_application(ding_frame),
                button='left',
                x_px=click_x,
                y_px=click_y,
                bounds=[ding_bounds.x, ding_bounds.y, ding_bounds.width, ding_bounds.height],
            )
            def ding_stole_focus():
                if target_proc.poll() is not None:
                    raise UiFailure('Voice target GTK window exited after DING click')
                state = _read_target_state(target_state_path)
                return (
                    state.get('active') is False
                    and any(name(item) == REPEAT_TARGET_TITLE for item in visible_nodes())
                )
            spin(ding_stole_focus, 15)
            event(
                'voice-ding-defocused',
                phase=phase,
                target_title=REPEAT_TARGET_TITLE,
                target_active=False,
                target_visible=True,
                ding_frame=name(ding_frame),
            )
        bus.flush_sync(None)  # Install the signal match before the keyboard gesture.
        event('qmp-key', request=f'voice-{phase}-start', key='meta_l-h')
        spin(lambda: 'listening' in states)
        # Check the Shell overlay independently of the daemon observation.
        ui = bus.call_sync('org.gnome.Shell', OBJECT + '/UI', BUS + '.UI',
                           'GetState', None, None, Gio.DBusCallFlags.NONE, 5000, None).unpack()
        if ui[0] != 'listening':
            raise UiFailure(f'Super+H did not show the listening overlay: {ui}')
        if autohide_e2e:
            play = subprocess.Popen(
                ['pw-play', '--target=acceptance_voice_sink', str(wav_path)],
                stdout=audio_log,
                stderr=audio_log,
            )
            last_overlay = {}
            def top_overlay_verified():
                nonlocal last_overlay
                observed = _inspect_top_autohide_overlay()
                if observed is None:
                    return False
                last_overlay = observed
                bounds = observed['overlay_bounds']
                panel_indices = observed['top_panel_indices']
                max_bottom = observed['max_panel_bottom']
                return (
                    bounds[1] >= 52
                    and bool(panel_indices)
                    and bounds[1] >= max_bottom
                    and observed['voice_ui_index'] > max(panel_indices)
                )
            try:
                spin(top_overlay_verified, 5)
            except UiFailure as error:
                raise UiFailure(
                    f'Top auto-hide voice overlay geometry/Z-order check failed: '
                    f'{last_overlay!r}'
                ) from error
            event(
                'voice-autohide-top-overlay',
                phase=phase,
                intellihide=True,
                position='TOP',
                **last_overlay,
            )
            spin(lambda: play.poll() is not None, 20)
            if play.returncode != 0:
                raise UiFailure(f'pw-play failed with exit code {play.returncode}')
            tail_deadline = time.monotonic() + 0.35
            spin(lambda: time.monotonic() >= tail_deadline, 2)
        else:
            settle = time.monotonic() + 2
            spin(lambda: time.monotonic() >= settle, 5)
        record = json.loads(cache.read_text())
        selected = record.get('selected', {})
        if selected.get('backend') not in ('cpu', 'gpu') or not isinstance(selected.get('threads'), int) or selected['threads'] < 1:
            raise UiFailure(f'Invalid persisted selection: {selected}')
        if ('calibrating' in states) != first:
            raise UiFailure(f'{phase}: incorrect calibration behavior: {states}')
        if not first and cache.read_bytes() != before:
            raise UiFailure(f'{phase}: cached selection was rewritten')
        (evidence / f'{phase}-performance.json').write_bytes(cache.read_bytes())
        event('qmp-key', request=f'voice-{phase}-stop', key='meta_l-h')
        spin(lambda: any(state in ('idle', 'ready') for state in states[states.index('listening') + 1:]))
        if autohide_e2e:
            assert target_proc is not None and dtp is not None and saved_dtp is not None
            last_target = {}
            def dictation_delivered():
                nonlocal last_target
                if target_proc.poll() is not None:
                    raise UiFailure('Voice target GTK window exited before receiving text')
                last_target = _read_target_state(target_state_path)
                return (
                    _words(str(last_target.get('text', ''))) == expected_words
                    and last_target.get('active') is True
                )
            try:
                spin(dictation_delivered, 15)
            except UiFailure as error:
                raise UiFailure(
                    f'Dictation did not reach GTK TextView after DING focus steal: '
                    f'expected={expected_text!r}, target={last_target!r}'
                ) from error
            observed_text = str(last_target.get('text', '')).strip()
            event(
                'voice-autohide-dictation',
                phase=phase,
                sample=wav_path.name,
                expected_text=expected_text,
                observed_text=observed_text,
                expected_words=expected_words,
                observed_words=_words(observed_text),
                target_reactivated=True,
            )
            _restore_dash_to_panel(dtp, saved_dtp)
            dtp_restored = True
            event('voice-taskbar-restored', phase=phase, restored=True)
        event('voice-activation', phase=phase, status='passed', states=states,
              cache=str(cache), sha256=hashlib.sha256(cache.read_bytes()).hexdigest(), overlay=ui)
    finally:
        if dtp is not None and saved_dtp is not None and not dtp_restored:
            try:
                _restore_dash_to_panel(dtp, saved_dtp)
            except Exception:
                for key, value in saved_dtp.items():
                    if value is not None:
                        dtp.set_value(key, value)
                    else:
                        dtp.reset(key)
                Gio.Settings.sync()
        voice_diagnostics(evidence, phase + '-after')
        bus.signal_unsubscribe(subscription)
        settings.set_string('microphone', old_microphone)
        Gio.Settings.sync()
        for child in (play, silence, target_proc, audio):
            if child is not None and child.poll() is None:
                child.terminate()
        for child in (play, silence, target_proc, audio):
            if child is not None:
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        if target_log is not None:
            target_log.close()
        audio_log.close()
