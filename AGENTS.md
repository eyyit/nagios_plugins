# nagios_plugins — Agent Map

Custom Nagios/NRPE monitoring plugins and their regression suites.

## Validation Gate
- Run all suites (pytest suites plus extensionless executable test runners):
  ```sh
  make check
  ```
- `make check` runs:
  1. `pytest -q` (`test_check_docker.py`, `check_frigate_test.py`, `test_shell_plugins.py`)
  2. `./test_check_brother_printer`
  3. `./test_python_plugins`

## Repository Layout
- `check_*` — Executable Python/shell Nagios plugins (exit codes: `0=OK`, `1=WARNING`, `2=CRITICAL`, `3=UNKNOWN`).
- `FRIGATE-ALERT-POLICY.md` — Alerting policy and thresholds for `check_frigate`.
- `test_*` / `*_test.py` — Offline regression tests mocking Docker, Borg, SMART, Frigate, Brother printer, and shell plugin outputs.

## Guardrails
- Keep plugins fail-closed on parse/runtime errors (never silently report `OK` when a dependency fails).
- Preserve Nagios exit-code semantics and single-line `STATUS: message | perfdata` output format.
- Add offline regression coverage in `test_python_plugins`, `test_shell_plugins.py`, or a dedicated `test_*.py` before merging.
