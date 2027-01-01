"""Hardware and API binding profiles loaded and validated from declarative JSON files.

Every target chip's physical rules (exposed pins, reserved system pins, capabilities,
scarce capabilities, active-peripheral conflicts) and optional C/C++ API bindings live
in JSON files under `boards/` and `apis/`. This module parses and validates those files
into typed dataclasses so the rest of the codebase remains vendor- and SDK-agnostic.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# Bundled profile directories shipped inside the `mcu_validator` package.
BOARDS_DIR = Path(__file__).resolve().parent / "boards"
APIS_DIR = Path(__file__).resolve().parent / "apis"


@dataclass(frozen=True)
class PinSpec:
    """Hardware properties of one physical pin on the target device."""

    number: int
    capabilities: frozenset[str]  # Supported capability tags declared in the board profile
    strapping: bool = False       # Boot/mode-sensitive pin (prefer avoiding during repair)
    reserved: bool = False        # Internal system pin (must never be assigned)
    note: str = ""                # Optional short explanation shown in conflict messages

@dataclass(frozen=True)
class BoardSpec:
    """Complete hardware rulebook and C/C++ API binding profile for one target device."""

    mcu: str
    description: str
    pins: dict[int, PinSpec]
    capability_aliases: dict[str, frozenset[str]]
    shared_capabilities: frozenset[str]
    resource_triggers: dict[str, tuple[str, ...]]
    conflict_rules: tuple[ConflictRule, ...]
    scarce_capabilities: frozenset[str] = frozenset()
    api_rules: tuple[ApiCallRule, ...] = ()
    extra_pin_types: frozenset[str] = frozenset()

    def expand_capability(self, cap: str) -> frozenset[str]:
        """Expand a generic capability alias into its concrete capability tags."""
        return self.capability_aliases.get(cap, frozenset({cap}))

    @classmethod
    def from_dict(cls, data: object, *, apis_dir: Path = APIS_DIR) -> BoardSpec:
        """Validate a raw JSON dictionary and build a typed `BoardSpec`.

        Raises:
            FileNotFoundError: If a referenced `api_profile` file cannot be found.
            ValueError: If required fields are missing or have invalid types.
        """
        raw, mcu, description = _validate_board_header(data)
        pins = _parse_pins(raw.get("pins"), mcu)
        aliases, shared, scarce, triggers = _parse_board_mappings(raw, mcu)
        rules = _parse_conflict_rules(raw.get("conflict_rules", []), triggers, mcu)
        api_rules, extra_types = _load_api_bindings(raw, mcu, apis_dir)
        return cls(
            mcu=mcu,
            description=description,
            pins=pins,
            capability_aliases=aliases,
            shared_capabilities=shared,
            resource_triggers=triggers,
            conflict_rules=rules,
            scarce_capabilities=scarce,
            api_rules=api_rules,
            extra_pin_types=extra_types,
        )


@dataclass(frozen=True)
class ConflictRule:
    """Rule blocking a capability or specific pins whenever a peripheral resource is active."""

    id: str
    when_resource_active: str
    reason: str
    forbidden_capability: str | None = None
    forbidden_pins: frozenset[int] = frozenset()


@dataclass(frozen=True)
class ApiArgSpec:
    """Pin-argument mapping for one positional parameter of a C/C++ API call."""

    index: int
    capability: str
    bus_group: str | None = None  # Optional template supporting regex groups like "{1}:tx"


@dataclass(frozen=True)
class ApiCallRule:
    """Declarative rule binding a C/C++ function regex to pin capabilities and bus roles."""

    pattern: re.Pattern[str]
    args: tuple[ApiArgSpec, ...]
    min_args: int = 1


# ---------------------------------------------------------------------------
# Level 1: Top-level entry points (list boards or load one board profile)
# ---------------------------------------------------------------------------

def list_boards(boards_dir: Path = BOARDS_DIR) -> tuple[str, ...]:
    """Return sorted board profile names available in `boards_dir`."""
    if not boards_dir.is_dir():
        return ()
    return tuple(sorted(p.stem for p in boards_dir.glob("*.json")))


def load_board(
    board_id: str,
    boards_dir: Path = BOARDS_DIR,
    *,
    apis_dir: Path = APIS_DIR,
) -> BoardSpec:
    """Find, load, and validate the JSON hardware profile matching `board_id`.

    `board_id` may be either a board identifier (matched against `*.json` stems in
    `boards_dir`, longest normalized match first) or a direct path to a `.json` file.

    Raises:
        FileNotFoundError: If no matching board or API profile JSON exists.
        ValueError: If the JSON syntax or schema is invalid.
    """
    json_file = _resolve_board_file(board_id, boards_dir)
    raw_data = _read_board_json(json_file)
    return BoardSpec.from_dict(raw_data, apis_dir=apis_dir)


# ---------------------------------------------------------------------------
# Level 2: Profile resolution & JSON schema parsing
# ---------------------------------------------------------------------------

def _resolve_board_file(board_id: str, boards_dir: Path) -> Path:
    """Match a direct `.json` path or longest normalized stem inside `boards_dir`."""
    direct_path = Path(board_id)
    if direct_path.suffix.lower() == ".json" and direct_path.is_file():
        return direct_path

    normalized = _normalize_name(board_id)
    candidates = sorted(
        boards_dir.glob("*.json") if boards_dir.is_dir() else (),
        key=lambda p: (-len(_normalize_name(p.stem)), _normalize_name(p.stem)),
    )
    for json_file in candidates:
        if _normalize_name(json_file.stem) in normalized:
            return json_file

    available = ", ".join(list_boards(boards_dir)) or "none"
    raise FileNotFoundError(
        f"No board profile matching '{board_id}' in {boards_dir} (available: {available})."
    )


def _resolve_api_profile_file(profile_id: str, apis_dir: Path) -> Path:
    """Match a direct `.json` path or normalized stem inside `apis_dir`."""
    direct_path = Path(profile_id)
    if direct_path.suffix.lower() == ".json" and direct_path.is_file():
        return direct_path

    normalized = _normalize_name(profile_id)
    if apis_dir.is_dir():
        for json_file in sorted(apis_dir.glob("*.json")):
            if _normalize_name(json_file.stem) == normalized:
                return json_file

    available = (
        ", ".join(sorted(p.stem for p in apis_dir.glob("*.json"))) if apis_dir.is_dir() else ""
    )
    raise FileNotFoundError(
        f"No API profile matching '{profile_id}' in {apis_dir} (available: {available or 'none'})."
    )


def _read_board_json(json_file: Path) -> object:
    """Read a JSON profile file and convert syntax errors into a clear ValueError."""
    try:
        return json.loads(json_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in profile '{json_file}': {exc}") from exc


def _validate_board_header(data: object) -> tuple[dict[str, object], str, str]:
    """Validate the top-level JSON object and extract `mcu` and `description`."""
    if not isinstance(data, dict):
        raise ValueError("Board profile JSON must be an object at the top level.")

    mcu = data.get("mcu")
    if not isinstance(mcu, str) or not mcu.strip():
        raise ValueError("Board profile must define a non-empty string 'mcu'.")

    description = data.get("description", "")
    if not isinstance(description, str):
        raise ValueError(f"Board '{mcu}': 'description' must be a string.")

    return data, mcu, description


def _parse_board_mappings(
    raw: dict[str, object],
    mcu: str,
) -> tuple[
    dict[str, frozenset[str]],
    frozenset[str],
    frozenset[str],
    dict[str, tuple[str, ...]],
]:
    """Parse aliases, shared/scarce capabilities, and resource triggers."""
    aliases = _parse_string_list_map(raw.get("capability_aliases", {}), "capability_aliases", mcu)
    shared = frozenset(
        _parse_string_list(raw.get("shared_capabilities", []), "shared_capabilities", mcu)
    )
    scarce = frozenset(
        _parse_string_list(raw.get("scarce_capabilities", []), "scarce_capabilities", mcu)
    )
    triggers = _parse_string_list_map(raw.get("resource_triggers", {}), "resource_triggers", mcu)
    return (
        {k: frozenset(v) for k, v in aliases.items()},
        shared,
        scarce,
        {k: tuple(v) for k, v in triggers.items()},
    )


def _load_api_bindings(
    raw: dict[str, object],
    mcu: str,
    apis_dir: Path,
) -> tuple[tuple[ApiCallRule, ...], frozenset[str]]:
    """Load optional referenced `api_profile` bindings and merge any inline board overrides."""
    profile_rules: tuple[ApiCallRule, ...] = ()
    profile_types: frozenset[str] = frozenset()

    profile_ref = raw.get("api_profile")
    if profile_ref is not None:
        if not isinstance(profile_ref, str) or not profile_ref.strip():
            raise ValueError(f"Board '{mcu}': 'api_profile' must be a non-empty string.")
        profile_file = _resolve_api_profile_file(profile_ref, apis_dir)
        profile_data = _read_board_json(profile_file)
        if not isinstance(profile_data, dict):
            raise ValueError(f"API profile '{profile_file}' must be a JSON object.")
        profile_rules, profile_types = _parse_api_binding_section(
            profile_data, f"api_profile:{profile_ref}"
        )

    inline_rules, inline_types = _parse_api_binding_section(raw, mcu)
    return (
        profile_rules + inline_rules,
        profile_types | inline_types,
    )


def _parse_api_binding_section(
    raw: dict[str, object],
    label: str,
) -> tuple[tuple[ApiCallRule, ...], frozenset[str]]:
    """Parse `api_rules` and `pin_var_types` from one profile dict."""
    api_rules = _parse_api_rules(raw.get("api_rules", []), label)
    extra_types = frozenset(
        _parse_string_list(raw.get("pin_var_types", []), "pin_var_types", label)
    )
    return api_rules, extra_types


def _parse_pins(raw_pins: object, mcu: str) -> dict[int, PinSpec]:
    """Validate the 'pins' mapping and convert string keys to integer pin numbers."""
    if not isinstance(raw_pins, dict):
        raise ValueError(f"Board '{mcu}': 'pins' must be an object mapping pin numbers to specs.")

    pins: dict[int, PinSpec] = {}
    for raw_num, info in raw_pins.items():
        if not isinstance(raw_num, str) or not raw_num.isdigit():
            raise ValueError(
                f"Board '{mcu}': pin key '{raw_num}' must be a non-negative integer string."
            )
        if not isinstance(info, dict):
            raise ValueError(f"Board '{mcu}': pin '{raw_num}' entry must be an object.")

        num = int(raw_num)
        caps = _parse_string_list(info.get("capabilities", []), f"pins.{raw_num}.capabilities", mcu)
        strapping = _parse_bool(info.get("strapping", False), f"pins.{raw_num}.strapping", mcu)
        reserved = _parse_bool(info.get("reserved", False), f"pins.{raw_num}.reserved", mcu)
        note = info.get("note", "")
        if not isinstance(note, str):
            raise ValueError(f"Board '{mcu}': 'pins.{raw_num}.note' must be a string.")

        pins[num] = PinSpec(
            number=num,
            capabilities=frozenset(caps),
            strapping=strapping,
            reserved=reserved,
            note=note,
        )
    return pins


def _parse_conflict_rules(
    raw_rules: object,
    triggers: dict[str, tuple[str, ...]],
    mcu: str,
) -> tuple[ConflictRule, ...]:
    """Validate 'conflict_rules' entries and check that their trigger modules exist."""
    if not isinstance(raw_rules, list):
        raise ValueError(f"Board '{mcu}': 'conflict_rules' must be a list.")

    return tuple(
        _parse_single_conflict_rule(idx, rule, triggers, mcu)
        for idx, rule in enumerate(raw_rules)
    )


def _parse_single_conflict_rule(
    idx: int,
    rule: object,
    triggers: dict[str, tuple[str, ...]],
    mcu: str,
) -> ConflictRule:
    """Validate one conflict rule object and ensure its resource trigger is defined."""
    if not isinstance(rule, dict):
        raise ValueError(f"Board '{mcu}': conflict_rules[{idx}] must be an object.")

    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not rule_id.strip():
        raise ValueError(f"Board '{mcu}': conflict_rules[{idx}] needs a non-empty string 'id'.")

    resource = rule.get("when_resource_active")
    if not isinstance(resource, str) or not resource.strip():
        raise ValueError(
            f"Board '{mcu}': rule '{rule_id}' needs a string 'when_resource_active'."
        )
    if resource not in triggers:
        raise ValueError(
            f"Board '{mcu}': rule '{rule_id}' references unknown resource '{resource}' "
            f"(not defined in 'resource_triggers')."
        )

    forbidden_cap = rule.get("forbidden_capability")
    if forbidden_cap is not None and not isinstance(forbidden_cap, str):
        raise ValueError(
            f"Board '{mcu}': rule '{rule_id}' 'forbidden_capability' must be a string."
        )

    raw_forbidden_pins = rule.get("forbidden_pins", [])
    if not isinstance(raw_forbidden_pins, list) or not all(
        isinstance(p, int) and not isinstance(p, bool) and p >= 0 for p in raw_forbidden_pins
    ):
        raise ValueError(
            f"Board '{mcu}': rule '{rule_id}' 'forbidden_pins' must be "
            "a list of non-negative integers."
        )

    if forbidden_cap is None and not raw_forbidden_pins:
        raise ValueError(
            f"Board '{mcu}': rule '{rule_id}' must specify "
            "'forbidden_capability' or 'forbidden_pins'."
        )

    reason = rule.get("reason", f"Blocked by active '{resource}'.")
    if not isinstance(reason, str):
        raise ValueError(f"Board '{mcu}': rule '{rule_id}' 'reason' must be a string.")

    return ConflictRule(
        id=rule_id,
        when_resource_active=resource,
        reason=reason,
        forbidden_capability=forbidden_cap,
        forbidden_pins=frozenset(raw_forbidden_pins),
    )


def _parse_api_rules(raw_rules: object, label: str) -> tuple[ApiCallRule, ...]:
    """Validate declarative C/C++ API call regex rules."""
    if not isinstance(raw_rules, list):
        raise ValueError(f"Board '{label}': 'api_rules' must be a list.")

    rules: list[ApiCallRule] = []
    for idx, entry in enumerate(raw_rules):
        if not isinstance(entry, dict):
            raise ValueError(f"Board '{label}': api_rules[{idx}] must be an object.")
        raw_pattern = entry.get("pattern")
        if not isinstance(raw_pattern, str) or not raw_pattern.strip():
            raise ValueError(
                f"Board '{label}': api_rules[{idx}] needs a non-empty string 'pattern'."
            )
        try:
            pattern = re.compile(raw_pattern)
        except re.error as exc:
            raise ValueError(
                f"Board '{label}': api_rules[{idx}] has invalid regex '{raw_pattern}': {exc}"
            ) from exc

        min_args = entry.get("min_args", 1)
        if not isinstance(min_args, int) or isinstance(min_args, bool) or min_args < 1:
            raise ValueError(
                f"Board '{label}': api_rules[{idx}] 'min_args' must be a positive integer."
            )

        args = _parse_api_args(entry.get("args"), f"api_rules[{idx}].args", label)
        rules.append(ApiCallRule(pattern=pattern, args=args, min_args=min_args))
    return tuple(rules)


def _parse_api_args(raw_args: object, field_name: str, label: str) -> tuple[ApiArgSpec, ...]:
    """Validate positional pin-argument mappings for one API call rule."""
    if not isinstance(raw_args, list) or not raw_args:
        raise ValueError(f"Board '{label}': '{field_name}' must be a non-empty list.")

    specs: list[ApiArgSpec] = []
    for idx, item in enumerate(raw_args):
        if not isinstance(item, dict):
            raise ValueError(f"Board '{label}': {field_name}[{idx}] must be an object.")
        arg_index = item.get("index")
        if not isinstance(arg_index, int) or isinstance(arg_index, bool) or arg_index < 0:
            raise ValueError(
                f"Board '{label}': {field_name}[{idx}] 'index' must be a non-negative integer."
            )
        cap = item.get("capability")
        if not isinstance(cap, str) or not cap.strip():
            raise ValueError(
                f"Board '{label}': {field_name}[{idx}] needs a non-empty string 'capability'."
            )
        bus_group = item.get("bus_group")
        if bus_group is not None and not isinstance(bus_group, str):
            raise ValueError(
                f"Board '{label}': {field_name}[{idx}] 'bus_group' must be a string."
            )
        specs.append(ApiArgSpec(index=arg_index, capability=cap, bus_group=bus_group))
    return tuple(specs)


# ---------------------------------------------------------------------------
# Level 3: Reused primitive schema validators
# ---------------------------------------------------------------------------

def _normalize_name(name: str) -> str:
    """Normalize profile names and file stems so underscores and casing match consistently."""
    return name.strip().lower().replace("_", "-")


def _parse_string_list(value: object, field_name: str, label: str) -> list[str]:
    """Ensure a JSON value is a list of strings."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"Board '{label}': '{field_name}' must be a list of strings.")
    return value


def _parse_string_list_map(value: object, field_name: str, label: str) -> dict[str, list[str]]:
    """Ensure a JSON value is a dict mapping string keys to lists of strings."""
    if not isinstance(value, dict):
        raise ValueError(f"Board '{label}': '{field_name}' must be an object.")
    result: dict[str, list[str]] = {}
    for key, items in value.items():
        if not isinstance(key, str):
            raise ValueError(f"Board '{label}': keys in '{field_name}' must be strings.")
        result[key] = _parse_string_list(items, f"{field_name}.{key}", label)
    return result


def _parse_bool(value: object, field_name: str, label: str) -> bool:
    """Ensure a JSON value is strictly a boolean."""
    if not isinstance(value, bool):
        raise ValueError(f"Board '{label}': '{field_name}' must be a boolean.")
    return value
