"""Atomic local progress snapshots shared by the worker and optional indicator."""
import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path


def status_path(config):
    base = Path(os.environ.get('XDG_STATE_HOME', str(Path.home()/'.local/state')))
    key = hashlib.sha256(str(config.destination.resolve()).encode()).hexdigest()[:16]
    return base/'camera-card-importer'/key/'status.json'


class Progress:
    def __init__(self, path=None):
        self.path = path
        self.data = self.read(path) if path else {}

    @staticmethod
    def read(path):
        try:
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, AttributeError):
            return {}

    def update(self, **changes):
        self.data.update(changes)
        self.data['updated_at'] = dt.datetime.now(dt.timezone.utc).isoformat()
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(prefix='.status-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(self.data, stream)
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def finish(self, state='complete', **changes):
        self.update(state=state, finished_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                    current_file='', phase='', **changes)


def presentation(data, active=True, paused=False):
    """Pure view model, also usable without GTK."""
    state = data.get('state', 'waiting')
    total = max(0, data.get('total', 0))
    done = max(0, data.get('done', 0))
    skipped = max(0, data.get('skipped', 0))
    fraction = min(1.0, (done + skipped)/total) if total else 0.0
    if state in {'running', 'scanning'} and not active:
        state = 'interrupted'
    if paused and not active:
        state = 'paused'
    labels = {'waiting':'Waiting for card', 'up-to-date':'No photos to import', 'scanning':'Checking card',
              'complete':'Import complete', 'review':'Files need review',
              'error':'Import failed', 'paused':'Imports paused', 'interrupted':'Import interrupted'}
    if state == 'running':
        label = f'{int(fraction*100)}%'
        title = f'{done} of {total} photos verified'
    else:
        label = {'paused':'Paused', 'error':'Error', 'review':'Review', 'scanning':'Checking',
                 'interrupted':'Stopped'}.get(state, '')
        title = labels.get(state, 'Ready')
    detail = data.get('error') or data.get('current_file') or (
        f'Last pass: {done} verified, {skipped} left for review' if total else 'Insert your configured camera card')
    if state == 'up-to-date':
        detail = 'The card is mounted; there are no supported photos to import'
    return {'state':state, 'label':label, 'title':title, 'detail':detail,
            'fraction':fraction, 'total':total}
