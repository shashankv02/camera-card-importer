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
        self.app = Gtk.Application(application_id='test.photo.review', flags=0)
        self.app.connect('startup', lambda app: None)
        self.app.emit('startup')
        self.window = review_ui.ReviewWindow(self.app, self.config)

    def tearDown(self):
        self.window.pool.shutdown(wait=False, cancel_futures=True)

    def seed(self, count=5):
        """Populate the store and reload the window list."""
        from PIL import Image
        for i in range(count):
            img = Image.new('RGB', (8, 8), 'white')
            exif = Image.Exif()
            exif[34665] = {36867: '2024:01:%02d 10:00:00' % (i + 1)}
            img.save(self.archive / f'DSC{i:04d}.JPG', exif=exif)
        scan(self.config, self.window.store)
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

    def test_filter_change_clears_ticks(self):
        self.seed(5)
        self.window.toggle_all_visible()
        self.assertEqual(len(self.window.state.ticked), 5)
        self.window.filters_changed()
        self.assertEqual(len(self.window.state.ticked), 0)


if __name__ == '__main__':
    unittest.main()