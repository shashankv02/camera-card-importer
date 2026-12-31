"""Command-line entry point; preview is the default."""
import argparse
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

from .importer import (Config, capture_date, durable_directory, find_card, photos,
                       record, source_directory, transfer)

DEFAULT_CONFIG = Path.home() / ".config/camera-card-importer/config.json"


def import_card(config: Config, execute: bool) -> int:
    card = find_card(config.card_uuid)
    if card is None:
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
        print(f"Importing {len(paths)} photos into {config.destination}", flush=True)
        done = skipped = 0
        for path in paths:
            try:
                day = capture_date(path)
            except Exception as error:
                skipped += 1
                record(config.destination, {"action": "skipped", "source": str(path),
                                            "reason": str(error)})
                print(f"LEFT ON CARD: {path}: {error}", flush=True)
                continue
            try:
                target = transfer(path, day, config)
            except Exception as error:
                record(config.destination, {"action": "error", "source": str(path),
                                            "reason": str(error)})
                raise
            done += 1
            print(f"[{done}/{len(paths)}] Verified: {target}", flush=True)
        print(f"Complete: {done} verified, {skipped} left for review.", flush=True)
        return 2 if skipped else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Verified camera-card imports for Linux")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Preview, or explicitly execute an import")
    run.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    run.add_argument("--execute", action="store_true", help="Copy and optionally remove originals per config")
    install = commands.add_parser("install-service", help="Install a systemd user timer")
    install.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    install.add_argument("--interval", type=int, default=30, help="Seconds between card checks (minimum 10)")
    install.add_argument("--enable", action="store_true", help="Enable and start automatic imports now")
    args = parser.parse_args(argv)
    try:
        config = Config.load(args.config)
        if args.command == "run":
            return import_card(config, args.execute)
        from .service import install_service
        install_service(args.config, args.interval, args.enable)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Error: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
