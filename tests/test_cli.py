"""Unit tests for the CLI entry point, flags, exit codes, and report formatting."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcu_validator import __version__  # noqa: E402
from mcu_validator.cli import validate_path  # noqa: E402


def _run_cli(
    *args: str,
    strict_warnings: bool = False,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT_DIR), env.get("PYTHONPATH")]))
    if extra_env:
        env.update(extra_env)
    cmd = [sys.executable]
    if strict_warnings:
        cmd.extend(["-W", "error"])
    cmd.extend(["-m", "mcu_validator.cli", *args])
    return subprocess.run(
        cmd,
        cwd=ROOT_DIR,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


class CliTests(unittest.TestCase):
    """Tests for `mcu-validate` / `python -m mcu_validator.cli`."""

    def test_list_boards_flag(self) -> None:
        proc = _run_cli("--list-boards")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("esp32-c3", proc.stdout)
        self.assertIn("esp32-s3", proc.stdout)

    def test_version_flag(self) -> None:
        proc = _run_cli("--version")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn(__version__, proc.stdout)

    def test_no_runtime_warning_on_module_execution(self) -> None:
        proc = _run_cli("src/main.cpp", "esp32-c3", strict_warnings=True)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("Checked Pins   : 3", proc.stdout)

    def test_unknown_board_exits_with_code_2(self) -> None:
        proc = _run_cli("src/main.cpp", "unknown-mcu-999")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Error:", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_malformed_board_json_exits_with_code_2_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_board = Path(tmp) / "bad.json"
            bad_board.write_text("{broken json", encoding="utf-8")
            proc = _run_cli("src/main.cpp", str(bad_board))
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Invalid JSON", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)

    def test_custom_boards_dir_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            boards_dir = Path(tmp) / "my_boards"
            boards_dir.mkdir()
            (boards_dir / "tiny-mcu.json").write_text(
                json.dumps(
                    {
                        "mcu": "TINY-MCU",
                        "api_profile": "arduino-esp32",
                        "pins": {"3": {"capabilities": ["gpio"]}},
                    }
                ),
                encoding="utf-8",
            )
            sketch = Path(tmp) / "blink.cpp"
            sketch.write_text(
                "#define LED_PIN 3\nvoid setup() { pinMode(LED_PIN, OUTPUT); }\n",
                encoding="utf-8",
            )
            proc = _run_cli(str(sketch), "tiny-mcu", "--boards-dir", str(boards_dir))
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("TINY-MCU", proc.stdout)
            self.assertIn("Checked Pins   : 1", proc.stdout)

    def test_missing_board_argument_exits_with_code_2(self) -> None:
        proc = _run_cli("src/main.cpp")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("No target board specified", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_warns_clearly_when_zero_pins_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_sketch = Path(tmp) / "empty.cpp"
            empty_sketch.write_text("void setup() {}\nvoid loop() {}\n", encoding="utf-8")
            result, report = validate_path(empty_sketch, "esp32-c3")
            self.assertTrue(result.is_valid)
            self.assertIn("Checked Pins   : 0", report)
            self.assertIn("0 pin assignments were detected", report)

    def test_prints_non_blocking_strapping_warning_and_exits_zero(self) -> None:
        proc = _run_cli("src/main.cpp", "esp32-c3")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("RESULT: VALID (All pins valid, with 1 hardware warning.)", proc.stdout)
        self.assertIn("Warnings (non-blocking):", proc.stdout)
        self.assertIn("STATUS_LED (GPIO 8", proc.stdout)
        self.assertIn("Strapping pin", proc.stdout)
        self.assertIn("--strict", proc.stdout)
        self.assertIn("custom_mcu_validator_strict = true", proc.stdout)

    def test_omits_warnings_section_when_no_strapping_pins_used(self) -> None:
        proc = _run_cli("tests/scenarios/01_valid_sketch.cpp", "esp32-c3")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("RESULT: VALID", proc.stdout)
        self.assertIn("No hardware conflicts detected.", proc.stdout)
        self.assertNotIn("Warnings (non-blocking):", proc.stdout)

    def test_neutral_invalid_repairable_report_format(self) -> None:
        proc = _run_cli("tests/scenarios/00_flash_and_wifi_conflict.cpp", "esp32-c3")
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        self.assertIn("RESULT: INVALID — Repairable (Z3 MaxSMT: SAT)", proc.stdout)
        self.assertIn("Conflicts:", proc.stdout)
        self.assertIn("Z3 Verified Repair (minimal changes):", proc.stdout)
        self.assertNotIn("COPY THIS PROMPT BACK TO YOUR AI", proc.stdout)

    def test_json_output_for_valid_and_repairable_invalid(self) -> None:
        proc_valid = _run_cli("tests/scenarios/01_valid_sketch.cpp", "esp32-c3", "--json")
        self.assertEqual(proc_valid.returncode, 0, msg=proc_valid.stderr)
        data_valid = json.loads(proc_valid.stdout)
        self.assertEqual(data_valid["status"], "VALID")
        self.assertEqual(data_valid["repair_status"], "NOT_NEEDED")
        self.assertTrue(data_valid["is_valid"])
        self.assertEqual(data_valid["conflicts"], [])
        self.assertEqual(data_valid["changes"], [])

        proc_invalid = _run_cli(
            "tests/scenarios/00_flash_and_wifi_conflict.cpp", "esp32-c3", "--json"
        )
        self.assertEqual(proc_invalid.returncode, 1, msg=proc_invalid.stderr)
        data_invalid = json.loads(proc_invalid.stdout)
        self.assertEqual(data_invalid["status"], "INVALID")
        self.assertEqual(data_invalid["repair_status"], "SAT")
        self.assertFalse(data_invalid["is_valid"])
        self.assertTrue(data_invalid["repair_possible"])
        self.assertEqual(len(data_invalid["conflicts"]), 2)
        changed_names = {c["name"] for c in data_invalid["changes"]}
        self.assertEqual(changed_names, {"STATUS_LED", "SOIL_SENSOR"})
        self.assertEqual(data_invalid["suggested_pins"]["RELAY_PIN"], 4)

    def test_unsolvable_invalid_report_for_text_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sketch = Path(tmp) / "too_many_adc.cpp"
            sketch.write_text(
                "\n".join([
                    *(f"const int S{i} = {i};" for i in range(6)),
                    'void setup() { WiFi.begin("a", "b"); }',
                    "void loop() { " + " ".join(f"analogRead(S{i});" for i in range(6)) + " }",
                ]),
                encoding="utf-8",
            )
            proc_text = _run_cli(str(sketch), "esp32-c3")
            self.assertEqual(proc_text.returncode, 1, msg=proc_text.stderr)
            self.assertIn("RESULT: INVALID — Unsolvable (Z3 MaxSMT: UNSAT)", proc_text.stdout)

            proc_json = _run_cli(str(sketch), "esp32-c3", "--json")
            self.assertEqual(proc_json.returncode, 1, msg=proc_json.stderr)
            data = json.loads(proc_json.stdout)
            self.assertEqual(data["status"], "INVALID")
            self.assertEqual(data["repair_status"], "UNSAT")
            self.assertFalse(data["repair_possible"])
            self.assertEqual(data["suggested_pins"], {})
            self.assertEqual(data["changes"], [])

    def test_reports_unresolved_dynamic_pin_warning_in_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sketch = Path(tmp) / "dynamic.cpp"
            sketch.write_text(
                "void setup() { int pins[] = {12}; int i = 0; pinMode(pins[i], OUTPUT); }\n",
                encoding="utf-8",
            )
            proc = _run_cli(str(sketch), "esp32-c3")
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("Warnings (non-blocking):", proc.stdout)
            self.assertIn("pins[i]", proc.stdout)
            self.assertIn("--strict", proc.stdout)
            self.assertIn("custom_mcu_validator_strict = true", proc.stdout)

    def test_strict_flag_rejects_and_repairs_strapping_pin(self) -> None:
        from mcu_validator import load_board

        board = load_board("esp32-c3")
        proc_text = _run_cli("src/main.cpp", "esp32-c3", "--strict")
        self.assertEqual(proc_text.returncode, 1, msg=proc_text.stdout + proc_text.stderr)
        self.assertIn("RESULT: INVALID — Repairable (Z3 MaxSMT: SAT)", proc_text.stdout)
        self.assertIn("Disallowed in --strict mode", proc_text.stdout)

        proc_json = _run_cli("src/main.cpp", "esp32-c3", "--strict", "--json")
        self.assertEqual(proc_json.returncode, 1, msg=proc_json.stderr)
        data = json.loads(proc_json.stdout)
        self.assertTrue(data["strict"])
        self.assertEqual(data["status"], "INVALID")
        self.assertEqual(data["repair_status"], "SAT")
        new_pin = data["suggested_pins"]["STATUS_LED"]
        self.assertNotEqual(new_pin, 8)
        self.assertFalse(board.pins[new_pin].strapping)

    def test_strict_flag_rejects_unresolved_dynamic_pin_without_unsat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sketch = Path(tmp) / "dynamic.cpp"
            sketch.write_text(
                "void setup() { int pins[] = {12}; int i = 0; pinMode(pins[i], OUTPUT); }\n",
                encoding="utf-8",
            )
            proc_text = _run_cli(str(sketch), "esp32-c3", "--strict")
            self.assertEqual(proc_text.returncode, 1, msg=proc_text.stdout + proc_text.stderr)
            self.assertIn("Strict mode:", proc_text.stdout)
            self.assertNotIn("Z3 MaxSMT: UNSAT", proc_text.stdout)

            proc_json = _run_cli(str(sketch), "esp32-c3", "--strict", "--json")
            self.assertEqual(proc_json.returncode, 1, msg=proc_json.stderr)
            data = json.loads(proc_json.stdout)
            self.assertTrue(data["strict"])
            self.assertEqual(data["status"], "INVALID")
            self.assertEqual(data["repair_status"], "NOT_APPLICABLE")
            self.assertFalse(data["repair_possible"])

    def test_utf8_output_under_cp1252_io_encoding(self) -> None:
        proc = _run_cli(
            "tests/scenarios/00_flash_and_wifi_conflict.cpp",
            "esp32-c3",
            extra_env={"PYTHONIOENCODING": "cp1252"},
        )
        self.assertEqual(proc.returncode, 1, msg=proc.stdout + proc.stderr)
        self.assertIn("RESULT: INVALID — Repairable (Z3 MaxSMT: SAT)", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
