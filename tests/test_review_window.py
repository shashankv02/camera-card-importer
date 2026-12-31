"""Window-level regression tests for the review window's interactive behaviour.

These drive the real ReviewWindow (no GTK main loop needed for the pure-logic
paths) to catch wiring bugs that pure ReviewState tests cannot see — for
example the tick-all set being cleared in place. Skipped when GTK bindings
are unavailable (e.g. CI without python3-gi).
"""
import tempfile
import unittest
from pathlib import Path

try:
    import gi
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk  # noqa: E402
    HAVE_GTK = True
except (ImportError, ValueError):
    HAVE_GTK = False

if HAVE_GTK:
    # One registered GApplication per process: registering several in a single
    # test run collides on the D-Bus object path and aborts.
    _shared_app = Gtk.Application(application_id='test.photo.review.shared', flags=0)
    try:
        _shared_app.register(None)
    except Exception:
        pass

from camera_importer.importer import Config  # noqa: E402
from camera_importer import review_ui  # noqa: E402
from camera_importer.review import ReviewStore, scan  # noqa: E402

@unittest.skipUnless(HAVE_GTK, 'GTK bindings (python3-gi) not available')
class ReviewWindowTests(unittest.TestCase):
    def setUp(self):
        review_ui._import_gtk()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / 'archive'
        self.archive.mkdir()
        self.config = Config('TEST', self.archive, reserve_bytes=0)
        self.app = _shared_app
        self.window = review_ui.ReviewWindow(self.app, self.config)

    def tearDown(self):
        self.window.pool.shutdown(wait=False, cancel_futures=True)

    def seed(self, count=5):
        """Populate the store and reload the window list."""
        from PIL import Image
        import random
        rng = random.Random(42)
        import numpy as np
        for i in range(count):
            # Nearly-uniform images score near zero on the Laplacian-variance
            # sharpness metric, so they pass the Candidates filter (score <
            # threshold) at any reasonable threshold.
            rng = np.random.default_rng(42 + i)
            arr = np.full((96, 96, 3), 128, dtype=np.uint8)
            arr[rng.integers(0, 96, 4), rng.integers(0, 96, 4)] = 0
            img = Image.fromarray(arr, 'RGB')
            exif = Image.Exif()
            exif[34665] = {36867: '2024:01:%02d 10:00:00' % (i + 1)}
            img.save(self.archive / f'DSC{i:04d}.JPG', exif=exif)
        scan(self.config, self.window.store)
        # The window opens on the Candidates filter (score < threshold) and
        # reload() reads the threshold from the spin button, which is capped at
        # 10000. Raise the button past every seeded photo's sharpness score so
        # all rows are visible.
        self.window.threshold.set_value(10000)
        self.window.reload()

    def ticked_count(self):
        n = 0
        it = self.window.model.get_iter_first()
        while it is not None:
            if self.window.model[it][2]:
                n += 1
            it = self.window.model.iter_next(it)
        return n

    def test_individual_checkbox_toggles_state(self):
        self.seed(3)
        cell = self.window.tree.get_column(0).get_cells()[0]
        cell.emit('toggled', '0')
        self.assertEqual(self.ticked_count(), 1)
        self.assertEqual(len(self.window.state.ticked), 1)
        cell.emit('toggled', '0')
        self.assertEqual(self.ticked_count(), 0)

    def test_tick_all_button_ticks_then_unticks(self):
        self.seed(5)
        self.window.toggle_all_visible()
        self.assertEqual(self.ticked_count(), 5)
        self.assertEqual(len(self.window.state.ticked), 5)
        self.window.toggle_all_visible()
        self.assertEqual(self.ticked_count(), 0)
        self.assertEqual(len(self.window.state.ticked), 0)

    def test_tick_all_button_via_button_click(self):
        self.seed(5)
        button = next(b for b in self._all_buttons() if b.get_label() == 'Tick visible')
        button.emit('clicked')
        self.assertEqual(self.ticked_count(), 5)
        button.emit('clicked')
        self.assertEqual(self.ticked_count(), 0)

    def test_header_column_click_toggles_all(self):
        self.seed(5)
        self.window.tree.get_column(0).emit('clicked')
        self.assertEqual(self.ticked_count(), 5)
        self.window.tree.get_column(0).emit('clicked')
        self.assertEqual(self.ticked_count(), 0)

    def _all_buttons(self):
        out = []
        def walk(widget):
            if isinstance(widget, Gtk.Button):
                out.append(widget)
            if hasattr(widget, 'get_children'):
                for child in widget.get_children():
                    walk(child)
        walk(self.window.window)
        return out

    def test_keep_button_removes_row_and_keeps_position(self):
        self.seed(10)
        self.window.tree.get_selection().select_path(Gtk.TreePath.new_from_string('3'))
        while Gtk.events_pending():
            Gtk.main_iteration()
        keep = next(b for b in self._all_buttons() if b.get_label() == 'Keep photo')
        keep.emit('clicked')
        while Gtk.events_pending():
            Gtk.main_iteration()
        # The kept row leaves the Candidates filter; selection stays at the same index.
        model, it = self.window.tree.get_selection().get_selected()
        self.assertIsNotNone(it)
        self.assertEqual(model.get_path(it).get_indices()[0], 3)

    def test_scroll_position_survives_keep_and_delete(self):
        # Regression guard: the list must not jump to the top when rows are removed.
        self.seed(40)
        adjustment = self.window.adjustment
        adjustment.set_value(200)
        while Gtk.events_pending():
            Gtk.main_iteration()
        if adjustment.get_value() == 0:
            self.skipTest('list too short to scroll in headless GTK')

        keep = next(b for b in self._all_buttons() if b.get_label() == 'Keep photo')
        keep.emit('clicked')
        for _ in range(10):
            while Gtk.events_pending():
                Gtk.main_iteration()
        self.assertGreaterEqual(adjustment.get_value(), 100,
                                'scroll jumped to top after Keep photo')

        # Delete path: tick a row, delete it, scroll must survive the rebuild.
        adjustment.set_value(200)
        self.window.toggle_all_visible()
        self.window.state.clear()
        cell = self.window.tree.get_column(0).get_cells()[0]
        cell.emit('toggled', '5')
        while Gtk.events_pending():
            Gtk.main_iteration()
        # Invoke the delete decision without the confirmation dialog by calling
        # the store directly, then reload — this is what the button triggers.
        key = self.window.model[Gtk.TreePath.from_string('5')][6]
        member_paths = [m['path'] for g in self.window.groups if g['key'] == key
                        for m in g['members']]
        self.window.store.decide(member_paths, 'removed')
        self.window.reload()
        for _ in range(10):
            while Gtk.events_pending():
                Gtk.main_iteration()
        self.assertGreaterEqual(adjustment.get_value(), 100,
                                'scroll jumped to top after delete')

    def test_filter_change_clears_ticks(self):
        self.seed(5)
        self.window.toggle_all_visible()
        self.assertEqual(len(self.window.state.ticked), 5)
        self.window.filters_changed()
        self.assertEqual(len(self.window.state.ticked), 0)


if __name__ == '__main__':
    unittest.main()