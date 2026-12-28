"""Unit tests for the hardware rule checker and Z3 MaxSMT solver."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from mcu_validator import ParsedProject, PinRequest, load_board, parse_cpp, validate  # noqa: E402
from mcu_validator.cli import format_report  # noqa: E402


class SolverTests(unittest.TestCase):
    """Tests for conflict detection, shared bus coupling, and Z3 repair priorities."""

    def _check_snippet(self, code: str, board_id: str = "esp32-c3"):
        with tempfile.TemporaryDirectory() as tmp:
            sketch = Path(tmp) / "sketch.cpp"
            sketch.write_text(code, encoding="utf-8")
            board = load_board(board_id)
            project = parse_cpp(sketch, board)
            result = validate(project, board)
            return board, project, result

    def test_rejects_i2c_sda_and_scl_on_same_pin(self) -> None:
        code = """
        #define OLED_SDA 6
        #define OLED_SCL 6
        void setup() {
            Wire.begin(OLED_SDA, OLED_SCL);
        }
        """
        _, _, result = self._check_snippet(code)
        self.assertFalse(result.is_valid)
        self.assertTrue(result.repair_possible)
        self.assertNotEqual(result.suggested_pins["OLED_SDA"], result.suggested_pins["OLED_SCL"])

    def test_rejects_literal_wire_begin_with_same_sda_and_scl(self) -> None:
        code = """
        void setup() {
            Wire.begin(6, 6);
        }
        """
        _, project, result = self._check_snippet(code)
        self.assertEqual(len(project.requests), 2)
        self.assertFalse(result.is_valid)
        self.assertTrue(result.repair_possible)
        pins = list(result.suggested_pins.values())
        self.assertNotEqual(pins[0], pins[1])

    def test_rejects_wire_and_wire1_on_same_pins(self) -> None:
        code = """
        #define SDA_A 6
        #define SCL_A 7
        #define SDA_B 6
        #define SCL_B 7
        void setup() {
            Wire.begin(SDA_A, SCL_A);
            Wire1.begin(SDA_B, SCL_B);
        }
        """
        _, _, result = self._check_snippet(code)
        self.assertFalse(result.is_valid)
        self.assertTrue(result.repair_possible)
        self.assertEqual(len(set(result.suggested_pins.values())), 4)

    def test_spi_shares_clock_data_but_forbids_shared_chip_select_or_sck_mosi_overlap(self) -> None:
        code_cs_conflict = """
        #define SPI_SCK 6
        #define SPI_MISO 7
        #define SPI_MOSI 4
        #define SD_CS 10
        #define TFT_CS 10
        void setup() {
            SPI.begin(SPI_SCK, SPI_MISO, SPI_MOSI, SD_CS);
            pinMode(TFT_CS, OUTPUT);
        }
        """
        _, _, result = self._check_snippet(code_cs_conflict)
        self.assertFalse(result.is_valid)
        self.assertTrue(any("TFT_CS" in c and "SD_CS" in c for c in result.conflicts))

        code_sck_mosi_conflict = """
        #define SPI_SCK 6
        #define SPI_MISO 7
        #define SPI_MOSI 6
        void setup() {
            SPI.begin(SPI_SCK, SPI_MISO, SPI_MOSI);
        }
        """
        _, _, result2 = self._check_snippet(code_sck_mosi_conflict)
        self.assertFalse(result2.is_valid)
        self.assertNotEqual(result2.suggested_pins["SPI_SCK"], result2.suggested_pins["SPI_MOSI"])

    def test_prefers_plain_gpio_over_scarce_adc_pins_when_reassigning_led(self) -> None:
        code = """
        #define STATUS_LED 12
        void setup() {
            Serial.begin(115200);
            pinMode(STATUS_LED, OUTPUT);
        }
        """
        board, _, result = self._check_snippet(code)
        self.assertFalse(result.is_valid)
        chosen = result.suggested_pins["STATUS_LED"]
        pin_spec = board.pins[chosen]
        self.assertFalse(pin_spec.strapping)
        self.assertFalse(pin_spec.capabilities & {"adc1", "adc2", "usb"})

    def test_unrepairable_sketch_reports_cleanly_without_gpio_none(self) -> None:
        # ESP32-C3 only has 5 ADC1 pins (GPIO 0..4), so 6 ADC pins with Wi-Fi cannot fit.
        code = """
        const int S0 = 0;
        const int S1 = 1;
        const int S2 = 2;
        const int S3 = 3;
        const int S4 = 4;
        const int S5 = 5;
        void setup() { WiFi.begin("a", "b"); }
        void loop() {
            analogRead(S0); analogRead(S1); analogRead(S2);
            analogRead(S3); analogRead(S4); analogRead(S5);
        }
        """
        board, project, result = self._check_snippet(code)
        self.assertFalse(result.is_valid)
        self.assertFalse(result.repair_possible)
        report = format_report("sketch.cpp", board, project, result)
        self.assertNotIn("GPIO None", report)
        self.assertIn("No valid pin assignment exists", report)

    def test_empty_project_is_valid(self) -> None:
        board = load_board("esp32-c3")
        result = validate(ParsedProject(requests=(), active_resources=()), board)
        self.assertTrue(result.is_valid)
        self.assertEqual(result.suggested_pins, {})

    def test_duplicate_request_names_raise_value_error(self) -> None:
        board = load_board("esp32-c3")
        project = ParsedProject(
            requests=(
                PinRequest("LED", 3, frozenset({"gpio"})),
                PinRequest("LED", 4, frozenset({"gpio"})),
            ),
            active_resources=(),
        )
        with self.assertRaisesRegex(ValueError, "Duplicate PinRequest name"):
            validate(project, board)

    def test_warns_non_blocking_when_valid_sketch_uses_strapping_pin(self) -> None:
        code = """
        #define STATUS_LED 8
        const int RELAY_PIN = 4;
        void setup() {
            pinMode(STATUS_LED, OUTPUT);
            pinMode(RELAY_PIN, OUTPUT);
        }
        """
        _, _, result = self._check_snippet(code)
        self.assertTrue(result.is_valid)
        self.assertEqual(result.conflicts, ())
        self.assertEqual(result.suggested_pins["STATUS_LED"], 8)
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("STATUS_LED (GPIO 8", result.warnings[0])
        self.assertIn("Strapping pin", result.warnings[0])

    def test_no_warnings_when_only_non_strapping_pins_are_used(self) -> None:
        code = """
        #define STATUS_LED 3
        const int RELAY_PIN = 4;
        void setup() {
            pinMode(STATUS_LED, OUTPUT);
            pinMode(RELAY_PIN, OUTPUT);
        }
        """
        _, _, result = self._check_snippet(code)
        self.assertTrue(result.is_valid)
        self.assertEqual(result.warnings, ())

    def test_strapping_warnings_reflect_final_assignment_after_repair(self) -> None:
        # Case A: valid strapping pin kept alongside an unrelated conflict.
        code_kept = """
        #define STATUS_LED 8
        const int SOIL_SENSOR = 5;
        void setup() {
            WiFi.begin("ssid", "pass");
            pinMode(STATUS_LED, OUTPUT);
        }
        void loop() { analogRead(SOIL_SENSOR); }
        """
        _, _, res_kept = self._check_snippet(code_kept)
        self.assertFalse(res_kept.is_valid)
        self.assertEqual(res_kept.suggested_pins["STATUS_LED"], 8)
        self.assertEqual(len(res_kept.warnings), 1)
        self.assertIn("STATUS_LED (GPIO 8", res_kept.warnings[0])

        # Case B: Z3 is forced onto strapping pin GPIO 2 (last remaining ADC1 pin with Wi-Fi).
        code_forced = """
        const int S0 = 0;
        const int S1 = 1;
        const int S2 = 3;
        const int S3 = 4;
        const int S4 = 5;
        void setup() { WiFi.begin("ssid", "pass"); }
        void loop() {
            analogRead(S0); analogRead(S1); analogRead(S2);
            analogRead(S3); analogRead(S4);
        }
        """
        _, _, res_forced = self._check_snippet(code_forced)
        self.assertFalse(res_forced.is_valid)
        self.assertTrue(res_forced.repair_possible)
        self.assertEqual(res_forced.suggested_pins["S4"], 2)
        self.assertEqual(len(res_forced.warnings), 1)
        self.assertIn("S4 (suggested GPIO 2", res_forced.warnings[0])

        # Case C: invalid strapping pin moved away -> no stale strapping warning.
        code_moved = """
        const int BAD_ADC = 8;
        void loop() { analogRead(BAD_ADC); }
        """
        _, _, res_moved = self._check_snippet(code_moved)
        self.assertFalse(res_moved.is_valid)
        self.assertNotEqual(res_moved.suggested_pins["BAD_ADC"], 8)
        self.assertEqual(res_moved.warnings, ())

    def test_strict_mode_treats_strapping_pin_as_conflict_and_repairs_it(self) -> None:
        board = load_board("esp32-c3")
        project = ParsedProject(
            requests=(PinRequest("STATUS_LED", 8, frozenset({"gpio"})),),
            active_resources=(),
        )
        result = validate(project, board, strict=True)
        self.assertFalse(result.is_valid)
        self.assertTrue(result.solver_ran)
        self.assertTrue(result.repair_possible)
        self.assertEqual(result.warnings, ())
        self.assertTrue(any("Disallowed in --strict mode" in c for c in result.conflicts))
        new_pin = result.suggested_pins["STATUS_LED"]
        self.assertNotEqual(new_pin, 8)
        self.assertFalse(board.pins[new_pin].strapping)

    def test_strict_mode_proves_unsat_when_only_strapping_pin_remains(self) -> None:
        board = load_board("esp32-c3")
        # ESP32-C3 with Wi-Fi has 5 ADC1 pins (GPIO 0..4), and GPIO 2 is a strapping pin.
        project = ParsedProject(
            requests=tuple(PinRequest(f"S{i}", i, frozenset({"adc"})) for i in range(5)),
            active_resources=("wifi",),
        )
        result = validate(project, board, strict=True)
        self.assertFalse(result.is_valid)
        self.assertTrue(result.solver_ran)
        self.assertFalse(result.repair_possible)
        self.assertEqual(result.suggested_pins, {})

    def test_strict_mode_fails_on_unresolved_expressions_without_running_z3(self) -> None:
        board = load_board("esp32-c3")
        project = ParsedProject(
            requests=(PinRequest("LED", 3, frozenset({"gpio"})),),
            active_resources=(),
            unresolved_expressions=("pinMode(pins[i], OUTPUT) (sketch.cpp:2)",),
        )
        result = validate(project, board, strict=True)
        self.assertFalse(result.is_valid)
        self.assertFalse(result.solver_ran)
        self.assertFalse(result.repair_possible)
        self.assertEqual(result.warnings, ())
        self.assertTrue(any("Strict mode:" in c and "pins[i]" in c for c in result.conflicts))


if __name__ == "__main__":
    unittest.main(verbosity=2)
