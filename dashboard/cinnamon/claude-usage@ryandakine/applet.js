const Applet = imports.ui.applet;
const Gio = imports.gi.Gio;
const GLib = imports.gi.GLib;
const Util = imports.misc.util;
const PopupMenu = imports.ui.popupMenu;
const St = imports.gi.St;
const Clutter = imports.gi.Clutter;

const POLL_INTERVAL_SECONDS = 60;
const GRADIENT_TICK_MS = 250;
const HUE_STEP_DEG = 6;
const HUE_SPREAD_DEG = 90;

const BAR_WIDTH_PX = 240;
const LEVEL_COLORS = {
    'ok': '#00c896',
    'high': '#ff9f1c',
    'out': '#ff5c8a',
    'cheaper': '#ffd60a',
    'no-helpers': '#ff9f1c',
    'stop': '#ff5c8a',
    'unknown': '#c77dff'
};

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
        this._card = null;
        this._cardError = null;

        this.menuManager = new PopupMenu.PopupMenuManager(this);
        this.menu = new Applet.AppletPopupMenu(this, orientation);
        this.menuManager.addMenu(this.menu);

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
        this._card = null;
        this._cardError = String(reason).slice(0, 120);
        if (this.menu.isOpen) {
            this._buildMenu();
        }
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

                    this._card = (data.card && typeof data.card === 'object') ? data.card : null;
                    this._cardError = null;
                    if (this.menu.isOpen) {
                        this._buildMenu();
                    }
                },
                { argv: argv }
            );
        } catch (err) {
            this._activeProc = null;
            this._handleFailure(err && err.message ? err.message : 'spawn error');
        }
    }

    _openDashboard() {
        if (typeof this._url === 'string' && this._url.startsWith('https://')) {
            try {
                Gio.AppInfo.launch_default_for_uri(this._url, null);
            } catch (err) {
                global.logError('claude-usage: failed to open dashboard URL: ' + err);
            }
        }
    }

    _label(text, style) {
        return new St.Label({ text: String(text), style: style });
    }

    _bar(pct, color) {
        const share = Math.max(0, Math.min(100, Number(pct) || 0)) / 100;
        const track = new St.BoxLayout({
            x_expand: false,
            x_align: Clutter.ActorAlign.START,
            style: 'width: ' + BAR_WIDTH_PX + 'px; height: 8px; border-radius: 4px; ' +
                'background-color: rgba(128,128,128,0.35);'
        });
        track.add_actor(new St.Widget({
            style: 'width: ' + Math.max(4, Math.round(BAR_WIDTH_PX * share)) + 'px; height: 8px; ' +
                'border-radius: 4px; background-color: ' + color + ';'
        }));
        return track;
    }

    _buildMenu() {
        this.menu.removeAll();
        const card = this._card;
        const box = new St.BoxLayout({ vertical: true, style: 'spacing: 6px; padding: 4px 6px; min-width: 300px;' });

        if (!card) {
            box.add_actor(this._label(this._cardError ? 'Readout failed: ' + this._cardError : 'No usage reading yet',
                'font-size: 15px;'));
        } else {
            const zoneColor = LEVEL_COLORS[card.zone] || LEVEL_COLORS.unknown;
            box.add_actor(this._label('Claude week', 'font-size: 14px; opacity: 0.8;'));
            const head = new St.BoxLayout({ style: 'spacing: 12px;' });
            head.add_actor(this._label(card.pct === null ? '--' : Math.round(card.pct) + '%',
                'font-size: 34px; font-weight: bold;'));
            head.add_actor(this._label(card.zone_label || '',
                'font-size: 13px; font-weight: bold; color: ' + zoneColor + ';'));
            box.add_actor(head);
            if (card.pct !== null) {
                box.add_actor(this._bar(card.pct, zoneColor));
            }
            box.add_actor(this._label(card.pace || '', 'font-size: 15px; font-weight: bold;'));
            if (card.detail) {
                box.add_actor(this._label(card.detail, 'font-size: 14px; opacity: 0.9;'));
            }

            const accounts = Array.isArray(card.accounts) ? card.accounts : [];
            if (accounts.length > 0) {
                box.add_actor(this._label('Other accounts (week used)',
                    'font-size: 14px; opacity: 0.8; padding-top: 10px;'));
            }
            for (let i = 0; i < accounts.length; i++) {
                const a = accounts[i];
                const row = new St.BoxLayout({ style: 'spacing: 10px;' });
                row.add_actor(this._label(a.label, 'font-size: 15px; font-weight: bold; min-width: 120px;'));
                row.add_actor(this._label(a.value, 'font-size: 15px; font-weight: bold; color: ' +
                    (LEVEL_COLORS[a.level] || 'inherit') + ';'));
                box.add_actor(row);
                if (a.pct !== null && a.pct !== undefined) {
                    box.add_actor(this._bar(a.pct, LEVEL_COLORS[a.level] || LEVEL_COLORS.ok));
                }
                if (a.note) {
                    box.add_actor(this._label(a.note, 'font-size: 14px; opacity: 0.9;'));
                }
            }
        }

        const item = new PopupMenu.PopupBaseMenuItem({ reactive: false });
        item.addActor(box, { expand: true, span: -1 });
        this.menu.addMenuItem(item);

        if (typeof this._url === 'string' && this._url.startsWith('https://')) {
            this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
            const open = new PopupMenu.PopupMenuItem('Open full dashboard');
            open.connect('activate', () => this._openDashboard());
            this.menu.addMenuItem(open);
        }
    }

    on_applet_clicked() {
        if (!this.menu.isOpen) {
            this._buildMenu();
        }
        this.menu.toggle();
    }

    on_applet_removed_from_panel() {
        this._destroyed = true;
        this.menu.destroy();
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
