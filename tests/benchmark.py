"""Reproducible latency and closed-loop evaluation benchmark for mcu-pin-solver.

Run from the repository root:
    python tests/benchmark.py

Measures real medians (n = 10) for:
  - In-process `validate()` VALID fast path (3, 10, 15 pins on ESP32-C3; 20 pins on ESP32-S3)
  - In-process `validate()` INVALID + Z3 MaxSMT repair (3, 10, 15 pins on ESP32-C3; 20 on ESP32-S3)
  - Full `parse_cpp() + validate()` on real scenarios
  - CLI cold-start subprocess runtime (VALID vs. INVALID/repairable)
  - 3 reproducible closed-loop repair traces (Flash+ADC2, Shared I2C, Unsolvable Z3 UNSAT)
"""

from __future__ import annotations

import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import z3

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcu_validator import (  # noqa: E402
    ParsedProject,
    PinRequest,
    __version__,
    load_board,
    parse_cpp,
    validate,
)
from mcu_validator.cli import format_report  # noqa: E402


def _measure_ms(fn, runs: int = 10) -> tuple[float, float, float]:
    """Run `fn()` `runs` times after 1 warmup call; return (median, min, max) in ms."""
    fn()  # warmup
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples), min(samples), max(samples)


def _synthetic_project(board_id: str, count: int, *, conflict: bool) -> ParsedProject:
    board = load_board(board_id)
    usable = [p for p, spec in sorted(board.pins.items()) if not spec.reserved]
    reserved_pin = next(p for p, spec in sorted(board.pins.items()) if spec.reserved)
    chosen = usable[:count]
    requests = []
    for idx, pin_num in enumerate(chosen):
        assigned = reserved_pin if (conflict and idx == 0) else pin_num
        requests.append(
            PinRequest(name=f"SIG_{idx}", pin=assigned, capabilities=frozenset({"gpio"}))
        )
    return ParsedProject(requests=tuple(requests), active_resources=())


def _run_cli_subprocess(target: Path, board_id: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT_DIR), env.get("PYTHONPATH")]))
    return subprocess.run(
        [sys.executable, "-m", "mcu_validator.cli", str(target), board_id],
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def main() -> None:
    print("=== SYSTEM ENVIRONMENT ===")
    print(f"mcu-pin-solver : v{__version__}")
    print(f"Python         : {sys.version.split()[0]}")
    print(f"Z3             : {z3.get_version_string()}")
    print(f"OS / Arch      : {platform.platform()} ({platform.machine()})")
    print()

    print("=== BENCHMARK B1: IN-PROCESS validate() (Median / Min / Max over n=10) ===")
    cases = [
        ("esp32-c3", 3, False),
        ("esp32-c3", 10, False),
        ("esp32-c3", 15, False),
        ("esp32-s3", 20, False),
        ("esp32-c3", 3, True),
        ("esp32-c3", 10, True),
        ("esp32-c3", 15, True),
        ("esp32-s3", 20, True),
    ]
    for board_id, count, conflict in cases:
        board = load_board(board_id)
        project = _synthetic_project(board_id, count, conflict=conflict)
        med, lo, hi = _measure_ms(lambda b=board, p=project: validate(p, b), runs=10)
        kind = "INVALID + Z3 MaxSMT" if conflict else "VALID (ohne Z3)    "
        print(
            f"  {board_id:8s} | {count:2d} Pins | {kind} | "
            f"median={med:7.3f} ms (min={lo:.3f}, max={hi:.3f})"
        )
    print()

    print("=== BENCHMARK B2: FULL PIPELINE parse_cpp() + validate() (n=10) ===")
    scenarios = [
        (
            "01_valid_sketch.cpp (VALID)",
            ROOT_DIR / "tests/scenarios/01_valid_sketch.cpp",
        ),
        (
            "00_flash_and_wifi_conflict.cpp (INVALID/SAT)",
            ROOT_DIR / "tests/scenarios/00_flash_and_wifi_conflict.cpp",
        ),
        (
            "04_shared_i2c_bus.cpp (INVALID/SAT)",
            ROOT_DIR / "tests/scenarios/04_shared_i2c_bus.cpp",
        ),
        (
            "06_multi_file_project/src (INVALID/SAT)",
            ROOT_DIR / "tests/scenarios/06_multi_file_project/src",
        ),
    ]
    board_c3 = load_board("esp32-c3")
    for label, path in scenarios:
        med, lo, hi = _measure_ms(
            lambda p=path: validate(parse_cpp(p, board_c3), board_c3),
            runs=10,
        )
        print(f"  {label:42s} | median={med:7.3f} ms (min={lo:.3f}, max={hi:.3f})")
    print()

    print("=== BENCHMARK B3: CLI COLD-START SUBPROCESS (n=10) ===")
    for label, path in scenarios[:2]:
        med, lo, hi = _measure_ms(
            lambda p=path: _run_cli_subprocess(p, "esp32-c3"),
            runs=10,
        )
        print(f"  CLI {label:40s} | median={med:7.1f} ms (min={lo:.1f}, max={hi:.1f})")
    print()

    print("=== BENCHMARK C: 3 CLOSED-LOOP REPAIR TRACES (ESP32-C3) ===")
    for title, path in [
        (
            "Run 1: SPI-Flash + ADC2/Wi-Fi",
            ROOT_DIR / "tests/scenarios/00_flash_and_wifi_conflict.cpp",
        ),
        (
            "Run 2: Shared I2C Bus + LED Collision",
            ROOT_DIR / "tests/scenarios/04_shared_i2c_bus.cpp",
        ),
    ]:
        project = parse_cpp(path, board_c3)
        r1 = validate(project, board_c3)
        repaired = ParsedProject(
            requests=tuple(
                PinRequest(
                    req.name,
                    r1.suggested_pins[req.name],
                    req.capabilities,
                    req.bus_group,
                    req.location,
                )
                for req in project.requests
            ),
            active_resources=project.active_resources,
        )
        r2 = validate(repaired, board_c3)
        print(f"--- {title} ---")
        print(format_report(path.name, board_c3, project, r1))
        print(
            f"-> After applying suggested_pins: Round 2 is_valid={r2.is_valid}, "
            f"conflicts={len(r2.conflicts)}, warnings={len(r2.warnings)}\n"
        )

    with tempfile.TemporaryDirectory() as tmp:
        over = Path(tmp) / "six_adc1_wifi.cpp"
        over.write_text(
            "\n".join([
                *(f"const int S{i} = {i};" for i in range(6)),
                'void setup() { WiFi.begin("SSID", "PW"); }',
                "void loop() { " + " ".join(f"analogRead(S{i});" for i in range(6)) + " }",
            ]),
            encoding="utf-8",
        )
        p_over = parse_cpp(over, board_c3)
        r_over = validate(p_over, board_c3)
        print("--- Run 3: Overconstrained (6 ADC1 + Wi-Fi on ESP32-C3) ---")
        print(format_report(over.name, board_c3, p_over, r_over))
        print(f"-> repair_possible={r_over.repair_possible} (Loop stops deterministically!)")


if __name__ == "__main__":
    main()
