"""Command-line entry point; preview is the default."""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import signal
from pathlib import Path

from .importer import (Config, capture_date, digest, durable_directory, find_card, photos,
                       record, source_directory, transfer)

from .progress import Progress, status_path

DEFAULT_CONFIG = Path.home() / ".config/camera-card-importer/config.json"


def import_card(config: Config, execute: bool, progress=None) -> int:
    progress = progress or Progress()
    if config.source_path:
        # Folder-source mode: no card scan; the source directory is explicit.
        card = Path(config.source_path).expanduser()
        if not card.is_dir():
            if execute:
                progress.update(state='waiting', current_file='', phase='', error='')
            print(f"Source directory is not present; nothing to import: {card}", flush=True)
            return 0
    else:
        card = find_card(config.card_uuid)
        if card is None:
            if execute:
                progress.update(state='waiting', current_file='', phase='', error='')
            print("Configured card is not mounted; nothing to import.", flush=True)
            return 0
    source = source_directory(card, config)
    if not execute:
        dates = {}
        skipped = []
        for path in photos(source, config.extensions):
            try:
                day = capture_date(path).isoformat()
                dates[day] = dates.get(day, 0) + 1
            except Exception as error:
                skipped.append({"file": str(path), "reason": str(error)})
        print(json.dumps({"source": str(source), "destination": str(config.destination),
                          "remove_originals": config.remove_originals,
                          "photos_by_date": dates, "skipped": skipped}, indent=2))
        return 2 if skipped else 0
    durable_directory(config.destination)
    fd = os.open(config.destination / ".import.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("An import into this destination is already running.", flush=True)
            return 0
        paths = list(photos(source, config.extensions))
        if not paths:
            if progress.data.get('state') not in {'complete', 'review'}:
                progress.update(state='up-to-date', total=0, done=0, skipped=0, current_file='', phase='', error='')
            return 0
        manifest = None
        if config.track_imports:
            from .manifest import ImportManifest
            manifest = ImportManifest(status_path(config).parent / 'import-manifest.sqlite3')
            manifest.forget_missing(source)
        pending = []
        for path in paths:
            if manifest is not None:
                try:
                    info = path.lstat()
                except OSError:
                    # Vanished between listing and inspection (e.g. an SMB drop
                    # that was already consumed); nothing to import for it.
                    continue
                if manifest.seen(path, info.st_size, info.st_mtime_ns, digest(path)):
                    continue
            pending.append(path)
        progress.update(state='running', total=len(pending), done=0, skipped=0,
                        current_file='', phase='Starting', error='', pid=os.getpid())
        print(f"Importing {len(pending)} photos into {config.destination}", flush=True)
        done = skipped = 0
        for path in pending:
            progress.update(current_file=path.name, phase='Reading capture date')
            try:
                day = capture_date(path)
            except Exception as error:
                skipped += 1
                progress.update(skipped=skipped)
                record(config.destination, {"action": "skipped", "source": str(path),
                                            "reason": str(error)})
                print(f"LEFT ON CARD: {path}: {error}", flush=True)
                continue
            try:
                target = transfer(path, day, config, progress=lambda phase: progress.update(phase=phase))
            except FileNotFoundError:
                # The source vanished mid-import (e.g. an SMB drop consumed by
                # another process); record it and keep going rather than abort.
                skipped += 1
                progress.update(skipped=skipped)
                record(config.destination, {"action": "skipped", "source": str(path),
                                            "reason": "source vanished during import"})
                print(f"LEFT ON CARD: {path}: source vanished during import", flush=True)
                continue
            except Exception as error:
                record(config.destination, {"action": "error", "source": str(path),
                                            "reason": str(error)})
                raise
            if manifest is not None:
                info = path.lstat()
                manifest.record(path, info.st_size, info.st_mtime_ns, digest(path), str(target))
            done += 1
            progress.update(done=done)
            print(f"[{done}/{len(pending)}] Verified: {target}", flush=True)
        progress.finish('review' if skipped else 'complete')
        print(f"Complete: {done} verified, {skipped} left for review.", flush=True)
        return 2 if skipped else 0


def main(argv=None) -> int:
    # A `python -m` process is named __main__ by GTK, which leaks into WM_CLASS,
    # the dock, and tooltips. The GUI entry points set the program name through
    # GLib once their bindings are imported; nothing to do for headless commands.
    parser = argparse.ArgumentParser(description="Verified camera-card imports for Linux")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Preview, or explicitly execute an import")
    run.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    run.add_argument("--execute", action="store_true", help="Copy and optionally remove originals per config")
    backup = commands.add_parser("backup", help="Mirror the archive to the configured USB backup drive")
    backup.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    install = commands.add_parser("install-service", help="Install a systemd user timer")
    install.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    install.add_argument("--interval", type=int, default=30, help="Seconds between card checks (minimum 10)")
    install.add_argument("--enable", action="store_true", help="Enable and start automatic imports now")
    indicator = commands.add_parser("indicator", help="Show desktop progress and controls")
    indicator.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    install.add_argument("--indicator", action="store_true", help="Install the desktop indicator too")
    review = commands.add_parser("review", help="Open the read-only photo review window")
    review.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    scan_parser = commands.add_parser("review-scan", help="Score new or changed archive photos without altering them")
    scan_parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    args = parser.parse_args(argv)
    progress = None
    try:
        config = Config.load(args.config)
        if args.command == "run":
            if args.execute:
                progress = Progress(status_path(config))
                def interrupted(signum, frame):
                    raise KeyboardInterrupt
                signal.signal(signal.SIGTERM, interrupted)
            return import_card(config, args.execute, progress)
        if args.command == "backup":
            # Standalone USB backup; scheduled by its own timer, never part of
            # an import, so a full or interrupted drive cannot stall importing.
            from .backup import backup_archive, find_backup_mount
            mount = find_backup_mount(config.backup_uuid or "")
            if mount is None:
                print("Backup drive is not mounted; nothing to back up.", flush=True)
                return 0
            outcome = backup_archive(config.destination, mount)
            record(config.destination, {"action": "usb-backup", **outcome})
            print(f"USB backup: {outcome['state']}"
                  + (f" ({outcome.get('reason', '')})" if outcome.get('reason') else ""),
                  flush=True)
            # A skipped backup (drive absent/full) is expected, not a failure;
            # only a genuine rsync error should exit non-zero.
            return 0 if outcome['state'] in {'complete', 'skipped'} else 2
        if args.command == "review":
            from .review_ui import run_review
            return run_review(config)
        if args.command == "review-scan":
            import threading
            from .review import scan
            cancel = threading.Event()
            signal.signal(signal.SIGTERM, lambda *_: cancel.set())
            signal.signal(signal.SIGINT, lambda *_: cancel.set())
            result = scan(config, cancel=cancel)
            print(json.dumps(result, indent=2))
            return 130 if result['state'] == 'cancelled' else (2 if result['errors'] else 0)
        if args.command == "indicator":
            from .indicator import run_indicator
            return run_indicator(config, args.config)
        from .service import install_service
        install_service(args.config, args.interval, args.enable)
        if args.indicator:
            from .service import install_indicator
            install_indicator(args.config, args.enable)
        return 0
    except KeyboardInterrupt:
        if progress:
            progress.update(state='interrupted', phase='Stopped', current_file='')
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if progress:
            progress.finish('error', error=str(error))
        print(f"Error: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
