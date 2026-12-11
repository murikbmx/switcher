// 1) Показывает флаг страны вместо короткого названия раскладки («en» → 🇺🇸).
// 2) Даёт punto-linux переключать раскладку через сам GNOME (D-Bus), чтобы
//    индикатор и раскладка в окнах не расходились.
import Gio from 'gi://Gio';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {getInputSourceManager} from 'resource:///org/gnome/shell/ui/status/keyboard.js';

const DBUS_PATH = '/com/github/murikbmx/Switcher';
const DBUS_IFACE = `
<node>
  <interface name="com.github.murikbmx.Switcher">
    <method name="Activate">
      <arg type="s" direction="in" name="layout"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="Current">
      <arg type="s" direction="out" name="layout"/>
    </method>
  </interface>
</node>`;

// Раскладки XKB, у которых код не совпадает с кодом страны
const OVERRIDES = {
    en: 'US', uk: 'GB', epo: null, latam: null, brai: null,
};

function layoutOf(source) {
    return (source.xkbId || source.id || '').split(/[+(]/)[0].toLowerCase();
}

function flagFor(source) {
    const base = layoutOf(source);
    const cc = base in OVERRIDES ? OVERRIDES[base] : base.toUpperCase();
    if (!cc || !/^[A-Z]{2}$/.test(cc))
        return null;
    return String.fromCodePoint(...[...cc].map(c => 0x1F1E6 + c.charCodeAt(0) - 65));
}

export default class LayoutFlags extends Extension {
    enable() {
        this._manager = getInputSourceManager();
        this._originals = new Map();
        this._manager.connectObject('sources-changed', () => {
            this._originals.clear();   // источники пересозданы заново
            this._apply();
        }, this);
        this._apply();

        this._dbus = Gio.DBusExportedObject.wrapJSObject(DBUS_IFACE, this);
        this._dbus.export(Gio.DBus.session, DBUS_PATH);
    }

    disable() {
        this._dbus.unexport();
        this._dbus = null;
        this._manager.disconnectObject(this);
        for (const [source, name] of this._originals)
            source.shortName = name;
        this._originals = null;
        this._manager = null;
    }

    _apply() {
        for (const source of Object.values(this._manager.inputSources)) {
            const flag = flagFor(source);
            if (!flag || source.shortName === flag)
                continue;
            this._originals.set(source, source.shortName);
            source.shortName = flag;   // сеттер шлёт 'changed' → панель и меню обновятся
        }
    }

    // ---- D-Bus

    Activate(layout) {
        const source = Object.values(this._manager.inputSources)
            .find(s => layoutOf(s) === layout || s.id === layout);
        if (!source)
            return false;
        source.activate(false);
        return true;
    }

    Current() {
        const cur = this._manager.currentSource;
        return cur ? layoutOf(cur) : '';
    }
}
