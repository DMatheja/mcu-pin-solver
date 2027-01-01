# FAQ — Architekturentscheidungen & Funde (Studienarbeit)

Diese Datei sammelt zentrale technische Fragen und geklärte Entwurfsentscheidungen aus der Codebase-Analyse von `mcu-pin-solver`.

## 1. Warum gibt es in `ConflictRule` sowohl `forbidden_capability` als auch `forbidden_pins`?

Es handelt sich um zwei unterschiedliche Hardware-Effekte (Beispiel: `mcu_validator/boards/esp32-c3.json`):

- **`forbidden_capability`:** Nur eine **einzelne Funktion** fällt weg. Bei aktivem `wifi` ist auf GPIO 5 lediglich `adc2` gesperrt; als normaler `gpio`- oder `pwm`-Pin bleibt GPIO 5 weiterhin nutzbar.
- **`forbidden_pins`:** Der **gesamte physische Pin** ist belegt. Bei aktivem `usb_serial` (`Serial.begin`) sind GPIO 18 und 19 durch die USB-Datenleitungen komplett blockiert. Würde man nur die Capability `"usb"` sperren, bliebe z. B. `digitalWrite(18, HIGH)` (`gpio`) fälschlich erlaubt.

## 2. Was ist `scarce_capabilities` und warum steht es im Board-JSON statt im Solver?

*Scarce capabilities* (knappe Pin-Fähigkeiten) sind Hardware-Funktionen, die nur an wenigen Pins eines Mikrocontrollers verfügbar sind (beim ESP32-C3 z. B. `adc`, `adc1`, `adc2`, `usb`).

Bei einer Z3-Reparatur erhält eine Zuweisung eine geringe Zusatz-Strafe (Soft Constraint, Gewicht `1`), wenn ein Signal ohne Bedarf für eine knappe Fähigkeit auf einen solchen Pin gelegt würde. So bleiben knappe ADC-/USB-Pins frei, solange reine GPIO-Pins verfügbar sind. Welche Fähigkeiten knapp sind, ist eine Hardware-Eigenschaft des Zielchips und liegt deshalb deklarativ im Board-JSON.

## 3. Wie kommen Hard- und Soft-Constraints in Z3 MaxSMT zusammen?

In `mcu_validator/solver.py` nutzt `_solve_reassignment()` die Klasse `z3.Optimize()` als gewichteten MaxSMT-Solver (*Maximum Satisfiability Modulo Theories*):

- **Hard Constraints (`opt.add(...)`, müssen immer erfüllt sein):**
  1. Zulässige Pin-Menge pro Signal (`Or([var == p for p in allowed])`): nicht reserviert, nicht durch aktive Ressourcen blockiert, bei `--strict` kein Strapping-Pin und mit allen geforderten Fähigkeiten.
  2. Paarweise Kollisionsfreiheit (`z3_vars[i] != z3_vars[j]`); teilen sich zwei Signale dieselbe teilbare Bus-Leitung (z. B. `i2c:sda` auf demselben Start-Pin), wird Gleichheit erzwungen (`z3_vars[i] == z3_vars[j]`).
- **Soft Constraints (`opt.add_soft(..., weight=...)`, maximierte Gewichtssumme):**
  1. Original-Pin beibehalten (`weight = 1000`), sofern er gültig ist (minimal-invasive Reparatur).
  2. Strapping-Pins meiden (`weight = 20`) bei Neuzuweisung im Normalmodus.
  3. Knappe Pins schonen (`weight = 1`), wenn das Signal die knappe Fähigkeit nicht benötigt.

`opt.check()` löst alle Hard-Constraints zwingend und maximiert gleichzeitig die Summe der erfüllten Soft-Gewichte.

## 4. Warum liegen C/C++-API-Regeln (`ApiCallRule`, `ApiArgSpec`) in JSON-Dateien statt im Python-Parser?

Das Projekt trennt strikt **Mechanismus** (Python-Code) und **Domänenwissen** (deklarative JSON-Profile):

- **`mcu_validator/parser.py`** kennt ausschließlich allgemeine C/C++-Sprachsyntax über Tree-Sitter (Konstantendefinitionen, Funktionsaufrufe, Argumentpositionen).
- **`mcu_validator/apis/*.json`** (bzw. Inline-Einträge im Board-JSON) beschreiben per `ApiCallRule` (Funktionsnamen-Regex) und `ApiArgSpec` (0-basierter Argument-Index, `capability`, optional `bus_group`), welche SDK-Aufrufe welche Hardware-Fähigkeiten anfordern.

Dadurch lassen sich neue Mikrocontroller und fremde SDKs ohne Änderungen am Python-Code anbinden.

## 5. Warum wurde der heuristische Namens-Fallback (`NameHintRule`) entfernt?

Die frühere Namens-Heuristik riet Hardware-Fähigkeiten aus Konstantennamen (z. B. `OLED_SDA_PIN` oder `PIN_STATUS_LED`), auch wenn kein passender Funktionsaufruf im Code vorlag.

Dieser Fallback war unzuverlässig (irreführende Bezeichner erzeugen Fehlannahmen) und widersprach dem deterministischen Ansatz des AST-Parsers. Nach dem Entfernen von `NameHintRule` werden `PinRequest`-Einträge ausschließlich aus tatsächlich im C/C++-Code geparsten API-Aufrufen (`api_rules`) abgeleitet.

## 6. Wie funktionieren Strapping-Pin-Warnungen und der `--strict`-Modus (CLI & PlatformIO)?

- **Normalmodus:** Verwendete Strapping-Pins (boot-kritische Pins) und nicht statisch auflösbare Pin-Ausdrücke (z. B. `pins[i + 1]`) erzeugen im Report den Abschnitt `Warnings (non-blocking):`. Der Exit-Code bleibt `0`, sodass PlatformIO den Build nicht abbricht. Die Meldung verweist direkt auf `--strict` und `custom_mcu_validator_strict = true` in `platformio.ini`.
- **Strikter Modus:**
  - **CLI:** `--strict`
  - **VS Code / PlatformIO (`platformio.ini`):** `custom_mcu_validator_strict = true`
  - Wirkung: Strapping-Pins werden als harte Konflikte (Exit `1`) an Z3 übergeben (`SAT`/`UNSAT`); nicht auflösbare dynamische Ausdrücke blockieren den Build ohne Z3-Aufruf. `pio_hook.py` bricht in beiden Fällen per `env.Exit(1)` vor dem C++-Compiler ab.

## 7. Warum benötigt `cli.py` die Funktion `_configure_utf8_stdio()`?

Unter Windows nutzt Python bei umgeleiteten Pipes standardmäßig häufig die lokale Codepage (z. B. `cp1252`) statt UTF-8. Enthält ein Report Nicht-ASCII-Zeichen, kann `print()` sonst mit einem `UnicodeEncodeError` abbrechen. `_configure_utf8_stdio()` stellt `sys.stdout` und `sys.stderr` beim Start explizit auf UTF-8 (`errors="replace"`) um.
