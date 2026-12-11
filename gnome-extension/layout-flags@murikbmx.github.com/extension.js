// Показывает флаг страны вместо короткого названия раскладки («en» → 🇺🇸).
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {getInputSourceManager} from 'resource:///org/gnome/shell/ui/status/keyboard.js';

// Раскладки XKB, у которых код не совпадает с кодом страны
const OVERRIDES = {
    en: 'US', uk: 'GB', epo: null, latam: null, brai: null,
};

function flagFor(source) {
    // 'us', 'ru', 'de+neo', 'fr(azerty)' → код страны
    const base = (source.xkbId || source.id || '').split(/[+(]/)[0].toLowerCase();
    let cc = base in OVERRIDES ? OVERRIDES[base] : base.toUpperCase();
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
    }

    disable() {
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
}
