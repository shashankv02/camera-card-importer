"""User-level systemd setup; never requires root."""
import subprocess
import sys
from pathlib import Path


def quote(value: str) -> str:
    # systemd command arguments use their own quoting, not shell quoting.
    if any(char in value for char in "\n\r\0"):
        raise ValueError("Service paths cannot contain newlines or NUL")
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def unit_text(config: Path, interval: int, python: str | None = None):
    if interval < 10:
        raise ValueError("Timer interval must be at least 10 seconds")
    command = f"{quote(python or sys.executable)} -m camera_importer run --config {quote(str(config))} --execute"
    service = f"""[Unit]
Description=Verify and import camera-card photos

[Service]
Type=oneshot
ExecStart={command}
TimeoutStartSec=infinity
Nice=10
UMask=0077
"""
    timer = f"""[Unit]
Description=Check for the configured camera card

[Timer]
OnStartupSec={interval}s
OnUnitInactiveSec={interval}s
AccuracySec=1s
Unit=camera-card-importer.service

[Install]
WantedBy=timers.target
"""
    return service, timer


def install_service(config: Path, interval: int, enable: bool):
    service, timer = unit_text(config.resolve(strict=True), interval)
    units = Path.home() / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    (units / "camera-card-importer.service").write_text(service)
    (units / "camera-card-importer.timer").write_text(timer)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    if enable:
        subprocess.run(["systemctl", "--user", "enable", "--now", "camera-card-importer.timer"], check=True)
    print("User timer installed" + (" and enabled." if enable else "; not enabled by this command."))


def indicator_unit_text(config: Path, python: str | None = None):
    command = f'{quote(python or sys.executable)} -m camera_importer indicator --config {quote(str(config))}'
    return f'''[Unit]
Description=Camera importer desktop indicator
PartOf=graphical-session.target
After=graphical-session.target

[Service]
Type=simple
ExecStart={command}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=graphical-session.target
'''


def install_indicator(config: Path, enable: bool):
    config = config.resolve(strict=True)
    units = Path.home()/'.config/systemd/user'
    units.mkdir(parents=True, exist_ok=True)
    (units/'camera-card-importer-indicator.service').write_text(indicator_unit_text(config))
    applications = Path.home()/'.local/share/applications'
    applications.mkdir(parents=True, exist_ok=True)
    # Desktop Exec has percent expansion, but no systemd-style dollar expansion.
    command = f'{quote(sys.executable)} -m camera_importer indicator --config {quote(str(config))}'.replace('$$', '$')
    (applications/'io.github.camera_card_importer.Indicator.desktop').write_text(
        '[Desktop Entry]\nType=Application\nName=Camera Card Importer\n'
        'Comment=Monitor camera imports and control automatic transfers\n'
        f'Exec={command}\nIcon=camera-app\nTerminal=false\nCategories=Graphics;Photography;\n'
        'StartupWMClass=camera-card-importer\n')
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    if enable:
        subprocess.run(['systemctl', '--user', 'enable', '--now',
                        'camera-card-importer-indicator.service'], check=True)
    print('Desktop indicator installed' + (' and started.' if enable else '.'))
