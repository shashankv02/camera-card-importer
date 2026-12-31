"""Regression tests for the review window's selection and position logic.

These cover the behaviour that repeatedly regressed in review_ui: checkbox
ticking and Keep-photo position retention. They run without GTK.
"""
import unittest

from camera_importer.review_state import ReviewState, next_visible_key


class ReviewStateTests(unittest.TestCase):
    def test_toggle_adds_and_removes(self):
        state = ReviewState()
        state.toggle('a'); state.toggle('b')
        self.assertEqual(state.ticked, {'a', 'b'})
        state.toggle('a')
        self.assertEqual(state.ticked, {'b'})

    def test_set_visible_ticks_then_unticks(self):
        state = ReviewState()
        state.set_visible({'a', 'b'}, ['a', 'b', 'c'])
        self.assertEqual(state.ticked, {'a', 'b'})
        # Ticking all visible again unticks them (toggle-all behaviour).
        state.set_visible({'a', 'b'}, ['a', 'b', 'c'])
        self.assertEqual(state.ticked, set())

    def test_set_visible_preserves_offpage_ticks(self):
        state = ReviewState()
        state.ticked.add('offpage')
        state.set_visible({'a'}, ['a', 'b'])
        self.assertEqual(state.ticked, {'offpage', 'a'})

    def test_anchor_keys_prefers_ticked_then_selected(self):
        state = ReviewState()
        # With nothing ticked, the selected photo is the anchor.
        self.assertEqual(state.anchor_keys('sel'), {'sel'})
        self.assertEqual(state.anchor_keys(None), set())
        state.ticked.add('a')
        # Ticked rows win over the selection.
        self.assertEqual(state.anchor_keys('sel'), {'a'})
        state.clear()
        self.assertEqual(state.anchor_keys('sel'), {'sel'})

    def test_clear(self):
        state = ReviewState()
        state.ticked.add('a')
        state.clear()
        self.assertEqual(state.ticked, set())


class NextVisibleKeyTests(unittest.TestCase):
    def test_returns_replacement_row(self):
        keys = ['a', 'b', 'c']
        # Acting on 'a' should land on 'b', the row that took its place.
        self.assertEqual(next_visible_key(keys, 'a'), 'b')

    def test_last_row_falls_back_to_first(self):
        keys = ['a', 'b', 'c']
        self.assertIsNone(next_visible_key(keys, 'c'))

    def test_missing_key_falls_back_to_first(self):
        self.assertEqual(next_visible_key(['a', 'b'], 'zzz'), 'a')

    def test_empty_list(self):
        self.assertIsNone(next_visible_key([], 'anything'))

    def test_position_is_stable_across_repeated_keeps(self):
        # The regression: clicking Keep photo repeatedly must not jump to the top.
        keys = ['a', 'b', 'c', 'd', 'e']
        current = 'c'
        seen = []
        for _ in range(3):
            seen.append(current)
            nxt = next_visible_key(keys, current)
            if nxt is None:
                break
            current = nxt
        self.assertEqual(seen, ['c', 'd', 'e'])


if __name__ == '__main__':
    unittest.main()