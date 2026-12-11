#!/usr/bin/env python3
"""punto-linux — автопереключатель раскладки для X11 (аналог Punto Switcher).

Слушает клавиатуру через XRecord; когда слово закончено пробелом и оно набрано
не в той раскладке, стирает его, переключает раскладку и набирает те же
клавиши заново (XTest).

Клавиши:
  Pause        — отменить последнее автоисправление (слово запоминается
                 как исключение) или перевести последнее слово вручную;
  Shift+Pause  — включить/выключить автопереключение.
Сигнал SIGUSR1 тоже включает/выключает.
"""
import argparse
import ctypes
import json
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine import (KEEP, SHORT, SWITCH, PRINTABLE, BigramModel, Engine,  # noqa: E402
                    Speller, interpret)

log = logging.getLogger('punto')

CONFIG_DIR = os.path.expanduser('~/.config/punto-linux')
CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')
EXCEPTIONS_FILE = os.path.join(CONFIG_DIR, 'exceptions.txt')
CACHE_FILE = os.path.expanduser('~/.cache/punto-linux/bigrams.json')

DEFAULT_CONFIG = {
    # 'auto' — через расширение GNOME по D-Bus, если его нет — сочетанием
    # клавиш, в крайнем случае напрямую через XKB;
    # 'dbus' / 'hotkey' / 'xkb' — только этот способ (с откатом на XKB).
    'switch_method': 'auto',
    'gnome_hotkey': ['Super_L', 'space'],
    # раскладка XKB для каждого языка (для переключения через D-Bus)
    'layouts': {'en': 'us', 'ru': 'ru'},
    # группы XKB: какая группа какой язык
    'groups': {'en': 0, 'ru': 1},
    # WM_CLASS окон, где автопереключение не работает (вручную по Pause — работает)
    'exclude_classes': [],
    'min_len': 3,
    'heuristic_min_len': 5,
    'margin': 1.2,
    'key_delay_ms': 1,
    'notify': True,
}

# --------------------------------------------------------------- X11 ctypes

xlib = ctypes.CDLL('libX11.so.6')
xtst = ctypes.CDLL('libXtst.so.6')

c_void_p, c_int, c_uint, c_ulong = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong

xlib.XInitThreads.restype = c_int
xlib.XOpenDisplay.restype = c_void_p
xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
xlib.XCloseDisplay.argtypes = [c_void_p]
xlib.XFlush.argtypes = [c_void_p]
xlib.XSync.argtypes = [c_void_p, c_int]
xlib.XDefaultRootWindow.restype = c_ulong
xlib.XDefaultRootWindow.argtypes = [c_void_p]
xlib.XGetInputFocus.argtypes = [c_void_p, ctypes.POINTER(c_ulong), ctypes.POINTER(c_int)]
xlib.XStringToKeysym.restype = c_ulong
xlib.XStringToKeysym.argtypes = [ctypes.c_char_p]
xlib.XKeysymToKeycode.restype = ctypes.c_ubyte
xlib.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
xlib.XGrabKey.argtypes = [c_void_p, c_int, c_uint, c_ulong, c_int, c_int, c_int]
xlib.XPending.argtypes = [c_void_p]
xlib.XNextEvent.argtypes = [c_void_p, c_void_p]
xlib.XQueryTree.argtypes = [c_void_p, c_ulong, ctypes.POINTER(c_ulong), ctypes.POINTER(c_ulong),
                            ctypes.POINTER(ctypes.POINTER(c_ulong)), ctypes.POINTER(c_uint)]
xlib.XFree.argtypes = [c_void_p]


class XClassHint(ctypes.Structure):
    _fields_ = [('res_name', ctypes.c_char_p), ('res_class', ctypes.c_char_p)]


xlib.XGetClassHint.argtypes = [c_void_p, c_ulong, ctypes.POINTER(XClassHint)]


class XkbStateRec(ctypes.Structure):
    _fields_ = [('group', ctypes.c_ubyte), ('locked_group', ctypes.c_ubyte),
                ('base_group', ctypes.c_ushort), ('latched_group', ctypes.c_ushort),
                ('mods', ctypes.c_ubyte), ('base_mods', ctypes.c_ubyte),
                ('latched_mods', ctypes.c_ubyte), ('locked_mods', ctypes.c_ubyte),
                ('compat_state', ctypes.c_ubyte), ('grab_mods', ctypes.c_ubyte),
                ('compat_grab_mods', ctypes.c_ubyte), ('lookup_mods', ctypes.c_ubyte),
                ('compat_lookup_mods', ctypes.c_ubyte), ('ptr_buttons', ctypes.c_ushort)]


xlib.XkbGetState.argtypes = [c_void_p, c_uint, ctypes.POINTER(XkbStateRec)]
xlib.XkbLockGroup.argtypes = [c_void_p, c_uint, c_uint]
XKB_USE_CORE_KBD = 0x100

xtst.XTestFakeKeyEvent.argtypes = [c_void_p, c_uint, c_int, c_ulong]

ERROR_HANDLER = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)
_ignore_errors = ERROR_HANDLER(lambda d, e: 0)
xlib.XSetErrorHandler.argtypes = [ERROR_HANDLER]


class XRecordRange8(ctypes.Structure):
    _fields_ = [('first', ctypes.c_ubyte), ('last', ctypes.c_ubyte)]


class XRecordRange16(ctypes.Structure):
    _fields_ = [('first', ctypes.c_ushort), ('last', ctypes.c_ushort)]


class XRecordExtRange(ctypes.Structure):
    _fields_ = [('ext_major', XRecordRange8), ('ext_minor', XRecordRange16)]


class XRecordRange(ctypes.Structure):
    _fields_ = [('core_requests', XRecordRange8), ('core_replies', XRecordRange8),
                ('ext_requests', XRecordExtRange), ('ext_replies', XRecordExtRange),
                ('delivered_events', XRecordRange8), ('device_events', XRecordRange8),
                ('errors', XRecordRange8), ('client_started', c_int), ('client_died', c_int)]


class XRecordInterceptData(ctypes.Structure):
    _fields_ = [('id_base', c_ulong), ('server_time', c_ulong), ('client_seq', c_ulong),
                ('category', c_int), ('client_swapped', c_int),
                ('data', ctypes.POINTER(ctypes.c_ubyte)), ('data_len', c_ulong)]


RECORD_CB = ctypes.CFUNCTYPE(None, c_void_p, ctypes.POINTER(XRecordInterceptData))
xtst.XRecordAllocRange.restype = ctypes.POINTER(XRecordRange)
xtst.XRecordCreateContext.restype = c_ulong
xtst.XRecordCreateContext.argtypes = [c_void_p, c_int, ctypes.POINTER(c_ulong), c_int,
                                      ctypes.POINTER(ctypes.POINTER(XRecordRange)), c_int]
xtst.XRecordEnableContext.argtypes = [c_void_p, c_ulong, RECORD_CB, c_void_p]
xtst.XRecordFreeData.argtypes = [ctypes.POINTER(XRecordInterceptData)]
xtst.XRecordDisableContext.argtypes = [c_void_p, c_ulong]

KEY_PRESS, KEY_RELEASE, BUTTON_PRESS = 2, 3, 4
XRECORD_FROM_SERVER = 0
XRECORD_ALL_CLIENTS = 3

# keycodes (evdev + 8)
KC_BACKSPACE, KC_SPACE, KC_CAPS, KC_PAUSE = 22, 65, 66, 127
KC_SHIFT = {50, 62}
KC_CTRL = {37, 105}
KC_ALT = {64, 108}
KC_SUPER = {133, 134}
KC_MARKER = 248          # клавиша без символов: метка конца нашей вставки
MODIFIERS = KC_SHIFT | KC_CTRL | KC_ALT | KC_SUPER | {KC_CAPS}


# --------------------------------------------------------------- утилиты

def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE) as f:
            cfg.update(json.load(f))
    else:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG_FILE, 'w') as f:
            json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
    return cfg


def load_exceptions():
    if not os.path.exists(EXCEPTIONS_FILE):
        return set()
    with open(EXCEPTIONS_FILE, encoding='utf-8') as f:
        return {ln.strip().lower() for ln in f if ln.strip() and not ln.startswith('#')}


def add_exception(word):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(EXCEPTIONS_FILE, 'a', encoding='utf-8') as f:
        f.write(word.lower() + '\n')


def notify(title, body=''):
    try:
        subprocess.Popen(
            ['gdbus', 'call', '--session', '--dest', 'org.freedesktop.Notifications',
             '--object-path', '/org/freedesktop/Notifications',
             '--method', 'org.freedesktop.Notifications.Notify',
             'Punto', '0', 'input-keyboard', title, body, '[]', '{}', '1500'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


# --------------------------------------------------------------- демон

class Token:
    __slots__ = ('keys', 'group')

    def __init__(self, group):
        self.keys = []
        self.group = group


SPACE = 'space'


class Item:
    """Символ на экране; сравнивается по идентичности объекта."""
    __slots__ = ('kc', 'shift', 'group')

    def __init__(self, kc, shift, group):
        self.kc, self.shift, self.group = kc, shift, group


class Punto:
    def __init__(self, cfg, engine):
        self.cfg = cfg
        self.engine = engine
        self.groups = cfg['groups']
        self.lang_of_group = {g: lang for lang, g in self.groups.items()}
        self.delay = cfg['key_delay_ms'] / 1000.0
        self.enabled = True
        self.q = queue.Queue()

        self.dpy = xlib.XOpenDisplay(None)          # для вставки и запросов
        self.rec_ctrl = xlib.XOpenDisplay(None)     # управление XRecord
        self.rec_data = xlib.XOpenDisplay(None)     # поток данных XRecord
        if not (self.dpy and self.rec_ctrl and self.rec_data):
            raise RuntimeError('не удалось подключиться к X-серверу (нужна сессия X11)')
        self.root = xlib.XDefaultRootWindow(self.dpy)

        hk = [xlib.XKeysymToKeycode(self.dpy, xlib.XStringToKeysym(k.encode()))
              for k in cfg['gnome_hotkey']]
        self.switch_keys = [k for k in hk if k]

        # состояние
        self.mods = set()
        self.tail = []          # что на экране после последнего сброса: Token | SPACE
        self.open = False       # последний Token ещё набирается
        self.pending = []       # индексы коротких слов в tail, ждущих решения
        self.last_fix = None    # (start_index, исходная группа) последнего автоисправления
        self.ignoring = False
        self.ev_srv, self.ev_got = 0, 0.0
        self.injected, self.window, self.fix = [], [], None
        self.switch_ms = 0.0
        self._bus = None            # соединение D-Bus (gi), False — нет gi
        self.ext_ok = False         # отвечает ли расширение GNOME (см. ext_watch)
        self.focus = None
        self.excluded = False

    # ---------------- X helpers

    def xkb_state(self):
        st = XkbStateRec()
        xlib.XkbGetState(self.dpy, XKB_USE_CORE_KBD, ctypes.byref(st))
        return st

    def group(self):
        return self.xkb_state().group

    def caps(self):
        return bool(self.xkb_state().locked_mods & 2)

    def focus_window(self):
        win, rev = c_ulong(), c_int()
        xlib.XGetInputFocus(self.dpy, ctypes.byref(win), ctypes.byref(rev))
        return win.value

    def window_class(self, win):
        root, parent = c_ulong(), c_ulong()
        children, n = ctypes.POINTER(c_ulong)(), c_uint()
        for _ in range(10):
            if win in (0, 1, self.root):
                return ''
            hint = XClassHint()
            if xlib.XGetClassHint(self.dpy, win, ctypes.byref(hint)):
                cls = (hint.res_class or b'').decode(errors='ignore')
                if hint.res_name:
                    xlib.XFree(hint.res_name)
                if hint.res_class:
                    xlib.XFree(hint.res_class)
                return cls
            if not xlib.XQueryTree(self.dpy, win, ctypes.byref(root), ctypes.byref(parent),
                                   ctypes.byref(children), ctypes.byref(n)):
                return ''
            if children:
                xlib.XFree(children)
            win = parent.value
        return ''

    def fake(self, kc, press):
        xtst.XTestFakeKeyEvent(self.dpy, kc, press, 0)
        self.injected.append((KEY_PRESS if press else KEY_RELEASE, kc))

    def tap(self, kc, shift=False):
        if shift:
            self.fake(50, True)
        self.fake(kc, True)
        self.fake(kc, False)
        if shift:
            self.fake(50, False)
        xlib.XFlush(self.dpy)
        time.sleep(self.delay)

    def wait_group(self, target, timeout=0.5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.group() == target:
                return True
            time.sleep(0.005)
        return False

    def switch_dbus(self, target):
        layout = self.cfg['layouts'].get(self.lang(target))
        if not layout:
            return False
        args = ('org.gnome.Shell', '/com/github/murikbmx/Switcher',
                'com.github.murikbmx.Switcher', 'Activate')
        if self._bus is None:
            try:
                from gi.repository import Gio, GLib
                self._bus = (Gio.bus_get_sync(Gio.BusType.SESSION), Gio, GLib)
            except Exception:
                self._bus = False
        if self._bus:
            # Шлём без ожидания ответа: группа XKB меняется в самом начале
            # обработки, а ответ GNOME приходит заметно позже (обновление
            # индикатора и пр.). Успех проверяет wait_group().
            bus, Gio, GLib = self._bus
            try:
                msg = Gio.DBusMessage.new_method_call(*args)
                msg.set_body(GLib.Variant('(s)', (layout,)))
                msg.set_flags(Gio.DBusMessageFlags.NO_REPLY_EXPECTED)
                bus.send_message(msg, Gio.DBusSendMessageFlags.NONE)
                return True
            except Exception:
                log.exception('D-Bus')
                return False
        try:
            r = subprocess.run(['gdbus', 'call', '--session', '--dest', args[0],
                                '--object-path', args[1], '--method',
                                f'{args[2]}.{args[3]}', layout],
                               capture_output=True, text=True, timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return r.returncode == 0 and 'true' in r.stdout

    def switch_hotkey(self):
        if not self.switch_keys:
            return False
        for kc in self.switch_keys:
            self.fake(kc, True)
        for kc in reversed(self.switch_keys):
            self.fake(kc, False)
        xlib.XFlush(self.dpy)
        return True

    def ext_watch(self):
        """Фоновый поток: раз в минуту проверяет, отвечает ли расширение GNOME.
        Проверка может ждать занятую оболочку, поэтому не на пути исправления."""
        while True:
            time.sleep(60)
            self.check_extension()

    def check_extension(self):
        was = self.ext_ok
        ok = False
        try:
            from gi.repository import Gio
            bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            bus.call_sync('org.gnome.Shell', '/com/github/murikbmx/Switcher',
                          'com.github.murikbmx.Switcher', 'Current',
                          None, None, 0, 2000, None)
            ok = True
        except Exception:
            try:
                ok = subprocess.run(
                    ['gdbus', 'call', '--session', '--dest', 'org.gnome.Shell',
                     '--object-path', '/com/github/murikbmx/Switcher', '--method',
                     'com.github.murikbmx.Switcher.Current'],
                    capture_output=True, timeout=2).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.ext_ok = ok
        if ok != was:
            log.info('расширение GNOME %s', 'доступно' if ok else 'недоступно по D-Bus')

    def lock_group(self, target):
        xlib.XkbLockGroup(self.dpy, XKB_USE_CORE_KBD, target)
        xlib.XSync(self.dpy, False)

    def set_group(self, target):
        if self.group() == target:
            return
        method = self.cfg['switch_method']
        if method in ('auto', 'dbus') and self.ext_ok:
            # Переключаем через GNOME и ждём, пока группа реально сменится:
            # прямой XkbLockGroup mutter сразу откатывает на свою раскладку.
            if self.switch_dbus(target) and self.wait_group(target, 1.5):
                return
            log.warning('GNOME не переключил раскладку за 1.5 с')
        if method in ('auto', 'hotkey', 'gnome') and self.switch_hotkey() \
                and self.wait_group(target):
            return
        log.warning('раскладка не переключилась через GNOME, переключаю через XKB '
                    '(индикатор GNOME может не совпадать)')
        self.lock_group(target)

    # ---------------- перенабор

    # Экран моделируется списком элементов Item: что стоит после начала tail.
    # Пока идёт наша вставка, пользователь может печатать дальше; XRecord
    # отдаёт его и наши события в том порядке, в каком их получило окно,
    # поэтому после вставки можно восстановить, что на экране на самом деле,
    # и допечатать разницу.

    def screen_items(self):
        items = []
        for e in self.tail:
            if e is SPACE:
                items.append(Item(KC_SPACE, False, None))
            else:
                items.extend(Item(kc, sh, e.group) for kc, sh in e.keys)
        return items

    def retype(self, start, target_group, reset_after=False):
        """Стереть tail[start:], переключить раскладку и набрать заново."""
        # Модификаторы, которые пользователь ещё держит, мешают вставке
        if self.mods - {KC_CAPS}:
            log.debug('модификатор зажат, пропускаю')
            return False
        items = self.screen_items()
        pos = sum(1 if e is SPACE else len(e.keys) for e in self.tail[:start])
        insert = [Item(it.kc, it.shift, None if it.kc == KC_SPACE else target_group)
                  for it in items[pos:]]
        t0 = time.monotonic()
        self.inject(items, len(items) - pos, insert, target_group, reset_after,
                    switch=True, attempt=0)
        t1 = time.monotonic()
        if self.ev_srv:
            now_srv = int(time.monotonic() * 1000) & 0xffffffff
            deliver = (now_srv - self.ev_srv) - (t1 - self.ev_got) * 1000
        else:
            deliver = float('nan')
        log.info('исправление: доставка %.0f, решение %.0f, вставка %.0f '
                 '(из них переключение %.0f) мс, символов %d',
                 deliver, (t0 - self.ev_got) * 1000, (t1 - t0) * 1000,
                 self.switch_ms, len(items) - pos)
        return True

    def inject(self, screen, n_delete, insert, group, reset_after, switch, attempt):
        """Стереть n_delete последних элементов screen и набрать insert.
        События пользователя, пришедшие до метки, разбираются в finish_window."""
        self.ignoring = True
        self.injected = []
        self.window = []
        self.fix = dict(screen=screen, n=n_delete, insert=insert, group=group,
                        reset_after=reset_after, attempt=attempt)
        for _ in range(n_delete):
            self.tap(KC_BACKSPACE)
        self.switch_ms = 0.0
        if switch:
            t = time.monotonic()
            self.set_group(group)
            self.switch_ms = (time.monotonic() - t) * 1000
        for it in insert:
            self.tap(it.kc, it.shift)
        self.tap(KC_MARKER)

    def finish_window(self):
        """Наша вставка дошла (пришла метка): сверяем экран с задуманным."""
        fix, window, ours = self.fix, self.window, self.injected
        self.fix = None
        screen, n, insert = fix['screen'], fix['n'], fix['insert']
        actual = list(screen)
        intended = screen[:len(screen) - n] + list(insert)
        next_ins = iter(insert)
        p = 0
        user_shift = False
        user_typed = False
        for etype, kc in window:
            if p < len(ours) and (etype, kc) == ours[p]:      # наше событие
                p += 1
                if etype == KEY_PRESS:
                    if kc == KC_BACKSPACE:
                        if actual:
                            actual.pop()
                    elif kc in PRINTABLE or kc == KC_SPACE:
                        actual.append(next(next_ins))
                continue
            # событие пользователя
            if kc in KC_SHIFT:
                user_shift = etype == KEY_PRESS
                continue
            if kc in MODIFIERS or kc == KC_MARKER or etype != KEY_PRESS:
                continue
            if kc in PRINTABLE or kc == KC_SPACE:
                it = Item(kc, user_shift if kc != KC_SPACE else False,
                          None if kc == KC_SPACE else fix['group'])
                actual.append(it)
                intended.append(it)
                user_typed = True
            elif kc == KC_BACKSPACE:
                if actual:
                    actual.pop()
                if intended:
                    intended.pop()
                user_typed = True
            else:
                # Enter, стрелки и т.п. посреди вставки — восстановить нельзя
                log.info('во время исправления нажата служебная клавиша, сброс')
                self.reset()
                return
        if [id(i) for i in actual] != [id(i) for i in intended]:
            k = 0
            while k < min(len(actual), len(intended)) and actual[k] is intended[k]:
                k += 1
            if fix['attempt'] >= 3:
                log.warning('не удалось догнать ввод, сброс')
                self.reset()
                return
            log.info('во время исправления был ввод, допечатываю (%d символов)',
                     len(intended) - k)
            redo = [Item(i.kc, i.shift, i.group if i.kc == KC_SPACE else fix['group'])
                    for i in intended[k:]]
            # подменяем элементы, чтобы следующая сверка шла по новым id
            intended = intended[:k] + redo
            self.inject(actual, len(actual) - k, redo, fix['group'],
                        fix['reset_after'], switch=False, attempt=fix['attempt'] + 1)
            return
        if fix['reset_after']:
            self.reset()
            return
        self.rebuild_tail(intended)
        if user_typed:
            self.last_fix = None
            self.pending.clear()

    def rebuild_tail(self, items):
        tail = []
        for it in items:
            if it.kc == KC_SPACE:
                tail.append(SPACE)
                continue
            if not tail or tail[-1] is SPACE:
                tail.append(Token(it.group if it.group is not None else self.group()))
            tail[-1].keys.append((it.kc, it.shift))
        self.tail = tail
        self.open = bool(tail) and tail[-1] is not SPACE

    # ---------------- обработка событий

    def reset(self):
        self.tail.clear()
        self.open = False
        self.pending.clear()
        self.last_fix = None

    def lang(self, group):
        return self.lang_of_group.get(group, 'ru' if group else 'en')

    def other_group(self, group):
        return self.groups['ru'] if self.lang(group) == 'en' else self.groups['en']

    def on_word_end(self):
        """Пробел нажат: tail[-2] — законченное слово, tail[-1] — пробел."""
        idx = len(self.tail) - 2
        tok = self.tail[idx]
        typed = self.lang(tok.group)
        verdict = self.engine.decide(tok.keys, typed, self.caps())
        if log.isEnabledFor(logging.DEBUG):
            log.debug('%r [%s] -> %s', interpret(tok.keys, typed), typed, verdict)
        if verdict == SHORT:
            self.pending.append(idx)
            return
        if verdict == KEEP or not self.enabled or self.excluded:
            self.pending.clear()
            return
        # SWITCH: заодно переводим предшествующие короткие слова той же раскладки
        start = idx
        for p in reversed(self.pending):
            if p == start - 2 and self.tail[p].group == tok.group:
                start = p
            else:
                break
        self.pending.clear()
        orig = tok.group
        if self.retype(start, self.other_group(orig)):
            self.last_fix = (start, orig)

    def on_pause(self, shift):
        if shift:
            self.enabled = not self.enabled
            log.info('автопереключение %s', 'включено' if self.enabled else 'выключено')
            if self.cfg['notify']:
                notify('Punto: ' + ('включён' if self.enabled else 'выключен'))
            return
        if self.last_fix is not None:
            start, orig = self.last_fix
            words = [interpret(e.keys, self.lang(orig)) for e in self.tail[start:]
                     if e is not SPACE]
            if self.retype(start, orig, reset_after=True):
                for w in words:
                    add_exception(w)
                    self.engine.exceptions.add(w.lower())
                log.info('отменено, добавлено в исключения')
            self.last_fix = None
            return
        # ручной перевод последнего слова (с хвостовыми пробелами)
        i = len(self.tail) - 1
        while i >= 0 and self.tail[i] is SPACE:
            i -= 1
        if i < 0:
            return
        tok = self.tail[i]
        if self.retype(i, self.other_group(tok.group)):
            self.pending.clear()

    def handle(self, etype, kc):
        if self.ignoring:
            self.window.append((etype, kc))
            if etype == KEY_RELEASE and kc == KC_MARKER:
                self.ignoring = False
                self.finish_window()
            return
        if etype == BUTTON_PRESS:
            self.reset()
            return
        if kc in MODIFIERS:
            if etype == KEY_PRESS:
                self.mods.add(kc)
            else:
                self.mods.discard(kc)
            return
        if kc == KC_PAUSE:
            if etype == KEY_RELEASE:       # на отпускании: grab уже снят
                self.on_pause(bool(self.mods & KC_SHIFT))
            return
        if etype != KEY_PRESS:
            return

        if self.mods & (KC_CTRL | KC_ALT | KC_SUPER):
            self.reset()
            return

        focus = self.focus_window()
        if focus != self.focus:
            self.focus = focus
            self.reset()
            excl = self.cfg['exclude_classes']
            self.excluded = bool(excl) and self.window_class(focus) in excl

        if kc in PRINTABLE:
            self.last_fix = None
            if not self.open:
                self.tail.append(Token(self.group()))
                self.open = True
            self.tail[-1].keys.append((kc, bool(self.mods & KC_SHIFT)))
        elif kc == KC_SPACE:
            if self.open:
                self.tail.append(SPACE)
                self.open = False
                self.on_word_end()
            elif self.tail:
                self.tail.append(SPACE)
                self.pending.clear()
        elif kc == KC_BACKSPACE:
            self.last_fix = None
            self.pending.clear()
            if not self.tail:
                return
            last = self.tail[-1]
            if last is SPACE:
                self.tail.pop()
                self.open = bool(self.tail) and self.tail[-1] is not SPACE
            else:
                last.keys.pop()
                if not last.keys:
                    self.tail.pop()
                    self.open = False
        else:
            self.reset()        # Enter, Tab, стрелки, Esc...
            return
        if len(self.tail) > 40:
            self.reset()

    # ---------------- потоки

    def worker(self):
        ev = ctypes.create_string_buffer(192)
        while True:
            etype, kc, srv, got = self.q.get()
            if etype is None:
                return
            self.ev_srv, self.ev_got = srv, got
            try:
                self.handle(etype, kc)
            except Exception:
                log.exception('ошибка обработки')
                self.reset()
                self.ignoring = False
            while xlib.XPending(self.dpy):       # события от захвата Pause
                xlib.XNextEvent(self.dpy, ev)

    def run(self):
        xlib.XSetErrorHandler(_ignore_errors)
        # Pause забираем себе, чтобы он не уходил в приложения
        xlib.XGrabKey(self.dpy, KC_PAUSE, 1 << 15, self.root, True, 1, 1)
        xlib.XSync(self.dpy, False)

        rng = xtst.XRecordAllocRange()
        rng.contents.device_events.first = KEY_PRESS
        rng.contents.device_events.last = BUTTON_PRESS
        clients = c_ulong(XRECORD_ALL_CLIENTS)
        ctx = xtst.XRecordCreateContext(self.rec_ctrl, 0, ctypes.byref(clients), 1,
                                        ctypes.byref(rng), 1)
        if not ctx:
            raise RuntimeError('XRecord недоступен')
        xlib.XSync(self.rec_ctrl, False)

        def callback(_closure, data):
            d = data.contents
            if d.category == XRECORD_FROM_SERVER and d.data_len:
                self.q.put((d.data[0] & 0x7f, d.data[1], d.server_time, time.monotonic()))
            xtst.XRecordFreeData(data)

        self._cb = RECORD_CB(callback)
        if self.cfg['switch_method'] in ('auto', 'dbus'):
            self.check_extension()
            threading.Thread(target=self.ext_watch, daemon=True).start()
        threading.Thread(target=self.worker, daemon=True).start()

        def stop(*_):
            xtst.XRecordDisableContext(self.rec_ctrl, ctx)
            xlib.XFlush(self.rec_ctrl)

        def toggle(*_):
            self.enabled = not self.enabled
            log.info('автопереключение %s', 'включено' if self.enabled else 'выключено')
            if self.cfg['notify']:
                notify('Punto: ' + ('включён' if self.enabled else 'выключен'))

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        signal.signal(signal.SIGUSR1, toggle)
        log.info('punto-linux запущен (Pause — отмена/перевод, Shift+Pause — вкл/выкл)')
        # XRecordEnableContext блокирует; сигналы обрабатываются между колбэками,
        # поэтому крутим его в отдельном потоке
        t = threading.Thread(target=xtst.XRecordEnableContext,
                             args=(self.rec_data, ctx, self._cb, None), daemon=True)
        t.start()
        while t.is_alive():
            t.join(0.5)
        self.q.put((None, None, 0, 0))


def build_engine(cfg):
    return Engine(Speller(), BigramModel(CACHE_FILE), load_exceptions(),
                  min_len=cfg['min_len'], heuristic_min_len=cfg['heuristic_min_len'],
                  margin=cfg['margin'])


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--debug', action='store_true',
                    help='печатать решения по словам (выводит набираемый текст!)')
    ap.add_argument('--check', nargs='+', metavar='WORD',
                    help='проверить слова, набранные в английской раскладке, и выйти')
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format='%(asctime)s %(message)s', datefmt='%H:%M:%S')
    cfg = load_config()
    engine = build_engine(cfg)
    if args.check:
        from engine import keys_for
        for w in args.check:
            keys = keys_for(w, 'en')
            v = engine.decide(keys, 'en')
            print(f'{w:15} -> {v:6} {interpret(keys, "ru") if v != KEEP else ""}')
        return
    if os.environ.get('XDG_SESSION_TYPE') == 'wayland':
        log.warning('сессия Wayland: перехват клавиатуры работать не будет')
    xlib.XInitThreads()
    Punto(cfg, engine).run()


if __name__ == '__main__':
    main()
