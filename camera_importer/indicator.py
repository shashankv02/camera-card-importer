"""Optional GTK/AppIndicator desktop frontend. The worker remains independent."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .importer import Config
from .progress import Progress, presentation, status_path

SERVICE = 'camera-card-importer.service'
TIMER = 'camera-card-importer.timer'
STAGING_TIMER = 'camera-staging-import.timer'


def control(action):
    commands = {
        'import': [['start', '--no-block', SERVICE]],
        'pause': [['disable', '--now', TIMER], ['stop', SERVICE]],
        'resume': [['enable', '--now', TIMER], ['start', '--no-block', SERVICE]],
    }
    if action not in commands:
        raise ValueError('Unknown control action')
    for command in commands[action]:
        subprocess.run(['systemctl', '--user', *command], check=True,
                       capture_output=True, text=True, timeout=30)


def unit_states():
    states = []
    for unit in (SERVICE, TIMER, STAGING_TIMER):
        result = subprocess.run(['systemctl', '--user', 'show', unit, '--property=ActiveState', '--value'],
                                check=True, capture_output=True, text=True, timeout=5)
        states.append(result.stdout.strip())
    # The indicator watches the card feed, but the staging timer drives the
    # iPhone/MacBook inbox; treat either feed being live as 'active'.
    return (states[0] in {'active', 'activating'}
            or states[2] in {'active', 'activating'}), states[1] == 'active'


def run_indicator(config, config_path):
    # Ubuntu can supply this tiny binding locally when its shared library is installed.
    local = Path.home()/'.local/share/camera-card-importer/typelibs'
    if local.is_dir():
        os.environ['GI_TYPELIB_PATH'] = str(local) + (':' + os.environ['GI_TYPELIB_PATH'] if os.environ.get('GI_TYPELIB_PATH') else '')
    try:
        import gi
        # WM_CLASS (used by the dock and tooltips) is snapshotted when GTK is first
        # imported, so the program name must be set before that import.
        gi.require_version('GLib', '2.0')
        from gi.repository import GLib
        GLib.set_prgname('camera-card-importer')
        gi.require_version('Gtk', '3.0')
        try:
            gi.require_version('AyatanaAppIndicator3', '0.1')
            from gi.repository import AyatanaAppIndicator3 as AppIndicator
        except ValueError:
            gi.require_version('AppIndicator3', '0.1')
            from gi.repository import AppIndicator3 as AppIndicator
        from gi.repository import Gtk, Gio
    except (ImportError, ValueError) as error:
        raise RuntimeError('Indicator needs python3-gi, gir1.2-gtk-3.0 and '
                           'gir1.2-ayatanaappindicator3-0.1. Use a venv with --system-site-packages.') from error

    GLib.set_application_name('Camera Card Importer')
    try:
        Gtk.Window.set_default_icon_name('camera-app')
    except Exception:
        pass

    # A bundled icon keeps the top-bar entry recognisable on any theme.
    icon_file = Path(__file__).parent/'data'/'camera-card-importer.svg'
    icon = str(icon_file) if icon_file.is_file() else 'camera-app-symbolic'

    class Indicator:
        def __init__(self, app):
            self.app = app
            self.path = status_path(config)
            # The staging importer (iPhone/MacBook SMB drops) uses its own config
            # and therefore its own status file; watch both sources.
            staging_config_path = config_path.resolve().parent / 'iphone-staging.json'
            self.staging_path = status_path(Config.load(staging_config_path)) \
                if staging_config_path.is_file() else None
            self.pool = ThreadPoolExecutor(max_workers=2)
            self.busy = False
            self.querying = False
            self.active = False
            self.automatic = True
            self.seen_finished = Progress.read(self.path).get('finished_at')
            self.indicator = AppIndicator.Indicator.new(
                'camera-card-importer', icon, AppIndicator.IndicatorCategory.HARDWARE)
            self.indicator.set_title('Camera Card Importer')
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.menu = Gtk.Menu()
            self.title = self.item('Waiting for card')
            self.detail = self.item('')
            self.phase = self.item('')
            self.menu.append(Gtk.SeparatorMenuItem())
            self.item('Show progress…', self.show_window)
            self.import_item = self.item('Import now', lambda *_: self.command('import'))
            self.pause_item = self.item('Pause imports', lambda *_: self.command('pause' if self.automatic else 'resume'))
            self.item('Open archive', self.open_archive)
            self.item('Photo Review…', self.open_review)
            self.menu.append(Gtk.SeparatorMenuItem())
            self.item('Hide indicator', lambda *_: app.quit())
            self.menu.show_all()
            self.indicator.set_menu(self.menu)
            self.window = Gtk.ApplicationWindow(application=app, title='Camera Card Importer')
            self.window.set_default_size(460, 230)
            self.window.set_border_width(20)
            self.window.connect('delete-event', self.hide_window)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self.window.add(box)
            self.heading = Gtk.Label(xalign=0)
            self.file_label = Gtk.Label(xalign=0, wrap=True, selectable=True)
            self.phase_label = Gtk.Label(xalign=0)
            self.bar = Gtk.ProgressBar(show_text=True)
            for widget in (self.heading, self.bar, self.file_label, self.phase_label):
                box.pack_start(widget, False, False, 0)
            controls = Gtk.Box(spacing=8)
            self.run_button = Gtk.Button(label='Import now')
            self.run_button.connect('clicked', lambda *_: self.command('import'))
            self.pause_button = Gtk.Button(label='Pause imports')
            self.pause_button.connect('clicked', lambda *_: self.command('pause' if self.automatic else 'resume'))
            open_button = Gtk.Button(label='Open archive')
            open_button.connect('clicked', self.open_archive)
            for button in (self.run_button, self.pause_button, open_button):
                controls.pack_start(button, False, False, 0)
            box.pack_end(controls, False, False, 0)
            GLib.timeout_add_seconds(1, self.refresh)
            GLib.timeout_add_seconds(3, self.query_units)
            self.query_units()
            self.refresh()
            app.hold()

        def item(self, label, callback=None):
            item = Gtk.MenuItem(label=label)
            if callback:
                item.connect('activate', callback)
            else:
                item.set_sensitive(False)
            self.menu.append(item)
            return item

        def hide_window(self, *_):
            self.window.hide()
            return True

        def show_window(self, *_):
            self.window.show_all()
            self.window.present()

        def open_review(self, *_):
            subprocess.Popen([sys.executable, '-m', 'camera_importer', 'review',
                              '--config', str(config_path.resolve())])

        def open_archive(self, *_):
            destination = config.destination if config.destination.exists() else config.destination.parent
            try:
                Gio.AppInfo.launch_default_for_uri(destination.as_uri(), None)
            except GLib.Error as error:
                self.notify('Could not open archive', str(error))

        def notify(self, title, body):
            notification = Gio.Notification.new(title)
            notification.set_body(body)
            try:
                notification.set_icon(Gio.Icon.new_for_string('camera-app-symbolic'))
            except Exception:
                pass
            notification.set_default_action('app.show-progress')
            self.app.send_notification('import-status', notification)

        def command(self, action):
            if self.busy:
                return
            self.busy = True
            self.refresh()
            def work():
                error = None
                try:
                    control(action)
                    if action == 'pause':
                        Progress(self.path).update(state='paused', phase='', current_file='')
                except (OSError, subprocess.SubprocessError) as exc:
                    error = str(exc)
                GLib.idle_add(self.command_done, error)
            self.pool.submit(work)

        def command_done(self, error):
            self.busy = False
            if error:
                self.notify('Import control failed', error)
            self.query_units()
            self.refresh()
            return False

        def query_units(self):
            if self.querying:
                return True
            self.querying = True
            def work():
                try:
                    result = unit_states()
                except (OSError, subprocess.SubprocessError):
                    result = None
                GLib.idle_add(self.units_done, result)
            self.pool.submit(work)
            return True

        def units_done(self, result):
            self.querying = False
            if result is not None:
                self.active, self.automatic = result
            self.refresh()
            return False

        def refresh(self):
            data = Progress.read(self.path)
            staging = Progress.read(self.staging_path) if self.staging_path else {}
            # Show the busiest import: prefer the card feed, but surface the
            # staging feed while it is actively running.
            if staging.get('state') in {'running', 'scanning'}:
                data = staging
            view = presentation(data, self.active, not self.automatic)
            self.indicator.set_label(view['label'], '100%')
            self.title.set_label(view['title'])
            self.detail.set_label(view['detail'][:90])
            self.phase.set_label(data.get('phase', '') or ('Automatic checks on' if self.automatic else 'Automatic checks off'))
            self.heading.set_text(view['title'])
            self.file_label.set_text(view['detail'])
            self.phase_label.set_text(self.phase.get_label())
            self.bar.set_fraction(view['fraction'])
            self.bar.set_text(f"{int(view['fraction']*100)}% of photos processed" if view['total'] else 'Waiting')
            pause_label = 'Pause imports' if self.automatic else 'Resume automatic imports'
            self.pause_item.set_label(pause_label)
            self.pause_button.set_label(pause_label)
            for item in (self.import_item, self.run_button):
                item.set_sensitive(not self.busy and not self.active)
            for item in (self.pause_item, self.pause_button):
                item.set_sensitive(not self.busy)
            finished = data.get('finished_at')
            if finished and finished != self.seen_finished:
                self.seen_finished = finished
                if data.get('state') in {'complete', 'review', 'error'}:
                    self.notify(view['title'], view['detail'])
            return True

    app = Gtk.Application(application_id='io.github.camera_card_importer.Indicator',
                          flags=Gio.ApplicationFlags.FLAGS_NONE)
    holder = []
    def activate(application):
        if holder:
            holder[0].show_window()
        else:
            holder.append(Indicator(application))
    action = Gio.SimpleAction.new('show-progress', None)
    action.connect('activate', lambda *_: holder and holder[0].show_window())
    app.add_action(action)
    app.connect('activate', activate)
    try:
        return app.run([])
    finally:
        if holder:
            holder[0].pool.shutdown(wait=False, cancel_futures=True)
