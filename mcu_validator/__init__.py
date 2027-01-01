"""Data-driven C++ AST + Z3 SMT hardware pin validator for microcontrollers."""

from .board import (
    ApiArgSpec,
    ApiCallRule,
    BoardSpec,
    ConflictRule,
    PinSpec,
    list_boards,
    load_board,
)
from .parser import ParsedProject, PinRequest, parse_cpp
from .solver import ValidationResult, validate

__version__ = "0.3.0"

__all__ = [
    "__version__",
    "ApiArgSpec",
    "ApiCallRule",
    "BoardSpec",
    "ConflictRule",
    "PinSpec",
    "list_boards",
    "load_board",
    "ParsedProject",
    "PinRequest",
    "parse_cpp",
    "ValidationResult",
    "validate",
]
