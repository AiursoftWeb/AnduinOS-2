// Test-only Shell observer: no theme, extension, authentication or actor changes.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const output = Gio.File.new_for_path('/tmp/anduinos-unlock-theme.json');
const stop = Gio.File.new_for_path('/tmp/anduinos-unlock-theme.stop');
const settings = new Gio.Settings({schema_id: 'org.gnome.shell.extensions.user-theme'});
const report = {complete: false, error: null, current: null, events: []};
const started = GLib.get_monotonic_time();
let previous = '';

function save() {
    output.replace_contents(JSON.stringify(report), null, false,
        Gio.FileCreateFlags.REPLACE_DESTINATION, null);
}

function sample() {
    const theme = St.ThemeContext.get_for_stage(global.stage).get_theme();
    const unlock = Main.extensionManager.lookup('unlock-theme@anduinos.com');
    const desktop = Main.extensionManager.lookup('user-theme@gnome-shell-extensions.gcampax.github.com');
    const dialog = Main.screenShield?._dialog ?? null;
    const authPrompt = dialog?._authPrompt ?? null;
    const entry = authPrompt?._entry ?? null;
    const clutterText = entry?.clutter_text ?? null;
    const messageActor = authPrompt?._message ?? null;
    const focus = global.stage.get_key_focus();
    let passwordFocused = false;
    for (let actor = focus; actor; actor = actor.get_parent()) {
        if (actor.has_style_class_name?.('login-dialog-prompt-entry'))
            passwordFocused = true;
    }
    const dialogVisible = Boolean(dialog?.visible);
    const authPromptVisible = Boolean(authPrompt?.visible);
    const passwordEntryMapped = Boolean(entry?.mapped);
    const passwordEntryReactive = Boolean(entry?.reactive) && Boolean(clutterText?.reactive);
    const passwordEntryEditable = Boolean(clutterText?.editable);
    // Read only the character count; never inspect or record password text.
    const passwordLength = typeof entry?.get_text === 'function' ? entry.get_text().length : null;
    const verificationStatus = typeof authPrompt?.verificationStatus === 'number'
        ? authPrompt.verificationStatus
        : null;
    const messageVisible = Boolean(messageActor?.visible);
    const authMessage = messageVisible && typeof messageActor.text === 'string' && messageActor.text.length > 0
        ? messageActor.text
        : null;
    const authMessageStyle = messageVisible && typeof messageActor.get_style_class_name === 'function'
        ? (messageActor.get_style_class_name() || null)
        : null;
    const authMessageIsError = Boolean(
        messageVisible && (
            messageActor.has_style_class_name?.('login-dialog-message-warning') ||
            messageActor.has_style_class_name?.('login-dialog-message-error')
        )
    );
    const focusActor = focus ? (focus.name || focus.constructor?.name || null) : null;
    const passwordEntryReady = Boolean(
        Main.sessionMode.isLocked &&
        dialogVisible &&
        authPromptVisible &&
        passwordFocused &&
        passwordEntryMapped &&
        passwordEntryReactive &&
        passwordEntryEditable &&
        verificationStatus !== 5
    );
    // GNOME's public extension state 1 is ENABLED (46), named ACTIVE in 50.
    const current = {
        pid: Number(GLib.file_read_link('/proc/self')),
        locked: Main.sessionMode.isLocked,
        greeter: Main.sessionMode.isGreeter,
        selected: settings.get_string('name'),
        application: theme.application_stylesheet?.get_path() ?? null,
        stylesheets: theme.get_custom_stylesheets().map(file => file.get_path() ?? file.get_uri()),
        unlockEnabled: unlock?.enabled === true,
        unlockActive: unlock?.state === 1,
        desktopActive: desktop?.state === 1,
        passwordFocused,
        dialogVisible,
        authPromptVisible,
        passwordEntryMapped,
        passwordEntryReactive,
        passwordEntryEditable,
        passwordEntryReady,
        passwordLength,
        verificationStatus,
        authMessage,
        authMessageStyle,
        authMessageIsError,
        focusActor,
    };
    const signature = JSON.stringify(current);
    if (signature !== previous) {
        report.current = current;
        report.events.push({seconds: (GLib.get_monotonic_time() - started) / 1000000, ...current});
        previous = signature;
        save();
    }
}

try {
    sample();
    Main.lookingGlass.close();
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, 150, () => {
        try {
            sample();
            if (stop.query_exists(null)) {
                report.complete = true;
                save();
                return GLib.SOURCE_REMOVE;
            }
            if (GLib.get_monotonic_time() - started > 300000000)
                throw new Error('Unlock theme observation timed out');
        } catch (error) {
            report.error = String(error);
            save();
            return GLib.SOURCE_REMOVE;
        }
        return GLib.SOURCE_CONTINUE;
    });
} catch (error) {
    report.error = String(error);
    save();
    Main.lookingGlass.close();
}
