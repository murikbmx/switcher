"""Логика распознавания: в какой раскладке на самом деле набрано слово.

Работает с X11-кодами клавиш (keycode), поэтому не зависит от текущей
раскладки: одни и те же нажатия интерпретируются как en (QWERTY) и ru (ЙЦУКЕН).
"""
import ctypes
import json
import math
import os
import re
from collections import Counter

# ---------------------------------------------------------------- раскладки

def _row(start, en_lo, en_up, ru_lo, ru_up):
    out = {}
    for i, chars in enumerate(zip(en_lo, en_up, ru_lo, ru_up)):
        out[start + i] = chars
    return out

# keycode -> (en, EN, ru, RU)
KEYMAP = {}
KEYMAP.update(_row(10, '1234567890-=', '!@#$%^&*()_+', '1234567890-=', '!"№;%:?*()_+'))
KEYMAP.update(_row(24, 'qwertyuiop[]', 'QWERTYUIOP{}', 'йцукенгшщзхъ', 'ЙЦУКЕНГШЩЗХЪ'))
KEYMAP.update(_row(38, "asdfghjkl;'", 'ASDFGHJKL:"', 'фывапролджэ', 'ФЫВАПРОЛДЖЭ'))
KEYMAP.update(_row(49, '`', '~', 'ё', 'Ё'))
KEYMAP.update(_row(51, '\\', '|', '\\', '/'))
KEYMAP.update(_row(52, 'zxcvbnm,./', 'ZXCVBNM<>?', 'ячсмитьбю.', 'ЯЧСМИТЬБЮ,'))

DIGIT_KEYS = set(range(10, 22))
PRINTABLE = set(KEYMAP)
LANGS = ('en', 'ru')
OTHER = {'en': 'ru', 'ru': 'en'}

_REV = {}
for _kc, (_el, _eu, _rl, _ru) in KEYMAP.items():
    _REV.setdefault(('en', _el), (_kc, False)); _REV.setdefault(('en', _eu), (_kc, True))
    _REV.setdefault(('ru', _rl), (_kc, False)); _REV.setdefault(('ru', _ru), (_kc, True))


def interpret(keys, lang, caps=False):
    """keys: список (keycode, shift) -> строка в раскладке lang."""
    base = 0 if lang == 'en' else 2
    out = []
    for kc, shift in keys:
        lo, up = KEYMAP[kc][base], KEYMAP[kc][base + 1]
        upper = shift
        if caps and lo.isalpha():
            upper = not upper
        out.append(up if upper else lo)
    return ''.join(out)


def keys_for(text, lang):
    """Обратное преобразование (для тестов): строка -> нажатия."""
    return [_REV[(lang, ch)] for ch in text]


def split_core(s):
    """'«(слово),' -> ('(', 'слово', '),')"""
    i, j = 0, len(s)
    while i < j and not s[i].isalpha():
        i += 1
    while j > i and not s[j - 1].isalpha():
        j -= 1
    return s[:i], s[i:j], s[j:]


_INNER_OK = {'en': re.compile(r"^[a-zA-Z]+(?:['-][a-zA-Z]+)*$"),
             'ru': re.compile(r'^[а-яёА-ЯЁ]+(?:-[а-яёА-ЯЁ]+)*$')}


def clean_word(word, lang):
    return bool(_INNER_OK[lang].match(word))


# ---------------------------------------------------------------- словари

class Speller:
    """Проверка слов через libenchant (hunspell-словари системы)."""

    def __init__(self, tags=None):
        tags = tags or {'en': 'en_US', 'ru': 'ru_RU'}
        lib = ctypes.CDLL('libenchant-2.so.2')
        lib.enchant_broker_init.restype = ctypes.c_void_p
        lib.enchant_broker_request_dict.restype = ctypes.c_void_p
        lib.enchant_broker_request_dict.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        lib.enchant_dict_check.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ssize_t]
        self._lib = lib
        self._broker = lib.enchant_broker_init()
        self._dicts = {}
        for lang, tag in tags.items():
            d = lib.enchant_broker_request_dict(self._broker, tag.encode())
            if not d:
                raise RuntimeError(f'нет словаря {tag} (пакет hunspell-{tag[:2]})')
            self._dicts[lang] = d

    def _check(self, lang, word):
        b = word.encode()
        return self._lib.enchant_dict_check(self._dicts[lang], b, len(b)) == 0

    def valid(self, word, lang):
        if not word:
            return False
        return any(self._check(lang, w) for w in {word, word.lower(), word.capitalize()})


# ------------------------------------------------- модель буквосочетаний

DIC_FILES = {'en': '/usr/share/hunspell/en_US.dic', 'ru': '/usr/share/hunspell/ru_RU.dic'}
ALPHABET = {'en': 'abcdefghijklmnopqrstuvwxyz', 'ru': 'абвгдеёжзийклмнопрстуфхцчшщъыьэюя'}


class BigramModel:
    """Насколько строка похожа на слово языка: средний log P(буква | предыдущая).

    Нужна для слов, которых нет в словаре (имена, сленг, опечатки)."""

    def __init__(self, cache_path):
        self.lp = {}
        if os.path.exists(cache_path):
            with open(cache_path) as f:
                self.lp = json.load(f)
        else:
            for lang in LANGS:
                self.lp[lang] = self._train(lang)
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, 'w') as f:
                json.dump(self.lp, f)

    @staticmethod
    def _train(lang):
        alpha = set(ALPHABET[lang])
        counts = Counter()
        with open(DIC_FILES[lang], encoding='utf-8', errors='ignore') as f:
            next(f)
            for line in f:
                w = line.split('/', 1)[0].strip().lower()
                if len(w) < 2 or not set(w) <= alpha:
                    continue
                w = '^' + w + '$'
                for a, b in zip(w, w[1:]):
                    counts[a + b] += 1
        symbols = ['^', '$'] + list(alpha)
        firsts = Counter()
        for bg, n in counts.items():
            firsts[bg[0]] += n
        lp = {}
        k = 0.1
        v = len(symbols)
        for a in symbols:
            tot = firsts[a] + k * v
            for b in symbols:
                lp[a + b] = math.log((counts[a + b] + k) / tot)
        return lp

    def score(self, word, lang):
        w = '^' + word.lower() + '$'
        table = self.lp[lang]
        vals = [table.get(a + b, -12.0) for a, b in zip(w, w[1:])]
        return sum(vals) / len(vals)


# ------------------------------------------------------------- решение

KEEP, SWITCH, SHORT = 'keep', 'switch', 'short'


class Engine:
    def __init__(self, speller, model, exceptions=None, min_len=3,
                 heuristic_min_len=5, margin=1.0):
        self.sp = speller
        self.model = model
        self.exceptions = exceptions if exceptions is not None else set()
        self.min_len = min_len
        self.heuristic_min_len = heuristic_min_len
        self.margin = margin

    def decide(self, keys, typed, caps=False):
        """Что делать со словом, набранным в раскладке typed.

        KEEP   — оставить;
        SWITCH — перенабрать в другой раскладке;
        SHORT  — короткое слово, которое в другой раскладке осмысленно:
                 решится по следующему слову."""
        other = OTHER[typed]
        if not keys or any(kc in DIGIT_KEYS for kc, _ in keys):
            return KEEP
        t = interpret(keys, typed, caps)
        o = interpret(keys, other, caps)
        if t.lower() in self.exceptions or o.lower() in self.exceptions:
            return KEEP
        _, ct, _ = split_core(t)
        po, co, so = split_core(o)
        if not co or not clean_word(co, other):
            return KEEP
        # аббревиатуры капсом не трогаем
        if ct and ct.isupper() and len(ct) <= 4:
            return KEEP
        vt = bool(ct) and clean_word(ct, typed) and self.sp.valid(ct, typed)
        vo = self.sp.valid(co, other)
        if len(co) < self.min_len:
            return SHORT if (vo and not (po or so)) else KEEP
        if vt:
            return KEEP
        if vo:
            return SWITCH
        # оба варианта не в словаре: сравниваем похожесть на язык
        if len(co) >= self.heuristic_min_len:
            st = self.model.score(ct, typed) if ct and clean_word(ct, typed) else -12.0
            so_ = self.model.score(co, other)
            if so_ - st >= self.margin:
                return SWITCH
        return KEEP
