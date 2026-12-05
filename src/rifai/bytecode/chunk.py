"""Immutable code-chunk and function metadata models for Rifa'i bytecode."""

from __future__ import annotations

from dataclasses import dataclass

from rifai.bytecode.instructions import Instruction


@dataclass(frozen=True, slots=True)
class CodeChunk:
    """An instruction sequence with its local frame layout."""

    name: str
    instructions: tuple[Instruction, ...]
    local_count: int = 0
    arity: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "instructions", tuple(self.instructions))


@dataclass(frozen=True, slots=True)
class BytecodeFunction:
    """Function signature, hidden capture layout, and executable chunk."""

    name: str
    chunk: CodeChunk
    parameter_types: tuple[str, ...]
    return_type: str
    capture_types: tuple[str, ...] = ()
    effects: tuple[str, ...] = ()
    is_task: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameter_types", tuple(self.parameter_types))
        object.__setattr__(self, "capture_types", tuple(self.capture_types))
        object.__setattr__(self, "effects", tuple(sorted(set(self.effects))))

    @property
    def arity(self) -> int:
        """Number of explicit, source-visible parameters."""
        return len(self.parameter_types)

    @property
    def total_arity(self) -> int:
        """Number of entry slots populated, including hidden lexical captures."""
        return self.arity + len(self.capture_types)

    @property
    def returns_value(self) -> bool:
        return self.return_type != "void"
