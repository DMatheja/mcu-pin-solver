"""PlatformIO pre-build hook (SCons script) that runs mcu-pin-solver before compilation.

PlatformIO executes this file automatically when `extra_scripts` points to `pio_hook.py`.
If the validator finds any hardware conflict or configuration error, this script aborts
the build BEFORE the C++ compiler starts.
"""

Import("env")  # Provided by PlatformIO's SCons build environment

import inspect
import os
import shutil
import subprocess
import sys
from pathlib import Path

REQUIRED_PACKAGES = (
    "z3-solver>=4.12.0",
    "tree-sitter>=0.23.0",
    "tree-sitter-cpp>=0.23.0",
)


# ---------------------------------------------------------------------------
# Level 1: Top-level PlatformIO pre-build entry point (strict UML flow)
# ---------------------------------------------------------------------------

def _run_prebuild_validation() -> None:
    """Run the MCU pin validator once before PlatformIO starts compiling."""
    if env.get("_MCU_VALIDATOR_RAN"):
        return
    env["_MCU_VALIDATOR_RAN"] = True

    hook_dir, board_id, python_cmd = _load_build_context()
    if not _ensure_dependencies(python_cmd):
        env.Exit(1)

    exit_code = _execute_validator(python_cmd, hook_dir, board_id)
    _handle_validator_exit(exit_code)


# ---------------------------------------------------------------------------
# Level 2: Build context, dependency setup & validator execution
# ---------------------------------------------------------------------------

def _load_build_context() -> tuple[Path, str, str]:
    """Resolve hook directory, target board ID, and Python executable for the validator."""
    script_file = globals().get("__file__")
    if script_file:
        hook_dir = Path(script_file).resolve().parent
    else:
        # SCons runs hooks via exec(), so __file__ may be absent.
        frame = inspect.currentframe()
        if frame is None:
            raise RuntimeError("Could not determine pio_hook.py directory.")
        hook_dir = Path(inspect.getfile(frame)).resolve().parent

    board_id = str(env.GetProjectOption("board", "")).strip()
    if not board_id:
        print("\n>>> BUILD STOPPED: No 'board' configured in platformio.ini.\n")
        env.Exit(1)
    # On Windows, prefer the system `py` launcher instead of modifying PlatformIO's private penv.
    python_cmd = shutil.which("py") or sys.executable
    return hook_dir, board_id, python_cmd


def _ensure_dependencies(python_cmd: str) -> bool:
    """Ensure Z3 and Tree-Sitter are importable, installing them via pip on first run."""
    check = subprocess.run(
        [python_cmd, "-c", "import z3, tree_sitter, tree_sitter_cpp"],
        capture_output=True,
    )
    if check.returncode == 0:
        return True

    print("\n>>> [MCU-Validator] Installing dependencies (first-time setup)...")
    install = subprocess.run([python_cmd, "-m", "pip", "install", *REQUIRED_PACKAGES])
    if install.returncode != 0:
        pkgs = " ".join(f'"{p}"' for p in REQUIRED_PACKAGES)
        print(
            "\n>>> [MCU-Validator] Automatic pip install failed "
            "(e.g. offline or PEP 668 system Python).\n"
            f">>> Please install manually: {python_cmd} -m pip install {pkgs}\n"
        )
        return False
    return True


def _execute_validator(python_cmd: str, hook_dir: Path, board_id: str) -> int:
    """Invoke `mcu_validator.cli` with PlatformIO project paths and return its exit code."""
    src_dir = Path(env.subst("$PROJECT_SRC_DIR"))
    include_dir = Path(env.subst("$PROJECT_INCLUDE_DIR"))

    run_env = os.environ.copy()
    existing_py_path = run_env.get("PYTHONPATH", "")
    run_env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(hook_dir), existing_py_path]))

    cmd = [python_cmd, "-m", "mcu_validator.cli", str(src_dir), board_id]
    if include_dir.is_dir():
        cmd.extend(["--include-dir", str(include_dir)])
    strict_opt = str(env.GetProjectOption("custom_mcu_validator_strict", "false")).strip().lower()
    if strict_opt in {"1", "true", "yes", "on"}:
        cmd.append("--strict")

    print(f"\n>>> [MCU-Validator] Checking hardware constraints for board '{board_id}'...")
    result = subprocess.run(cmd, env=run_env)
    return result.returncode


def _handle_validator_exit(returncode: int) -> None:
    """Translate the validator exit code into a PlatformIO status message and build gate."""
    if returncode == 1:
        print("\n>>> BUILD STOPPED: Fix the hardware pin conflicts in your C++ code first!\n")
        env.Exit(1)
    elif returncode != 0:
        print(
            "\n>>> BUILD STOPPED: MCU-Validator configuration/input error "
            f"(exit code {returncode}).\n"
        )
        env.Exit(1)

    print("\n>>> [MCU-Validator] Hardware validation passed (VALID). Starting compiler...\n")


# PlatformIO may evaluate extra_scripts more than once per build; guarded inside the function.
_run_prebuild_validation()
