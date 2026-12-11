#!/bin/sh
# Добавляет punto-linux в автозапуск GNOME и запускает его.
set -e
DIR=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/punto-linux.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Punto Linux
Comment=Автопереключатель раскладки
Exec=python3 $DIR/punto.py
Icon=input-keyboard
X-GNOME-Autostart-enabled=true
NoDisplay=true
EOF
echo "Автозапуск: ~/.config/autostart/punto-linux.desktop"

# расширение GNOME: флаги в индикаторе раскладки
EXT=layout-flags@murikbmx.github.com
if command -v gnome-extensions >/dev/null; then
    mkdir -p "$HOME/.local/share/gnome-shell/extensions"
    ln -sfn "$DIR/gnome-extension/$EXT" "$HOME/.local/share/gnome-shell/extensions/$EXT"
    cur=$(gsettings get org.gnome.shell enabled-extensions)
    case "$cur" in
        *"$EXT"*) ;;
        "@as []"|"[]") gsettings set org.gnome.shell enabled-extensions "['$EXT']" ;;
        *) gsettings set org.gnome.shell enabled-extensions "${cur%]}, '$EXT']" ;;
    esac
    echo "Флаги: перезапустите GNOME Shell (Alt+F2, r, Enter) или перезайдите"
fi
pkill -f "$DIR/punto.py" 2>/dev/null || true
nohup python3 "$DIR/punto.py" > "$HOME/.cache/punto-linux.log" 2>&1 &
echo "Запущен, лог: ~/.cache/punto-linux.log"
