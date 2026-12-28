"""Command-line interface and structured repair report formatter.

Entry point for humans (`mcu-validate` / `python -m mcu_validator.cli`), coding agents
(`--json` or plain text), CI tests, and PlatformIO (`pio_hook.py`).
Ties together `board.py`, `parser.py`, and `solver.py`.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .board import BOARDS_DIR, BoardSpec, list_boards, load_board
from .parser import ParsedProject, parse_cpp
from .solver import ValidationResult, validate


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entry point: parse arguments, validate pins, print the report, and exit.

    Exit codes:
        0 = VALID (all statically resolved pins valid)
        1 = INVALID (hardware conflict detected — stops PlatformIO builds)
        2 = Input or configuration error (missing path, unknown board, invalid board JSON)
    """
    _configure_utf8_stdio()
    args = _parse_args(argv)
    boards_dir = Path(args.boards_dir) if args.boards_dir else BOARDS_DIR

    if args.list_boards:
        boards = list_boards(boards_dir)
        if args.json:
            print(json.dumps({"boards": list(boards)}, indent=2))
        else:
            print("Available boards:", ", ".join(boards) if boards else "none")
        sys.exit(0)

    try:
        result, report = validate_path(
            args.path,
            args.board,
            boards_dir=boards_dir,
            include_dirs=args.include_dir,
            as_json=args.json,
            strict=args.strict,
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        if args.json:
            print(json.dumps({"status": "ERROR", "error": str(exc)}, indent=2), file=sys.stderr)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)

    print(report)
    sys.exit(0 if result.is_valid else 1)


def validate_path(
    target: str | Path,
    board_id: str = "esp32-c3",
    *,
    boards_dir: Path = BOARDS_DIR,
    include_dirs: Sequence[str | Path] = (),
    as_json: bool = False,
    strict: bool = False,
) -> tuple[ValidationResult, str]:
    """Run the full 4-stage validation pipeline on a file or project folder."""
    board = load_board(board_id, boards_dir=boards_dir)
    project = parse_cpp(target, board, include_dirs=include_dirs)
    result = validate(project, board, strict=strict)
    if as_json:
        return result, format_json_report(target, board, project, result, strict=strict)
    return result, format_report(target, board, project, result, strict=strict)


def format_json_report(
    target: str | Path,
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
    *,
    strict: bool = False,
) -> str:
    """Format a validation result as deterministic machine-readable JSON for agents and CI."""
    changes = [
        {"name": req.name, "from": req.pin, "to": result.suggested_pins[req.name]}
        for req in project.requests
        if result.solver_ran
        and result.repair_possible
        and req.name in result.suggested_pins
        and result.suggested_pins[req.name] != req.pin
    ]
    repair_status = (
        "NOT_NEEDED"
        if result.is_valid
        else (
            "NOT_APPLICABLE"
            if not result.solver_ran
            else ("SAT" if result.repair_possible else "UNSAT")
        )
    )
    payload = {
        "target": str(target),
        "mcu": board.mcu,
        "strict": strict,
        "status": "VALID" if result.is_valid else "INVALID",
        "repair_status": repair_status,
        "is_valid": result.is_valid,
        "repair_possible": result.repair_possible,
        "active_modules": list(project.active_resources),
        "checked_pins": [
            {
                "name": req.name,
                "pin": req.pin,
                "capabilities": sorted(req.capabilities),
                "bus_group": req.bus_group,
                "location": req.location,
            }
            for req in project.requests
        ],
        "conflicts": list(result.conflicts),
        "warnings": list(result.warnings),
        "suggested_pins": result.suggested_pins,
        "changes": changes,
    }
    return json.dumps(payload, indent=2)


def format_report(
    target: str | Path,
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
    *,
    strict: bool = False,
) -> str:
    """Format a neutral, structured validation report readable by humans and coding agents."""
    modules = ", ".join(project.active_resources) if project.active_resources else "none"
    pin_summary = _format_pin_summary(project)
    lines = [
        "=" * 65,
        f" Target         : {target} ({board.mcu})",
        f" Active Modules : {modules}",
        f" Checked Pins   : {pin_summary}",
        "=" * 65,
    ]

    if result.is_valid:
        if not project.requests:
            lines.append(
                " RESULT: VALID (Warning: 0 pin assignments were detected in the scanned files.)"
            )
            lines.extend(_format_warning_section(result.warnings, strict=strict))
        elif result.warnings:
            count = len(result.warnings)
            noun = "warning" if count == 1 else "warnings"
            lines.append(f" RESULT: VALID (All pins valid, with {count} hardware {noun}.)")
            lines.extend(_format_warning_section(result.warnings, strict=strict))
        else:
            lines.append(" RESULT: VALID (All pins valid! No hardware conflicts detected.)")
        return "\n".join(lines)

    if not result.solver_ran:
        lines.append(
            " RESULT: INVALID (Strict mode: unresolved dynamic pin expressions "
            "cannot be statically verified.)"
        )
        lines.extend([
            "\nConflicts:",
            *(f"  - {conflict}" for conflict in result.conflicts),
        ])
        return "\n".join(lines)

    if result.repair_possible:
        lines.append(" RESULT: INVALID — Repairable (Z3 MaxSMT: SAT)")
    else:
        lines.append(" RESULT: INVALID — Unsolvable (Z3 MaxSMT: UNSAT)")
    lines.extend([
        "\nConflicts:",
        *(f"  - {conflict}" for conflict in result.conflicts),
    ])
    lines.extend(_format_repair_section(board, project, result))
    if result.warnings:
        lines.extend(_format_warning_section(result.warnings, strict=strict))
    return "\n".join(lines)


def _format_warning_section(warnings: tuple[str, ...], *, strict: bool = False) -> list[str]:
    """Build non-blocking advisory lines (strapping pins and unresolved dynamic expressions)."""
    if not warnings:
        return []
    lines = [
        "\nWarnings (non-blocking):",
        *(f"  - {warning}" for warning in warnings),
    ]
    if not strict:
        lines.append("  Tip: Re-run with --strict to treat warnings as build-blocking errors.")
    return lines


def _format_pin_summary(project: ParsedProject) -> str:
    """Render a compact pin count and preview (e.g. '3 (LED=8, SOIL=1, RELAY=4)')."""
    count = len(project.requests)
    if count == 0:
        return "0"
    preview = ", ".join(f"{req.name}={req.pin}" for req in project.requests[:6])
    if count > 6:
        preview += f", ... (+{count - 6} more)"
    return f"{count} ({preview})"


def _format_repair_section(
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
) -> list[str]:
    """Build the Z3 repair lines showing which pins to change and which remain unchanged."""
    if not result.repair_possible:
        return [
            "\nZ3 Verified Repair:",
            f"  - No valid pin assignment exists on {board.mcu}: "
            "the requested pins exceed available hardware capabilities.",
        ]

    lines = ["\nZ3 Verified Repair (minimal changes):"]
    for req in project.requests:
        new_pin = result.suggested_pins[req.name]
        if req.pin == new_pin:
            lines.append(f"  - {req.name}: Keep GPIO {req.pin} (unchanged)")
        else:
            lines.append(f"  - {req.name}: Change GPIO {req.pin} -> GPIO {new_pin}")
    return lines


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        prog="mcu-validate",
        description="Validate microcontroller pin assignments in C/C++ with Tree-Sitter + Z3.",
    )
    parser.add_argument(
        "path",
        nargs="?",
        default="src",
        help="Path to a C/C++ file or project source directory (default: src).",
    )
    parser.add_argument(
        "board",
        nargs="?",
        default="esp32-c3",
        help="Target board name (matching a JSON in boards/) or direct path to a board .json file.",
    )
    parser.add_argument(
        "--boards-dir",
        default=None,
        help="Optional directory containing custom board JSON profiles.",
    )
    parser.add_argument(
        "--include-dir",
        action="append",
        default=[],
        help="Additional header directory to scan alongside the source path (repeatable).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit a structured JSON report for coding agents and CI pipelines.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Treat hardware warnings (strapping pins, unresolved dynamic pins) "
            "as build-blocking errors."
        ),
    )
    parser.add_argument(
        "--list-boards",
        action="store_true",
        help="List all available board profiles and exit.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser.parse_args(argv)


def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr so non-ASCII report characters never break Windows pipes."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    main()
