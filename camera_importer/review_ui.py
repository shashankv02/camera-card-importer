"""GTK photo review: scores and reversible labels only, never photo mutations."""
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .review import ReviewStore, grouped, review_directory, scan, scan_active
from .progress import Progress


def run_review(config):
    try:
        import gi
        gi.require_version('Gtk', '3.0')
        from gi.repository import Gtk, Gio, GLib, GdkPixbuf
    except (ImportError, ValueError) as error:
        raise RuntimeError('Photo Review needs Ubuntu GTK bindings and a --system-site-packages environment') from error

    class ReviewWindow:
        PAGE = 75
        def __init__(self, app):
            self.app = app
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
            self.window = Gtk.ApplicationWindow(application=app, title='Photo Review — Camera Card Importer')
            self.window.set_default_size(1120, 760)
            self.window.set_border_width(16)
            self.window.connect('delete-event', self.close)
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            self.window.add(outer)
            note = Gtk.Label(label='Review only • Photos stay untouched. Keep and Flag save labels, not file changes.', xalign=0)
            outer.pack_start(note, False, False, 0)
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
            outer.pack_start(tools, False, False, 0)
            self.progress = Gtk.ProgressBar(show_text=True)
            self.progress.set_text('Ready — scan new or changed photos')
            outer.pack_start(self.progress, False, False, 0)
            self.summary = Gtk.Label(xalign=0)
            outer.pack_start(self.summary, False, False, 0)
            pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            outer.pack_start(pane, True, True, 0)
            left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.model = Gtk.ListStore(GdkPixbuf.Pixbuf, str, str, str, str)
            self.tree = Gtk.TreeView(model=self.model)
            self.tree.append_column(Gtk.TreeViewColumn('', Gtk.CellRendererPixbuf(), pixbuf=0))
            for index, title in ((1, 'Photo / pair'), (2, 'Score'), (3, 'Decision')):
                cell = Gtk.CellRendererText()
                if index == 1:
                    cell.set_property('ellipsize', 3)
                    cell.set_property('width-chars', 22)
                self.tree.append_column(Gtk.TreeViewColumn(title, cell, text=index))
            self.tree.get_selection().connect('changed', self.selection_changed)
            scroll = Gtk.ScrolledWindow();scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            scroll.add(self.tree);left.pack_start(scroll, True, True, 0)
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
            for title, decision in (('Mark keep', 'keep'), ('Flag for review', 'flagged'), ('Reset decision', 'unreviewed')):
                button = Gtk.Button(label=title)
                button.connect('clicked', lambda widget, value=decision: self.decide(value))
                actions.pack_start(button, False, False, 0);self.action_buttons.append(button)
            self.open_button = Gtk.Button(label='Open original')
            self.open_button.connect('clicked', self.open_original)
            actions.pack_start(self.open_button, False, False, 0)
            right.pack_end(actions, False, False, 0)
            pane.pack2(right, resize=True, shrink=True)
            pane.set_position(470)
            outer.pack_end(Gtk.Label(label='Lower scores mean less edge detail, not proof of a bad photo. Intentional blur and smooth scenes need judgment.', xalign=0, wrap=True), False, False, 0)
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
            self.page = 0
            self.store.threshold(self.threshold.get_value())
            self.reload()

        def change_page(self, direction):
            self.page += direction;self.reload()

        def reload(self):
            mode = ('candidates', 'all', 'flagged', 'errors')[self.filter.get_active()]
            rows = self.store.rows()
            self.groups = grouped(rows, self.threshold.get_value(), mode)
            pages = max(1, (len(self.groups)+self.PAGE-1)//self.PAGE)
            self.page = max(0, min(self.page, pages-1))
            self.model.clear();self.selected = None;self.picture.clear();self.details.set_text('Select a photo to review its score and preview.')
            for group in self.groups[self.page*self.PAGE:(self.page+1)*self.PAGE]:
                member = group['members'][0];pixbuf = None
                if member['thumbnail']:
                    try:pixbuf=GdkPixbuf.Pixbuf.new_from_file_at_scale(str(self.store.root/member['thumbnail']),80,60,True)
                    except GLib.Error:pass
                name = Path(group['key']).name
                if len(group['members']) > 1:name += f" ({len(group['members'])} files)"
                self.model.append([pixbuf,name,'—' if group['score'] is None else f"{group['score']:.1f}",group['decision'],group['key']])
            errors = sum(bool(row['error']) for row in rows)
            self.summary.set_text(f'{len(rows)} files indexed • {len(self.groups)} matching photos/pairs • {errors} scan errors')
            self.page_label.set_text(f'Page {self.page+1} of {pages}')
            self.prev.set_sensitive(self.page > 0);self.next.set_sensitive(self.page+1 < pages)
            for button in self.action_buttons + [self.open_button]:button.set_sensitive(False)
            if len(self.model):self.tree.get_selection().select_path(Gtk.TreePath.new_first())
            else:
                self.members.remove_all()
                self.details.set_text('No matching photos. Scan the archive, change the filter, or adjust the threshold.')

        def selection_changed(self, selection):
            model, it = selection.get_selected()
            if it is None:return
            key = model[it][4]
            self.selected = next(g for g in self.groups if g['key'] == key)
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
            self.details.set_text(f"{member['path']}\nSharpness score: {score} • {member['decision']}\nLabels apply to all files in this RAW/JPEG pair.{suffix}")

        def decide(self, decision):
            if self.selected:
                self.store.decide([m['path'] for m in self.selected['members']], decision)
                self.reload()

        def open_original(self, *_):
            if not self.selected or self.members.get_active() < 0:return
            member=self.selected['members'][self.members.get_active()]
            path=(config.destination/member['path']).resolve()
            if not path.is_relative_to(config.destination.resolve()):return
            try:Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
            except GLib.Error as error:self.details.set_text(str(error))

        def start_scan(self, *_):
            if self.scanning:return
            self.scanning=True;self.cancel.clear();self.scan_button.set_sensitive(False);self.cancel_button.set_sensitive(True)
            self.progress.set_text('Checking archive…')
            def work():
                error=None;result=None
                try:result=scan(config,self.store,self.cancel,lambda data:setattr(self,'latest',data))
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

    app=Gtk.Application(application_id='io.github.camera_card_importer.PhotoReview',flags=Gio.ApplicationFlags.FLAGS_NONE)
    holder=[]
    def activate(application):
        if holder:holder[0].window.present()
        else:holder.append(ReviewWindow(application))
    app.connect('activate',activate)
    return app.run([])
