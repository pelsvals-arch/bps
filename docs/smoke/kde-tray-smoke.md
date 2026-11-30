# KDE tray/systemd smoke checklist

Manual smoke for clean-login KDE Plasma (Wayland) environment.

## Preconditions
- `pip install -e '.[dev]'` or project venv available
- `libayatana-appindicator`/`libappindicator` available (KDE)
- `systemctl --user` available

## Tray
1. `PYTHONPATH=src python -m betdash.app --tray --no-autostart-dashboard`
2. Confirm tray icon appears in KDE system tray/StatusNotifier.
3. Click Start dashboard; verify status changes and browser opens to `127.0.0.1:8501`.
4. Click Stop dashboard; verify status changes.
5. Quit tray; ensure dashboard subprocess is stopped.

## Autostart
1. `PYTHONPATH=src python -m betdash.app install-autostart --no-start-now`
2. `PYTHONPATH=src python -m betdash.app autostart-status` reports installed.
3. Log out/in to KDE and confirm tray appears.
4. `remove-autostart` cleans `~/.config/autostart/betdash-tray.desktop`.

## 24/7 service
1. `PYTHONPATH=src python -m betdash.app install-service`
2. `service-status` shows active/enabled; `http://127.0.0.1:8501` responds.
3. `sudo loginctl enable-linger $USER` for reboot-without-login.
4. Reboot/login test as needed; service should be active.
5. Check logs in `data/logs/betdash-service.log` and `.err.log`.
6. `remove-service` disables and removes unit.

## Diagnostics
- `PYTHONPATH=src python -m betdash.app --check` should be non-mutating.
- `PYTHONPATH=src python -m betdash.app doctor` should report warnings for degraded/stale state.
