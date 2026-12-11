const Applet = imports.ui.applet;
const Gio = imports.gi.Gio;
const GLib = imports.gi.GLib;
const Util = imports.misc.util;

const POLL_INTERVAL_SECONDS = 60;
const GRADIENT_TICK_MS = 250;
const HUE_STEP_DEG = 6;
const HUE_SPREAD_DEG = 90;

const ZONE_CLASSES = {
    'ok': 'claude-usage-zone-ok',
    'cheaper': 'claude-usage-zone-cheaper',
    'no-helpers': 'claude-usage-zone-no-helpers',
    'stop': 'claude-usage-zone-stop',
    'unknown': 'claude-usage-zone-unknown'
};

function hslToHex(h, s, l) {
    const hue = ((h % 360) + 360) % 360;
    const sat = s / 100;
    const light = l / 100;
    const c = (1 - Math.abs(2 * light - 1)) * sat;
    const x = c * (1 - Math.abs(((hue / 60) % 2) - 1));
    const m = light - c / 2;

    let r = 0;
    let g = 0;
    let b = 0;
    if (hue < 60) {
        r = c; g = x; b = 0;
    } else if (hue < 120) {
        r = x; g = c; b = 0;
    } else if (hue < 180) {
        r = 0; g = c; b = x;
    } else if (hue < 240) {
        r = 0; g = x; b = c;
    } else if (hue < 300) {
        r = x; g = 0; b = c;
    } else {
        r = c; g = 0; b = x;
    }

    const toByte = (v) => {
        const n = Math.max(0, Math.min(255, Math.round((v + m) * 255)));
        return n.toString(16).padStart(2, '0');
    };
    return '#' + toByte(r) + toByte(g) + toByte(b);
}

function resolveRealPath(path) {
    if (!path) {
        return null;
    }
    let current = path;
    for (let depth = 0; depth < 8; depth++) {
        if (!GLib.file_test(current, GLib.FileTest.IS_SYMLINK)) {
            break;
        }
        try {
            const target = GLib.file_read_link(current);
            const parent = GLib.path_get_dirname(current);
            current = GLib.canonicalize_filename(target, parent);
        } catch (_e) {
            break;
        }
    }
    return current;
}

function findReadoutScript(metadataPath) {
    const candidates = [];
    const realDir = resolveRealPath(metadataPath);
    if (realDir) {
        candidates.push(GLib.canonicalize_filename('../../readout.py', realDir));
    }
    if (metadataPath) {
        candidates.push(GLib.canonicalize_filename('../../readout.py', metadataPath));
    }
    candidates.push('/opt/usage-dashboard/readout.py');
    candidates.push(
        GLib.build_filenamev([GLib.get_home_dir(), '.local', 'share', 'usage-dashboard', 'readout.py'])
    );

    for (let i = 0; i < candidates.length; i++) {
        if (GLib.file_test(candidates[i], GLib.FileTest.IS_REGULAR)) {
            return candidates[i];
        }
    }
    return candidates.length > 0 ? candidates[0] : '/opt/usage-dashboard/readout.py';
}

class ClaudeUsageApplet extends Applet.TextApplet {
    constructor(metadata, orientation, panel_height, instance_id) {
        super(orientation, panel_height, instance_id);

        this.setAllowedLayout(Applet.AllowedLayout.BOTH);
        this.actor.add_style_class_name('claude-usage-applet');
        this._applet_label.set_style('color: #000000; font-weight: bold;');

        this._destroyed = false;
        this._readoutPath = findReadoutScript(metadata && metadata.path);
        this._zone = 'unknown';
        this._url = null;
        this._hue = 0;
        this._pollTimerId = 0;
        this._gradientTimerId = 0;
        this._activeProc = null;

        this._applyZoneClass('unknown');
        this.set_applet_label('WK --');
        this.set_applet_tooltip('Claude weekly usage: loading...');

        this._refresh();
        this._pollTimerId = GLib.timeout_add_seconds(
            GLib.PRIORITY_DEFAULT,
            POLL_INTERVAL_SECONDS,
            () => {
                if (this._destroyed) {
                    this._pollTimerId = 0;
                    return GLib.SOURCE_REMOVE;
                }
                this._refresh();
                return GLib.SOURCE_CONTINUE;
            }
        );
    }

    _applyZoneClass(zone) {
        const validZone = Object.prototype.hasOwnProperty.call(ZONE_CLASSES, zone) ? zone : 'unknown';
        const keys = Object.keys(ZONE_CLASSES);
        for (let i = 0; i < keys.length; i++) {
            this.actor.remove_style_class_name(ZONE_CLASSES[keys[i]]);
        }
        this.actor.add_style_class_name(ZONE_CLASSES[validZone]);
        this._zone = validZone;

        if (validZone === 'ok') {
            this._startPsychedelicGradient();
        } else {
            this._stopPsychedelicGradient();
            this.actor.set_style(null);
        }
    }

    _startPsychedelicGradient() {
        this._applyGradientFrame();
        if (this._gradientTimerId) {
            return;
        }
        this._gradientTimerId = GLib.timeout_add(
            GLib.PRIORITY_DEFAULT,
            GRADIENT_TICK_MS,
            () => {
                if (this._destroyed || this._zone !== 'ok') {
                    this._gradientTimerId = 0;
                    return GLib.SOURCE_REMOVE;
                }
                this._hue = (this._hue + HUE_STEP_DEG) % 360;
                this._applyGradientFrame();
                return GLib.SOURCE_CONTINUE;
            }
        );
    }

    _stopPsychedelicGradient() {
        if (this._gradientTimerId) {
            GLib.source_remove(this._gradientTimerId);
            this._gradientTimerId = 0;
        }
    }

    _applyGradientFrame() {
        // Lightness 72% keeps black bold text >= 5.6:1 contrast across all 360 hues
        const c1 = hslToHex(this._hue, 95, 72);
        const c2 = hslToHex((this._hue + HUE_SPREAD_DEG) % 360, 95, 72);
        this.actor.set_style(
            'background-gradient-direction: horizontal; ' +
            'background-gradient-start: ' + c1 + '; ' +
            'background-gradient-end: ' + c2 + ';'
        );
    }

    _setMarkerClasses(stale, offline) {
        if (stale) {
            this.actor.add_style_class_name('claude-usage-stale');
        } else {
            this.actor.remove_style_class_name('claude-usage-stale');
        }

        if (offline) {
            this.actor.add_style_class_name('claude-usage-offline');
        } else {
            this.actor.remove_style_class_name('claude-usage-offline');
        }
    }

    _handleFailure(reason) {
        // Keep the last zone color intact; show WK ? to signal readout error
        this.set_applet_label('WK ?');
        this.set_applet_tooltip('Claude weekly usage readout failed: ' + reason);
    }

    _refresh() {
        if (this._destroyed || this._activeProc) {
            return;
        }

        const argv = ['python3', this._readoutPath, '--format', 'cinnamon'];
        try {
            this._activeProc = Util.spawnCommandLineAsyncIO(
                null,
                (stdout, stderr, exitCode) => {
                    this._activeProc = null;
                    if (this._destroyed) {
                        return;
                    }
                    if (exitCode !== 0 || !stdout) {
                        const detail = (stderr && stderr.trim()) ? stderr.trim() : ('exit ' + exitCode);
                        this._handleFailure(detail);
                        return;
                    }
                    let data;
                    try {
                        data = JSON.parse(stdout);
                    } catch (_parseErr) {
                        this._handleFailure('invalid JSON from readout.py');
                        return;
                    }
                    if (!data || typeof data !== 'object') {
                        this._handleFailure('empty readout response');
                        return;
                    }

                    const label = (typeof data.text === 'string' && data.text.length > 0)
                        ? data.text
                        : 'WK ?';
                    const tooltip = (typeof data.tooltip === 'string' && data.tooltip.length > 0)
                        ? data.tooltip
                        : label;

                    this.set_applet_label(label);
                    this.set_applet_tooltip(tooltip);
                    this._applyZoneClass(data.zone);
                    this._setMarkerClasses(Boolean(data.stale), Boolean(data.offline));

                    if (typeof data.url === 'string' && data.url.startsWith('https://')) {
                        this._url = data.url;
                    } else if (data.url === null || data.url === '') {
                        this._url = null;
                    }
                },
                { argv: argv }
            );
        } catch (err) {
            this._activeProc = null;
            this._handleFailure(err && err.message ? err.message : 'spawn error');
        }
    }

    on_applet_clicked() {
        if (typeof this._url === 'string' && this._url.startsWith('https://')) {
            try {
                Gio.AppInfo.launch_default_for_uri(this._url, null);
            } catch (err) {
                global.logError('claude-usage: failed to open dashboard URL: ' + err);
            }
        }
    }

    on_applet_removed_from_panel() {
        this._destroyed = true;
        if (this._pollTimerId) {
            GLib.source_remove(this._pollTimerId);
            this._pollTimerId = 0;
        }
        this._stopPsychedelicGradient();
        if (this._activeProc && this._activeProc.cancellable) {
            this._activeProc.cancellable.cancel();
            this._activeProc = null;
        }
    }
}

function main(metadata, orientation, panel_height, instance_id) {
    return new ClaudeUsageApplet(metadata, orientation, panel_height, instance_id);
}
