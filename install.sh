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
pkill -f "$DIR/punto.py" 2>/dev/null || true
nohup python3 "$DIR/punto.py" > "$HOME/.cache/punto-linux.log" 2>&1 &
echo "Запущен, лог: ~/.cache/punto-linux.log"
