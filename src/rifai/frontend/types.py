"""Static primitive, collection, and nominal type definitions for Rifa'i."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final, TypeAlias


class RifaiType(str, Enum):
    """Static primitive and one-dimensional typed-array types."""

    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    STRING = "string"
    INT_ARRAY = "int[]"
    FLOAT_ARRAY = "float[]"
    BOOL_ARRAY = "bool[]"
    STRING_ARRAY = "string[]"
    VOID = "void"
    ERROR = "<error>"


@dataclass(frozen=True, slots=True)
class UserDefinedType:
    """A nominal struct or enum type, distinguished by name and kind."""

    name: str
    kind: str

    @property
    def value(self) -> str:
        return self.name


@dataclass(frozen=True, slots=True)
class ArrayType:
    """A homogeneous array whose element may be any statically valid value type."""

    element_type: StaticType

    @property
    def value(self) -> str:
        return type_name(self.element_type) + "[]"


@dataclass(frozen=True, slots=True)
class TaskType:
    """A lexically scoped task handle whose payload is the task result type."""

    result_type: StaticType

    @property
    def value(self) -> str:
        return f"Task<{type_name(self.result_type)}>"


@dataclass(frozen=True, slots=True)
class ActorType:
    """Opaque capability to address one declared actor type."""

    actor_name: str

    @property
    def value(self) -> str:
        return f"Actor<{self.actor_name}>"


@dataclass(frozen=True, slots=True)
class FunctionType:
    """A statically typed callable signature with an optional closed effect row."""

    parameter_types: tuple[StaticType, ...]
    return_type: StaticType
    effects: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameter_types", tuple(self.parameter_types))
        if self.effects is not None:
            object.__setattr__(self, "effects", tuple(sorted(set(self.effects))))

    @property
    def value(self) -> str:
        parameters = ",".join(type_name(item) for item in self.parameter_types)
        result = f"fn({parameters})->{type_name(self.return_type)}"
        if self.effects is not None:
            result += "!{" + ",".join(self.effects) + "}"
        return result


StaticType: TypeAlias = RifaiType | UserDefinedType | ArrayType | FunctionType | TaskType | ActorType


_NAMED_TYPES: Final[dict[str, RifaiType]] = {
    "int": RifaiType.INT,
    "float": RifaiType.FLOAT,
    "bool": RifaiType.BOOL,
    "string": RifaiType.STRING,
    "int[]": RifaiType.INT_ARRAY,
    "float[]": RifaiType.FLOAT_ARRAY,
    "bool[]": RifaiType.BOOL_ARRAY,
    "string[]": RifaiType.STRING_ARRAY,
    "void": RifaiType.VOID,
}

_ARRAY_ELEMENT_TYPES: Final[dict[RifaiType, RifaiType]] = {
    RifaiType.INT_ARRAY: RifaiType.INT,
    RifaiType.FLOAT_ARRAY: RifaiType.FLOAT,
    RifaiType.BOOL_ARRAY: RifaiType.BOOL,
    RifaiType.STRING_ARRAY: RifaiType.STRING,
}
_ELEMENT_ARRAY_TYPES: Final[dict[RifaiType, RifaiType]] = {
    element: array for array, element in _ARRAY_ELEMENT_TYPES.items()
}


def _split_function_parameters(value: str) -> tuple[str, ...] | None:
    if not value:
        return ()
    parts: list[str] = []
    start = 0
    paren = square = angle = curly = 0
    for index, character in enumerate(value):
        if character == "(":
            paren += 1
        elif character == ")":
            paren -= 1
        elif character == "[":
            square += 1
        elif character == "]":
            square -= 1
        elif character == "<":
            angle += 1
        elif character == ">":
            angle -= 1
        elif character == "{":
            curly += 1
        elif character == "}":
            curly -= 1
        elif character == "," and paren == square == angle == curly == 0:
            parts.append(value[start:index])
            start = index + 1
        if min(paren, square, angle, curly) < 0:
            return None
    if paren or square or angle or curly:
        return None
    parts.append(value[start:])
    return tuple(parts)


def type_from_name(name: str) -> StaticType | None:
    """Resolve primitive, recursive array, nominal, or function type names."""
    direct = _NAMED_TYPES.get(name)
    if direct is not None:
        return direct
    if name.startswith("Task<") and name.endswith(">"):
        inner = type_from_name(name[5:-1])
        if inner is not None and inner is not RifaiType.ERROR and not isinstance(inner, TaskType):
            return TaskType(inner)
        return None
    if name.startswith("fn("):
        depth = 0
        close = -1
        for index, character in enumerate(name[2:], start=2):
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    close = index
                    break
        if close < 0 or not name.startswith("->", close + 1):
            return None
        raw_parameters = name[3:close]
        parts = _split_function_parameters(raw_parameters)
        if parts is None:
            return None
        parameters = tuple(type_from_name(item) for item in parts)
        return_name = name[close + 3:]
        effects: tuple[str, ...] | None = None
        marker = return_name.find("!{")
        if marker >= 0:
            if not return_name.endswith("}") or return_name.find("!{", marker + 2) >= 0:
                return None
            row = return_name[marker + 2:-1]
            effects = tuple(item for item in row.split(",") if item) if row else ()
            allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
            if effects != tuple(sorted(set(effects))) or set(effects) - allowed_effects:
                return None
            return_name = return_name[:marker]
        result = type_from_name(return_name)
        if result is None or any(
            item is None or item is RifaiType.VOID for item in parameters
        ):
            return None
        return FunctionType(
            tuple(item for item in parameters if item is not None), result, effects
        )
    if name.endswith("[]"):
        element_name = name[:-2]
        element = type_from_name(element_name)
        if element is not None and element is not RifaiType.VOID:
            return ArrayType(element)
    return None


def type_name(value: StaticType) -> str:
    """Return the stable bytecode/debug name for a static type."""
    return value.value


def array_element_type(rifai_type: StaticType) -> StaticType | None:
    """Return an array's immediate element type, including nested/nominal values."""
    if isinstance(rifai_type, ArrayType):
        return rifai_type.element_type
    return _ARRAY_ELEMENT_TYPES.get(rifai_type) if isinstance(rifai_type, RifaiType) else None


def array_type_for(element_type: StaticType) -> StaticType:
    """Return a homogeneous array type while preserving legacy primitive aliases."""
    if element_type is RifaiType.VOID or element_type is RifaiType.ERROR:
        raise ValueError("Arrays cannot contain void or error values.")
    if isinstance(element_type, RifaiType):
        legacy = _ELEMENT_ARRAY_TYPES.get(element_type)
        if legacy is not None:
            return legacy
    return ArrayType(element_type)


def is_array_type(rifai_type: StaticType) -> bool:
    return isinstance(rifai_type, ArrayType) or (
        isinstance(rifai_type, RifaiType) and rifai_type in _ARRAY_ELEMENT_TYPES
    )


def is_numeric(rifai_type: StaticType) -> bool:
    return rifai_type in (RifaiType.INT, RifaiType.FLOAT)


def is_value_type(rifai_type: StaticType) -> bool:
    """Return True for primitive values valid in scalar equality operations."""
    return rifai_type in (
        RifaiType.INT,
        RifaiType.FLOAT,
        RifaiType.BOOL,
        RifaiType.STRING,
    ) or (isinstance(rifai_type, UserDefinedType) and rifai_type.kind == "enum")


def is_error_type(rifai_type: StaticType) -> bool:
    return rifai_type is RifaiType.ERROR
