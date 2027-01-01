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


# ---------------------------------------------------------------------------
# Level 1: Top-level entry points & orchestrators (strict UML flow)
# ---------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> None:
    """CLI entry point: parse arguments, dispatch command, and exit.

    Exit codes:
        0 = VALID (all statically resolved pins valid)
        1 = INVALID (hardware conflict detected — stops PlatformIO builds)
        2 = Input or configuration error (missing path, unknown board, invalid board JSON)
    """
    _configure_utf8_stdio()
    args = _parse_args(argv)
    boards_dir = _resolve_boards_dir(args)

    if args.list_boards:
        exit_code = _run_list_boards(boards_dir, as_json=args.json)
    else:
        exit_code = _run_validation(args, boards_dir)

    sys.exit(exit_code)


def validate_path(
    target: str | Path,
    board_id: str,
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
    report = _render_report(target, board, project, result, as_json=as_json, strict=strict)
    return result, report


def format_json_report(
    target: str | Path,
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
    *,
    strict: bool = False,
) -> str:
    """Format a validation result as deterministic machine-readable JSON for agents and CI."""
    payload = {
        "target": str(target),
        "mcu": board.mcu,
        "strict": strict,
        "status": "VALID" if result.is_valid else "INVALID",
        "repair_status": _resolve_repair_status(result),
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
        "changes": _compute_pin_changes(project, result),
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
    lines = _format_header(target, board, project)
    if result.is_valid:
        lines.extend(_format_valid_body(project, result, strict=strict))
    else:
        lines.extend(_format_invalid_body(board, project, result, strict=strict))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Level 2: Command runners, report sections & argument parsing
# ---------------------------------------------------------------------------

def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr so non-ASCII report characters never break Windows pipes."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _resolve_boards_dir(args: argparse.Namespace) -> Path:
    """Return the custom boards directory if specified, otherwise the bundled default."""
    return Path(args.boards_dir) if args.boards_dir else BOARDS_DIR


def _run_list_boards(boards_dir: Path, *, as_json: bool) -> int:
    """List available board profiles and return exit code 0."""
    boards = list_boards(boards_dir)
    if as_json:
        print(json.dumps({"boards": list(boards)}, indent=2))
    else:
        print("Available boards:", ", ".join(boards) if boards else "none")
    return 0


def _run_validation(args: argparse.Namespace, boards_dir: Path) -> int:
    """Execute pin validation, print report or error, and return deterministic exit code."""
    try:
        if not args.board:
            available = ", ".join(list_boards(boards_dir)) or "none"
            raise ValueError(
                "No target board specified. Pass a board name or .json path "
                f"(available: {available})."
            )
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
        return 2

    print(report)
    return 0 if result.is_valid else 1


def _render_report(
    target: str | Path,
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
    *,
    as_json: bool,
    strict: bool,
) -> str:
    """Dispatch report rendering to the JSON or human-readable text formatter."""
    if as_json:
        return format_json_report(target, board, project, result, strict=strict)
    return format_report(target, board, project, result, strict=strict)


def _resolve_repair_status(result: ValidationResult) -> str:
    """Map validation state to the machine-readable repair status label."""
    if result.is_valid:
        return "NOT_NEEDED"
    if not result.solver_ran:
        return "NOT_APPLICABLE"
    return "SAT" if result.repair_possible else "UNSAT"


def _compute_pin_changes(
    project: ParsedProject,
    result: ValidationResult,
) -> list[dict[str, object]]:
    """Return only pins reassigned by Z3 MaxSMT during a successful repair."""
    if not (result.solver_ran and result.repair_possible):
        return []
    return [
        {"name": req.name, "from": req.pin, "to": result.suggested_pins[req.name]}
        for req in project.requests
        if req.name in result.suggested_pins and result.suggested_pins[req.name] != req.pin
    ]


def _format_header(
    target: str | Path,
    board: BoardSpec,
    project: ParsedProject,
) -> list[str]:
    """Build the common report header with target, active modules, and checked pins."""
    modules = ", ".join(project.active_resources) if project.active_resources else "none"
    pin_summary = _format_pin_summary(project)
    return [
        "=" * 65,
        f" Target         : {target} ({board.mcu})",
        f" Active Modules : {modules}",
        f" Checked Pins   : {pin_summary}",
        "=" * 65,
    ]


def _format_valid_body(
    project: ParsedProject,
    result: ValidationResult,
    *,
    strict: bool,
) -> list[str]:
    """Build report lines for a VALID result (with optional non-blocking warnings)."""
    if not project.requests:
        lines = [
            " RESULT: VALID (Warning: 0 pin assignments were detected in the scanned files.)"
        ]
        lines.extend(_format_warning_section(result.warnings, strict=strict))
        return lines

    if result.warnings:
        count = len(result.warnings)
        noun = "warning" if count == 1 else "warnings"
        lines = [f" RESULT: VALID (All pins valid, with {count} hardware {noun}.)"]
        lines.extend(_format_warning_section(result.warnings, strict=strict))
        return lines

    return [" RESULT: VALID (All pins valid! No hardware conflicts detected.)"]


def _format_invalid_body(
    board: BoardSpec,
    project: ParsedProject,
    result: ValidationResult,
    *,
    strict: bool,
) -> list[str]:
    """Build report lines for an INVALID result, including conflicts and Z3 repair details."""
    if not result.solver_ran:
        return [
            " RESULT: INVALID (Strict mode: unresolved dynamic pin expressions "
            "cannot be statically verified.)",
            *_format_conflict_section(result.conflicts),
        ]

    status_line = (
        " RESULT: INVALID — Repairable (Z3 MaxSMT: SAT)"
        if result.repair_possible
        else " RESULT: INVALID — Unsolvable (Z3 MaxSMT: UNSAT)"
    )
    lines = [status_line, *_format_conflict_section(result.conflicts)]
    lines.extend(_format_repair_section(board, project, result))
    lines.extend(_format_warning_section(result.warnings, strict=strict))
    return lines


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
        default=None,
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


# ---------------------------------------------------------------------------
# Level 3: Reused / focused leaf helpers
# ---------------------------------------------------------------------------

def _format_pin_summary(project: ParsedProject) -> str:
    """Render a compact pin count and preview (e.g. '3 (LED=8, SOIL=1, RELAY=4)')."""
    count = len(project.requests)
    if count == 0:
        return "0"
    preview = ", ".join(f"{req.name}={req.pin}" for req in project.requests[:6])
    if count > 6:
        preview += f", ... (+{count - 6} more)"
    return f"{count} ({preview})"


def _format_conflict_section(conflicts: tuple[str, ...]) -> list[str]:
    """Build the bullet list of detected hardware conflicts."""
    return [
        "\nConflicts:",
        *(f"  - {conflict}" for conflict in conflicts),
    ]


def _format_warning_section(warnings: tuple[str, ...], *, strict: bool = False) -> list[str]:
    """Build non-blocking advisory lines (strapping pins and unresolved dynamic expressions)."""
    if not warnings:
        return []
    lines = [
        "\nWarnings (non-blocking):",
        *(f"  - {warning}" for warning in warnings),
    ]
    if not strict:
        lines.append(
            "  Tip: Re-run with --strict (or set 'custom_mcu_validator_strict = true' "
            "in platformio.ini) to treat warnings as build-blocking errors."
        )
    return lines


if __name__ == "__main__":
    main()
