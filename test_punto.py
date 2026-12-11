"""Тест логики демона без X-сервера: эмулируем экран, раскладку и нажатия."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import punto  # noqa: E402
from engine import KEYMAP, BigramModel, Engine, Speller, keys_for  # noqa: E402
from punto import (BUTTON_PRESS, KC_BACKSPACE, KC_MARKER, KC_PAUSE, KC_SPACE,  # noqa: E402
                   KEY_PRESS, KEY_RELEASE, Punto)

SPELLER = Speller()
MODEL = BigramModel(os.path.expanduser('~/.cache/punto-linux/bigrams.json'))


class FakePunto(Punto):
    """Punto с подменённым X: tap() печатает в self.screen, вставка «эхом»
    возвращается в очередь событий, как это делает XRecord."""

    def __init__(self, group=0):
        self.cfg = dict(punto.DEFAULT_CONFIG, notify=False)
        self.engine = Engine(SPELLER, MODEL, set(), margin=1.2)
        self.groups = self.cfg['groups']
        self.lang_of_group = {g: lang for lang, g in self.groups.items()}
        self.enabled = True
        self.mods, self.tail, self.pending = set(), [], []
        self.open, self.last_fix, self.ignoring = False, None, False
        self.focus, self.excluded = 1, False
        self.screen = ''
        self.cur_group = group
        self.echo = []
        self.ev_srv, self.ev_got = 0, 0.0

    def group(self):
        return self.cur_group

    def caps(self):
        return False

    def focus_window(self):
        return 1

    def set_group(self, g):
        self.cur_group = g

    def _type(self, kc, shift):
        if kc == KC_BACKSPACE:
            self.screen = self.screen[:-1]
        elif kc == KC_SPACE:
            self.screen += ' '
        elif kc in KEYMAP:
            base = 0 if self.cur_group == 0 else 2
            self.screen += KEYMAP[kc][base + (1 if shift else 0)]

    def tap(self, kc, shift=False):
        self._type(kc, shift)
        self.echo += [(KEY_PRESS, kc), (KEY_RELEASE, kc)]

    def press(self, kc, shift=False):
        """Реальное нажатие пользователя."""
        if shift:
            self.handle(KEY_PRESS, 50)
        self._type(kc, shift)
        self.handle(KEY_PRESS, kc)
        self.handle(KEY_RELEASE, kc)
        if shift:
            self.handle(KEY_RELEASE, 50)
        while self.echo:                       # эхо нашей вставки
            self.handle(*self.echo.pop(0))

    def type_text(self, text, lang='en'):
        for ch in text:
            if ch == ' ':
                self.press(KC_SPACE)
            else:
                kc, shift = keys_for(ch, lang)[0]
                self.press(kc, shift)

    def pause(self):
        self.handle(KEY_PRESS, KC_PAUSE)
        self.handle(KEY_RELEASE, KC_PAUSE)
        while self.echo:
            self.handle(*self.echo.pop(0))


class TestPunto(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(punto, 'EXCEPTIONS_FILE', os.path.join(self.tmp.name, 'exc'))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_switch_en_to_ru(self):
        p = FakePunto(group=0)
        p.type_text('ghbdtn rfr ltkf ')
        self.assertEqual(p.screen, 'привет как дела ')
        self.assertEqual(p.cur_group, 1)

    def test_switch_ru_to_en(self):
        p = FakePunto(group=1)
        p.type_text('hello world ', lang='en')   # те же клавиши, но в ru-раскладке
        self.assertEqual(p.screen, 'hello world ')
        self.assertEqual(p.cur_group, 0)

    def test_english_untouched(self):
        p = FakePunto(group=0)
        p.type_text('this is a normal sentence ')
        self.assertEqual(p.screen, 'this is a normal sentence ')
        self.assertEqual(p.cur_group, 0)

    def test_short_words_follow_next(self):
        p = FakePunto(group=0)
        p.type_text('z gjqle ')
        self.assertEqual(p.screen, 'я пойду ')
        p = FakePunto(group=0)
        p.type_text('d yfi ljv ')
        self.assertEqual(p.screen, 'в наш дом ')

    def test_capitalized(self):
        p = FakePunto(group=0)
        p.type_text('Ghbdtn ')
        self.assertEqual(p.screen, 'Привет ')

    def test_backspace_inside_word(self):
        p = FakePunto(group=0)
        p.type_text('ghbx')
        p.press(KC_BACKSPACE)
        p.type_text('dtn ')
        self.assertEqual(p.screen, 'привет ')

    def test_undo_adds_exception(self):
        p = FakePunto(group=0)
        p.type_text('ckjdj ')
        self.assertEqual(p.screen, 'слово ')
        p.pause()
        self.assertEqual(p.screen, 'ckjdj ')
        self.assertEqual(p.cur_group, 0)
        self.assertIn('ckjdj', p.engine.exceptions)
        p.type_text('ckjdj ')
        self.assertEqual(p.screen, 'ckjdj ckjdj ')

    def test_manual_convert(self):
        p = FakePunto(group=0)
        p.type_text('qwerty')                      # не трогается автоматически
        p.pause()
        self.assertEqual(p.screen, 'йцукен')
        self.assertEqual(p.cur_group, 1)

    def test_click_resets(self):
        p = FakePunto(group=0)
        p.type_text('ghb')
        p.handle(BUTTON_PRESS, 1)
        p.type_text('dtn ')
        self.assertEqual(p.screen, 'ghbdtn ')      # слово разорвано кликом

    def test_disabled(self):
        p = FakePunto(group=0)
        p.enabled = False
        p.type_text('ghbdtn ')
        self.assertEqual(p.screen, 'ghbdtn ')

    def test_ignores_own_echo(self):
        p = FakePunto(group=0)
        p.type_text('ghbdtn ')
        self.assertFalse(p.ignoring)
        self.assertEqual(p.echo, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
