# punto-linux

Автопереключатель раскладки для Linux (X11) в духе Punto Switcher.
Набрали `ghbdtn` и пробел, получили `привет`, раскладка переключилась сама.

Без зависимостей: Python 3 + системные библиотеки (libX11, libXtst, libenchant-2)
и словари hunspell `en_US` / `ru_RU`.

## Как работает

- Нажатия слушаются через расширение X11 **XRecord** (root не нужен).
- Слово хранится как коды клавиш, поэтому его можно прочитать в обеих раскладках.
- На пробеле слово проверяется по словарям hunspell через libenchant. Если слова
  нет в словаре, решает модель буквосочетаний, обученная на тех же словарях.
- Если слово набрано не в той раскладке, оно стирается, раскладка переключается
  (сочетанием GNOME `Super+Space`, чтобы индикатор не сбивался), и те же клавиши
  набираются заново через **XTest**.
- Короткие слова (`z`→`я`, `d`→`в`) решаются по следующему слову: `z gjqle` → `я пойду`.

## Клавиши

| Клавиша | Действие |
|---|---|
| `Pause` | отменить последнее автоисправление (слово попадает в исключения) или перевести последнее слово вручную |
| `Shift+Pause` | включить/выключить автопереключение |

`kill -USR1 <pid>` тоже включает/выключает.

## Установка

### 1. Проверьте, что сессия X11

```sh
echo $XDG_SESSION_TYPE      # должно быть x11
```

Если там `wayland`: выйдите из системы, на экране входа нажмите на шестерёнку
и выберите «GNOME на Xorg».

### 2. Поставьте зависимости (если их ещё нет)

Debian / Ubuntu:

```sh
sudo apt install python3 libx11-6 libxtst6 libenchant-2-2 hunspell-ru hunspell-en-us
```

Fedora: `sudo dnf install python3 libX11 libXtst enchant2 hunspell-ru hunspell-en-US`
Arch: `sudo pacman -S python libx11 libxtst enchant hunspell-ru hunspell-en_us`

### 3. Скачайте

```sh
git clone https://github.com/murikbmx/switcher.git
cd switcher
```

### 4. Проверьте, что словари находятся

```sh
python3 punto.py --check ghbdtn hello
# ghbdtn          -> switch привет
# hello           -> keep
```

### 5. Запустите

Попробовать в терминале (остановка — Ctrl+C):

```sh
python3 punto.py
```

Поставить в автозапуск и запустить в фоне:

```sh
./install.sh
```

После этого программа будет стартовать при каждом входе в систему.
Лог пишется в `~/.cache/punto-linux.log`.

### Флаги в панели GNOME

`install.sh` заодно ставит расширение `layout-flags@murikbmx.github.com`. Оно
показывает флаг вместо «en»/«ru» в индикаторе раскладки (🇺🇸 🇷🇺) и в его меню.
Ещё через него punto-linux переключает раскладку средствами самого GNOME, поэтому
индикатор и раскладка в окнах всегда совпадают. **Без расширения автопереключение
в GNOME работает хуже**, ставьте его обязательно.
После установки перезапустите GNOME Shell: `Alt+F2`, `r`, `Enter` (в X11) или
перезайдите в систему. Для цветных флагов нужен шрифт `fonts-noto-color-emoji`.

Выключить: `gnome-extensions disable layout-flags@murikbmx.github.com`.

### Удаление

```sh
pkill -f punto.py
rm ~/.config/autostart/punto-linux.desktop
rm -r ~/.config/punto-linux ~/.cache/punto-linux
gnome-extensions disable layout-flags@murikbmx.github.com
rm ~/.local/share/gnome-shell/extensions/layout-flags@murikbmx.github.com
```

## Если что-то не работает

- **Раскладка не переключается, «откатывается» или индикатор показывает не тот язык.**
  Проверьте, что расширение активно: `gnome-extensions info layout-flags@murikbmx.github.com`
  (Состояние: ACTIVE). После обновления расширения перезапустите GNOME Shell (`Alt+F2`, `r`).
  В логе `~/.cache/punto-linux.log` не должно быть строк «переключаю через XKB».
- **Языки перепутаны.** Посмотрите `setxkbmap -query`: первая раскладка — группа 0,
  вторая — группа 1. Поправьте `groups` в конфиге.
- **Слово исправилось зря.** Нажмите `Pause`: исправление отменится, и слово больше
  не будет исправляться.
- **Посмотреть, что решает программа:** `python3 punto.py --debug`
  (внимание: в лог попадает набираемый текст).

## Для разработки

```sh
python3 -m unittest test_punto          # тесты, X-сервер не нужен
```

## Настройки

`~/.config/punto-linux/config.json` создаётся при первом запуске:

- `switch_method`: `auto` (по умолчанию: через расширение GNOME по D-Bus, если его нет — сочетанием клавиш, в крайнем случае напрямую через XKB), либо `dbus`, `hotkey` или `xkb`;
- `layouts`: раскладка XKB для каждого языка, по умолчанию `{"en": "us", "ru": "ru"}`;
- `gnome_hotkey`: сочетание переключения раскладки, по умолчанию `["Super_L", "space"]`;
- `groups`: какой группе XKB соответствует какой язык;
- `exclude_classes`: WM_CLASS окон без автопереключения, например `["Keepassxc"]`;
- `min_len`, `heuristic_min_len`, `margin`: чувствительность.

Исключения хранятся в `~/.config/punto-linux/exceptions.txt`, по одному слову в строке.

## Ограничения

- Только X11. В Wayland перехватывать клавиатуру так нельзя.
- Пароли не распознаются, поэтому окна менеджеров паролей лучше добавить в `exclude_classes`.
- Enter, Tab, стрелки, клик мышью и сочетания с Ctrl/Alt сбрасывают текущее слово.
