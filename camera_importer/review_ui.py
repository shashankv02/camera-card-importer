"""GTK photo review: sharpness screening, saved decisions, and explicit user-initiated deletion."""
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .review import ReviewStore, grouped, review_directory, scan, scan_active
from .review_state import ReviewState, next_visible_key
from .progress import Progress

Gtk = Gio = GLib = GdkPixbuf = None


def _import_gtk():
    """Import GTK bindings once; sets the program name before GTK initialises."""
    global Gtk, Gio, GLib, GdkPixbuf
    if Gtk is not None:
        return
    import gi
    # WM_CLASS (used by the dock and tooltips) is snapshotted when GTK is first
    # imported, so the program name must be set before that import.
    gi.require_version('GLib', '2.0')
    from gi.repository import GLib as _GLib
    _GLib.set_prgname('camera-card-importer')
    gi.require_version('Gtk', '3.0')
    from gi.repository import Gtk as _Gtk, Gio as _Gio, GdkPixbuf as _Pixbuf
    _GLib.set_application_name('Camera Card Importer')
    Gtk, Gio, GLib, GdkPixbuf = _Gtk, _Gio, _GLib, _Pixbuf

class ReviewWindow:
    PAGE = 75
    def __init__(self, app, config):
        self.app = app
        self.config = config
        self.store = ReviewStore(review_directory(config))
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.cancel = threading.Event()
        self.scanning = False
        self.closed = False
        self.latest = None
        self.external_scan = False
        self.groups = []
        self.selected = None
        self.page = 0
        self.state = ReviewState()
        self.suppress = False
        self.window = Gtk.ApplicationWindow(application=app, title='Photo Review — Camera Card Importer')
        self.window.set_default_size(1120, 760)
        self.window.set_border_width(16)
        self.window.connect('delete-event', self.close)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.window.add(outer)
        tools = Gtk.Box(spacing=10)
        self.scan_button = Gtk.Button(label='Scan archive')
        self.scan_button.connect('clicked', self.start_scan)
        self.cancel_button = Gtk.Button(label='Stop scan')
        self.cancel_button.set_sensitive(False)
        self.cancel_button.connect('clicked', lambda *_: self.cancel.set())
        self.filter = Gtk.ComboBoxText()
        for label in ('Candidates', 'All photos', 'Flagged', 'Scan errors'):
            self.filter.append_text(label)
        self.filter.set_active(0)
        self.threshold = Gtk.SpinButton.new_with_range(0, 10000, 10)
        self.threshold.set_value(self.store.threshold())
        for widget in (self.scan_button, self.cancel_button, self.filter,
                       Gtk.Label(label='Flag scores below:'), self.threshold):
            tools.pack_start(widget, False, False, 0)
        self.tick_all = Gtk.Button(label='Tick visible')
        self.tick_all.connect('clicked', self.toggle_all_visible)
        self.tick_all.set_tooltip_text('Tick or untick every photo on the current page')
        tools.pack_start(self.tick_all, False, False, 0)
        outer.pack_start(tools, False, False, 0)
        self.progress = Gtk.ProgressBar(show_text=True)
        self.progress.set_text('Ready — scan new or changed photos')
        outer.pack_start(self.progress, False, False, 0)
        self.summary = Gtk.Label(xalign=0)
        outer.pack_start(self.summary, False, False, 0)
        pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.pack_start(pane, True, True, 0)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.model = Gtk.ListStore(GdkPixbuf.Pixbuf, str, bool, str, str, str, str)
        self.tree = Gtk.TreeView(model=self.model)
        check = Gtk.CellRendererToggle()
        check.connect('toggled', self.toggled)
        check_col = Gtk.TreeViewColumn('', check, active=2)
        # A click on the column title toggles every row, like a select-all checkbox.
        check_col.set_clickable(True)
        check_col.connect('clicked', self.header_clicked)
        self.tree.append_column(check_col)
        self.tree.append_column(Gtk.TreeViewColumn('', Gtk.CellRendererPixbuf(), pixbuf=0))
        for index, title in ((3, 'Photo / pair'), (4, 'Score'), (5, 'Decision')):
            cell = Gtk.CellRendererText()
            if index == 1:
                cell.set_property('ellipsize', 3)
                cell.set_property('width-chars', 22)
            self.tree.append_column(Gtk.TreeViewColumn(title, cell, text=index))
        self.tree.get_selection().connect('changed', self.selection_changed)
        scroll = Gtk.ScrolledWindow();scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree);left.pack_start(scroll, True, True, 0)
        self.adjustment = scroll.get_vadjustment()
        pages = Gtk.Box(spacing=8)
        self.prev = Gtk.Button(label='Previous');self.prev.connect('clicked', lambda *_: self.change_page(-1))
        self.next = Gtk.Button(label='Next');self.next.connect('clicked', lambda *_: self.change_page(1))
        self.page_label = Gtk.Label()
        for widget in (self.prev, self.page_label, self.next):pages.pack_start(widget, False, False, 0)
        left.pack_end(pages, False, False, 0)
        pane.pack1(left, resize=False, shrink=False)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right.set_border_width(10)
        self.members = Gtk.ComboBoxText();self.members.connect('changed', self.show_member)
        right.pack_start(self.members, False, False, 0)
        self.picture = Gtk.Image()
        right.pack_start(self.picture, True, True, 0)
        self.details = Gtk.Label(xalign=0, wrap=True, selectable=True)
        right.pack_start(self.details, False, False, 0)
        actions = Gtk.Box(spacing=8)
        self.action_buttons = []
        for title, decision in (('Keep photo', 'keep'), ('Delete files…', 'delete')):
            button = Gtk.Button(label=title)
            button.connect('clicked', lambda widget, value=decision: self.decide(value))
            actions.pack_start(button, False, False, 0); self.action_buttons.append(button)
        self.open_button = Gtk.Button(label='Open original')
        self.open_button.connect('clicked', self.open_original)
        actions.pack_start(self.open_button, False, False, 0)
        right.pack_end(actions, False, False, 0)
        pane.pack2(right, resize=True, shrink=True)
        pane.set_position(470)
        self.filter.connect('changed', self.filters_changed)
        self.threshold.connect('value-changed', self.filters_changed)
        GLib.timeout_add(250, self.tick)
        self.reload()
        self.window.show_all()

    def close(self, *_):
        self.closed = True
        self.cancel.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.app.quit()
        return False

    def filters_changed(self, *_):
        self.state.clear()
        self.page = 0
        self.store.threshold(self.threshold.get_value())
        self.reload()

    def change_page(self, direction):
        self.page += direction;self.reload()

    def visible_keys(self):
        """Keys of every row on the current page."""
        keys = set()
        it = self.model.get_iter_first()
        while it is not None:
            key = self.model[it][6]
            if key:
                keys.add(key)
            it = self.model.iter_next(it)
        return keys

    def set_visible_checked(self, keys):
        """Tick rows without rebuilding the list, so scroll position is kept."""
        self.suppress = True
        # Clear any existing ticks by walking the model, not via TreeRowReference.
        it = self.model.get_iter_first()
        while it is not None:
            self.model[it][2] = False
            it = self.model.iter_next(it)
        self.state.clear()
        self.state.ticked |= set(keys)
        for key in keys:
            path = self.key_path(key)
            if path:
                self.model[path][2] = True
        self.suppress = False

    def key_path(self, key):
        it = self.model.get_iter_first()
        while it is not None:
            if self.model[it][6] == key:
                return self.model.get_path(it)
            it = self.model.iter_next(it)
        return None

    def _first_visible_path(self):
        """Path of the top visible row, or None. Used to anchor scroll position."""
        try:
            first, _last = self.tree.get_visible_range()
        except Exception:
            return None
        return first

    def _restore_scroll(self, anchor_path, value, attempts=6):
        # model.clear() collapses the adjustment asynchronously and GTK may
        # re-layout after our first restore, so re-assert over several frames.
        # Two anchors: the pixel offset, and the top visible row (robust when
        # the row count changes, e.g. after Keep/Delete removes rows).
        if self.closed or not hasattr(self, 'adjustment'):
            return False
        current = self.adjustment.get_value()
        if abs(current - value) > 0.5:
            self.adjustment.set_value(value)
            while Gtk.events_pending():
                Gtk.main_iteration()
        if anchor_path is not None:
            try:
                top = self.tree.get_visible_range()[0]
            except Exception:
                top = None
            if top is not None and anchor_path.get_indices() and top.get_indices()[0] != anchor_path.get_indices()[0]:
                self.tree.scroll_to_cell(anchor_path, None, False, 0.0, 0.0)
        if attempts > 1:
            GLib.timeout_add(16, lambda: self._restore_scroll(anchor_path, value, attempts - 1))
        return False

    def _restore_selection(self, anchor_path, attempts=6):
        # Selecting a path can scroll the tree; re-assert the scroll anchor
        # after the selection settles so the view does not jump to the top.
        if self.closed or not hasattr(self, 'adjustment'):
            return False
        if anchor_path is not None:
            try:
                top = self.tree.get_visible_range()[0]
            except Exception:
                top = None
            if top is not None and anchor_path.get_indices() and top.get_indices()[0] != anchor_path.get_indices()[0]:
                self.tree.scroll_to_cell(anchor_path, None, False, 0.0, 0.0)
        if attempts > 1:
            GLib.timeout_add(16, lambda: self._restore_selection(anchor_path, attempts - 1))
        return False

    def reload(self, select_key=None):
        # Rows whose files were removed outside the app (or by Delete) must not linger.
        self.store.drop_missing(self.config.destination)
        mode = ('candidates', 'all', 'flagged', 'errors')[self.filter.get_active()]
        rows = self.store.rows()
        self.groups = grouped(rows, self.threshold.get_value(), mode)
        pages = max(1, (len(self.groups)+self.PAGE-1)//self.PAGE)
        self.page = max(0, min(self.page, pages-1))
        # Keep the scroll position across the list rebuild, anchored to the top
        # visible row so it survives row removal (Keep/Delete) as well as the
        # asynchronous adjustment collapse from model.clear().
        scroll_value = self.adjustment.get_value() if hasattr(self, 'adjustment') else 0.0
        anchor_path = self._first_visible_path()
        self.suppress = True
        self.state.clear()
        self.model.clear(); self.selected = None; self.picture.clear()
        self.details.set_text('Select a photo to review its score and preview.')
        for group in self.groups[self.page*self.PAGE:(self.page+1)*self.PAGE]:
            member = group['members'][0];pixbuf = None
            if member['thumbnail']:
                try:pixbuf=GdkPixbuf.Pixbuf.new_from_file_at_scale(str(self.store.root/member['thumbnail']),80,60,True)
                except GLib.Error:pass
            name = Path(group['key']).name
            if len(group['members']) > 1:name += f" ({len(group['members'])} files)"
            # Show the date folder too, since the archive groups by capture date.
            folder = Path(group['key']).parent.name
            if folder and folder != name:name = f"{folder}/{name}"
            row = [pixbuf,name,False,'—' if group['score'] is None else f"{group['score']:.1f}",group['decision'],'',group['key']]
            path = self.model.append(row)
            if group['key'] in self.state.ticked:
                row[2] = True
        self.suppress = False
        errors = sum(bool(row['error']) for row in rows)
        self.summary.set_text(f'{len(rows)} files indexed • {len(self.groups)} matching photos/pairs • {errors} scan errors')
        self.page_label.set_text(f'Page {self.page+1} of {pages}')
        self.prev.set_sensitive(self.page > 0);self.next.set_sensitive(self.page+1 < pages)
        for button in self.action_buttons + [self.open_button]:button.set_sensitive(False)
        target = None
        if select_key:
            target = self.key_path(select_key)
        if target is None and len(self.model):
            target = anchor_path if anchor_path is not None else Gtk.TreePath.new_first()
        if target is not None:
            self.tree.get_selection().select_path(target)
            # Selecting can scroll the view; re-assert the anchor afterwards.
            GLib.idle_add(self._restore_selection, anchor_path)
        # Restore the scroll position the user had before the rebuild, on every
        # path: model.clear() collapses the adjustment asynchronously, so the
        # restore is re-asserted over a few frames.
        GLib.idle_add(self._restore_scroll, anchor_path, scroll_value)
        if target is None:
            self.members.remove_all()
            self.details.set_text('No matching photos. Scan the archive, change the filter, or adjust the threshold.')

    def selection_changed(self, selection):
        model, it = selection.get_selected()
        if it is None:return
        key = model[it][6]
        self.selected = next((g for g in self.groups if g['key'] == key), None)
        if self.selected is None:return
        self.members.remove_all()
        for member in self.selected['members']:self.members.append_text(Path(member['path']).name)
        self.members.set_active(0)
        for button in self.action_buttons + [self.open_button]:button.set_sensitive(True)

    def show_member(self, *_):
        if not self.selected or self.members.get_active() < 0:return
        member = self.selected['members'][self.members.get_active()]
        self.picture.clear()
        if member['thumbnail']:
            try:
                pixbuf=GdkPixbuf.Pixbuf.new_from_file_at_scale(str(self.store.root/member['thumbnail']),590,470,True)
                self.picture.set_from_pixbuf(pixbuf)
            except GLib.Error:pass
        score = 'unavailable' if member['score'] is None else f"{member['score']:.2f}"
        suffix = '\n'+member['error'] if member['error'] else ''
        self.details.set_text(f"{member['path']}\nSharpness score: {score} • {member['decision']}{suffix}")

    def toggled(self, cell, path):
        # The GI override may hand us a string path; model indexing needs a TreePath.
        path = Gtk.TreePath(path) if not isinstance(path, Gtk.TreePath) else path
        key = self.model[path][6]
        self.state.toggle(key)
        self.model[path][2] = key in self.state.ticked

    def header_clicked(self, column):
        self.toggle_all_visible()

    def toggle_all_visible(self, *_):
        """Tick every row on the page, or untick them all if they are already ticked."""
        keys = self.visible_keys()
        self.state.set_visible(keys, [g['key'] for g in self.groups])
        # Pass a copy: set_visible_checked clears state.ticked in place.
        self.set_visible_checked(set(self.state.ticked))

    def decide(self, decision):
        # Ticked rows win when present; otherwise act on the selected photo.
        keys = self.state.anchor_keys(self.selected['key'] if self.selected else None)
        if not keys:return
        paths = [m['path'] for g in self.groups if g['key'] in keys for m in g['members']]
        if decision == 'delete':
            self.delete_files(paths)
            return
        if decision == 'removed':
            if self.state.ticked:
                self.state.clear()
                self.page = 0
                self.reload()
            elif self.selected:
                self.store.decide([m['path'] for m in self.selected['members']], 'removed')
                key = self.selected['key']
                self.state.clear()
                self.reload(select_key=next_visible_key([g['key'] for g in self.groups], key))
            return
        self.store.decide(paths, decision)
        # Remember where the user was acting so the list can keep their position.
        anchor = self.selected['key'] if self.selected else next(iter(keys))
        self.state.clear()
        self.reload(select_key=next_visible_key([g['key'] for g in self.groups], anchor))

    def delete_files(self, paths):
        """Delete the chosen photos from the archive: Trash by default, permanently when confirmed."""
        root = self.config.destination.resolve()
        targets = []
        for rel in paths:
            path = (root/rel).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                self.details.set_text(f'Skipping missing or out-of-archive file: {rel}')
                continue
            targets.append(path)
        if not targets:
            return
        self.store.threshold(self.threshold.get_value())
        message = (f'Delete {len(targets)} file(s) from the archive?\n\n'
                   '"Move to Trash" is recoverable; "Delete permanently" is not.')
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True,
                                   message_type=Gtk.MessageType.QUESTION,
                                   buttons=Gtk.ButtonsType.NONE, text=message)
        dialog.add_button('Close', Gtk.ResponseType.CANCEL)
        dialog.add_button('Delete permanently', Gtk.ResponseType.NO)
        dialog.add_button('Move to Trash', Gtk.ResponseType.OK)
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.CANCEL:
            return
        permanent = response == Gtk.ResponseType.NO
        failed = []
        for path in targets:
            try:
                if permanent:
                    path.unlink()
                else:
                    Gio.File.new_for_path(str(path)).trash()
            except GLib.Error as error:
                failed.append(f'{path.name}: {error.message}')
            except OSError as error:
                failed.append(f'{path.name}: {error}')
        # Deleted files leave the index via drop_missing() on the next reload.
        self.state.clear()
        self.page = 0
        self.reload()
        if failed:
            self.details.set_text('Some files could not be deleted:\n' + '\n'.join(failed[:10]))
        else:
            self.progress.set_text('Delete permanently' if permanent else 'Moved to Trash')

    def open_original(self, *_):
        if not self.selected or self.members.get_active() < 0:return
        member=self.selected['members'][self.members.get_active()]
        path=(self.config.destination/member['path']).resolve()
        if not path.is_relative_to(self.config.destination.resolve()):return
        try:Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except GLib.Error as error:self.details.set_text(str(error))

    def start_scan(self, *_):
        if self.scanning:return
        self.scanning=True;self.cancel.clear();self.scan_button.set_sensitive(False);self.cancel_button.set_sensitive(True)
        self.progress.set_text('Checking archive…')
        def work():
            error=None;result=None
            try:result=scan(self.config,self.store,self.cancel,lambda data:setattr(self,'latest',data))
            except Exception as exc:error=str(exc)
            GLib.idle_add(self.scan_done,result,error)
        self.pool.submit(work)

    def tick(self):
        if self.closed:return False
        external = not self.scanning and scan_active(self.store)
        if self.external_scan and not external:
            self.reload()
            self.progress.set_text('Scan complete — saved results loaded')
        self.external_scan = external
        self.scan_button.set_sensitive(not self.scanning and not external)
        data=Progress.read(self.store.root/'scan-status.json') if external else self.latest
        if data and (self.scanning or external):
            self.progress.set_fraction(data['processed']/max(1,data['total']))
            self.progress.set_text(f"{data['processed']}/{data['total']} • {data['analyzed']} analyzed • {data['cached']} cached")
        return True

    def scan_done(self,result,error):
        self.scanning=False
        if self.closed:return False
        self.scan_button.set_sensitive(True);self.cancel_button.set_sensitive(False)
        if error:self.progress.set_text('Scan failed: '+error)
        else:
            self.progress.set_fraction(result['processed']/max(1,result['total']))
            self.progress.set_text(f"{result['state'].capitalize()} • {result['analyzed']} analyzed • {result['cached']} cached • {result['errors']} errors")
        self.reload()
        return False



def run_review_app(config):
    _import_gtk()
    app = Gtk.Application(application_id='io.github.camera_card_importer.PhotoReview',
                          flags=Gio.ApplicationFlags.FLAGS_NONE)
    holder = []
    def activate(application):
        if holder:
            holder[0].window.present()
        else:
            holder.append(ReviewWindow(application, config))
    app.connect('activate', activate)
    return app.run([])


run_review = run_review_app
