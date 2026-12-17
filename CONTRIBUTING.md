# Contributing to BraveCast

Thanks for helping improve BraveCast!

## Running the Local QA Suite

BraveCast uses Python's standard library (`unittest`) with zero third-party runtime dependencies:

```bash
python3 -m compileall -q receiver tests
python3 -m unittest discover -s tests -p "test_*.py" -v
```

To verify YouTube InnerTube, Smart-TV User-Agent acceptance, and headless CDP probing:

```bash
python3 receiver/doctor.py
# Or skip spawning headless Brave:
python3 receiver/doctor.py --no-cdp
```

For shell script changes on macOS/Linux:

```bash
bash -n install.sh macos/install.sh linux/install.sh scripts/deploy_remote.sh receiver/on_spotify_event.sh
```

## Pull Request Guidelines

- Keep `receiver/` zero-dependency (Python 3.9+ standard library only).
- Put OS-specific logic (macOS, Windows, Linux/Pi) in `receiver/platform_support.py`.
- Add or update unit tests in `tests/` for any new server, autopilot, or platform behavior.
- Avoid hardcoding personal IPs, hostnames, or local paths.
