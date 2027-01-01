# mcu-pin-solver

Data-driven pre-build pin validator and repair tool for C/C++ microcontroller projects. Before the compiler runs, `mcu-pin-solver` parses your source code, checks every used pin against declarative JSON hardware rules, stops invalid builds, and computes a minimal-invasive replacement assignment if a conflict exists.

All chip-specific rules and C/C++ API bindings live in JSON (`mcu_validator/boards/*.json` and `mcu_validator/apis/*.json`), so supporting another microcontroller requires no Python changes.

## Core Libraries

- **Tree-Sitter (`tree-sitter`, `tree-sitter-cpp`):** Parses C/C++ into an Abstract Syntax Tree (AST) so pin constants and API calls are extracted reliably without being fooled by comments or strings.
- **Z3 (`z3-solver`):** Solves pin conflicts via MaxSMT (`Optimize`), keeping valid pins unchanged where possible while avoiding strapping pins and preserving scarce capabilities.

## Installation & Usage

### PlatformIO

Add `lib_deps` and `extra_scripts` to your `platformio.ini`:

```ini
[env:esp32-c3]
platform = espressif32
board = esp32-c3-devkitm-1
framework = arduino
lib_deps =
    dmatheja/mcu-pin-solver@^0.3.0
extra_scripts = pre:.pio/libdeps/$PIOENV/mcu-pin-solver/pio_hook.py

; Uncomment to treat strapping and unresolved dynamic pin warnings as build-blocking errors:
; custom_mcu_validator_strict = true
```

Run `pio pkg install` once, then build as usual. The Python dependencies install automatically on first run.

### Standalone CLI

```bash
pip install .
mcu-validate --list-boards
mcu-validate src esp32-c3
```

Common options:

- `--json` — machine-readable JSON output for CI or coding agents
- `--strict` — treat strapping pins and unresolved dynamic pin expressions as errors
- `--boards-dir <dir>` — load board profiles from a custom directory
- `--include-dir <dir>` — include an additional header directory (repeatable)
- Pass a direct path to a `.json` file instead of a board name to validate against a custom profile

## Exit Codes & Warnings

| Output | Exit Code | Meaning |
| :--- | :---: | :--- |
| `RESULT: VALID` | `0` | All statically resolved pins comply with the board profile (Z3 is not invoked). |
| `RESULT: INVALID` | `1` | Hardware conflict (or `--strict` violation); prints Z3 `SAT` repair or `UNSAT`. |
| `Error: ...` | `2` | Input or configuration error (missing path, unknown board, invalid JSON). |

By default, strapping pins and unresolved dynamic pin expressions emit non-blocking warnings (exit code `0`). Use `--strict` on the CLI or set `custom_mcu_validator_strict = true` in `platformio.ini` to turn them into build-blocking errors.

## Boards & Custom Profiles

Bundled board profiles live in `mcu_validator/boards/` (`esp32-c3.json`, `esp32-s3.json`) and reference `mcu_validator/apis/arduino-esp32.json`. To add a new microcontroller or SDK, create a board JSON (and optionally an API profile JSON) describing its pins, capabilities, resource triggers, conflict rules, and `api_rules`.

## Tests

```bash
python -m unittest discover -s tests -v
```
