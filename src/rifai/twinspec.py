"""Deterministic property testing and VM/native differential verification.

TwinSpec is a tooling layer. It generates Rifa'i source-level property cases,
then uses the existing compiler, reference VM, and Native C11 backend without
changing language syntax, bytecode, or runtime semantics.
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import random
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Callable, Sequence
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

from rifai.compiler import Compiler
from rifai.native import NativeBackendError, NativeCompiler
from rifai.vm.machine import VirtualMachine
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ALLOWED_TARGETS = frozenset({"vm", "native"})
_MAX_CASES = 10_000
_MAX_GENERATED_STRING = 256


class TwinSpecError(ValueError):
    """Raised when a TwinSpec suite is malformed or unsafe to execute."""


@dataclass(frozen=True, slots=True)
class VariantSpec:
    name: str
    fields: tuple["GeneratorSpec", ...] = ()


@dataclass(frozen=True, slots=True)
class ContractSpec:
    name: str
    kind: str
    expression: str


@dataclass(frozen=True, slots=True)
class GeneratorSpec:
    name: str
    kind: str
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_length: int = 0
    max_length: int = 16
    alphabet: str = "abcdefghijklmnopqrstuvwxyz0123456789"
    element: "GeneratorSpec | None" = None
    fields: tuple["GeneratorSpec", ...] = ()
    variants: tuple[VariantSpec, ...] = ()
    type_name: str = ""


@dataclass(frozen=True, slots=True)
class ConstructorValue:
    type_name: str
    arguments: tuple[Any, ...] = ()
    variant: str | None = None


@dataclass(frozen=True, slots=True)
class PropertySpec:
    name: str
    program: str
    source_name: str
    expression: str
    cases: int
    generators: tuple[GeneratorSpec, ...]
    mode: str = "property"
    min_steps: int = 1
    max_steps: int = 16
    state_initial: int | float | dict[str, int | float] | None = None
    state_transition: str | dict[str, str] = ""
    contracts: tuple[ContractSpec, ...] = ()


@dataclass(frozen=True, slots=True)
class SuiteSpec:
    path: Path
    name: str
    properties: tuple[PropertySpec, ...]


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    backend: str
    success: bool
    output: tuple[str, ...] = ()
    error: str = ""


@dataclass(frozen=True, slots=True)
class PropertyOutcome:
    name: str
    passed: bool
    cases: int
    failed_cases: tuple[dict[str, Any], ...]
    backend_results: tuple[ExecutionOutcome, ...]
    compile_error: str = ""
    minimized_inputs: dict[str, Any] | None = None
    minimized_source: str = ""
    failure_artifact: str = ""


def parse_targets(value: str | Sequence[str]) -> tuple[str, ...]:
    """Parse and validate a comma-separated target list."""
    raw = value.split(",") if isinstance(value, str) else list(value)
    targets = tuple(item.strip().lower() for item in raw if item.strip())
    if not targets:
        raise TwinSpecError("At least one target is required: vm, native.")
    if len(set(targets)) != len(targets):
        raise TwinSpecError("Target names must not be repeated.")
    invalid = sorted(set(targets) - _ALLOWED_TARGETS)
    if invalid:
        raise TwinSpecError(
            "Unsupported target(s): " + ", ".join(invalid) + ". Choose vm and/or native."
        )
    return targets


def _positive_integer(value: Any, label: str, *, maximum: int = _MAX_CASES) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise TwinSpecError(f"{label} must be an integer between 1 and {maximum}.")
    return value


def _valid_type_expression(value: Any) -> bool:
    """Accept a conservative Rifa'i nominal/generic type spelling, never source code."""
    if not isinstance(value, str) or not value or len(value) > 128:
        return False
    if any(not (char.isascii() and (char.isalnum() or char in "_<>[], ")) for char in value):
        return False
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*", value):
        return False
    angle_depth = 0
    square_depth = 0
    for char in value:
        if char == "<":
            angle_depth += 1
            if angle_depth > 8:
                return False
        elif char == ">":
            angle_depth -= 1
            if angle_depth < 0:
                return False
        elif char == "[":
            square_depth += 1
            if square_depth > 2:
                return False
        elif char == "]":
            square_depth -= 1
            if square_depth < 0:
                return False
    return angle_depth == 0 and square_depth == 0


MAX_GENERATOR_DEPTH = 8
MAX_GENERATOR_NODES = 256


def _parse_generator(
    data: Any,
    property_name: str,
    *,
    _depth: int = 0,
    _node_budget: list[int] | None = None,
) -> GeneratorSpec:
    if _depth > MAX_GENERATOR_DEPTH:
        raise TwinSpecError(
            f"Generator nesting exceeds the maximum depth of {MAX_GENERATOR_DEPTH}."
        )
    if _node_budget is None:
        _node_budget = [0]
    _node_budget[0] += 1
    if _node_budget[0] > MAX_GENERATOR_NODES:
        raise TwinSpecError(
            f"A property may define at most {MAX_GENERATOR_NODES} generator nodes."
        )
    if not isinstance(data, dict):
        raise TwinSpecError(f"Every generator in property {property_name!r} must be a TOML table.")
    name = data.get("name")
    kind = data.get("kind")
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
        raise TwinSpecError(f"Generator names in {property_name!r} must be Rifa'i identifiers.")

    if kind == "array":
        allowed = {
            "name", "kind", "element", "element_kind", "min", "max",
            "min_items", "max_items", "element_min_length",
            "element_max_length", "alphabet",
        }
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise TwinSpecError(f"Unknown array generator option(s): {', '.join(unknown)}.")
        if "element" in data:
            legacy_options = {
                "element_kind", "min", "max", "element_min_length",
                "element_max_length", "alphabet",
            }
            if legacy_options.intersection(data):
                raise TwinSpecError(
                    f"Array generator {name!r} cannot mix 'element' with legacy element options."
                )
            element_data = data["element"]
            if not isinstance(element_data, dict):
                raise TwinSpecError(f"Array generator {name!r} element must be an inline table.")
            element_data = dict(element_data)
            element_data.setdefault("name", "item")
        else:
            element_kind = data.get("element_kind", "int")
            if not isinstance(element_kind, str) or element_kind not in {"int", "float", "bool", "string"}:
                raise TwinSpecError(
                    f"Array generator {name!r} needs a primitive element_kind or an inline element generator."
                )
            element_data = {"name": "item", "kind": element_kind}
            for option in ("min", "max", "alphabet"):
                if option in data:
                    element_data[option] = data[option]
            if "element_min_length" in data:
                element_data["min_length"] = data["element_min_length"]
            if "element_max_length" in data:
                element_data["max_length"] = data["element_max_length"]
        element = _parse_generator(
            element_data, property_name, _depth=_depth + 1, _node_budget=_node_budget
        )
        min_length = data.get("min_items", 0)
        max_length = data.get("max_items", 8)
        if type(min_length) is not int or type(max_length) is not int:
            raise TwinSpecError(f"Array generator {name!r} length bounds must be integers.")
        if not 0 <= min_length <= max_length <= 256:
            raise TwinSpecError(f"Array generator {name!r} lengths must satisfy 0 <= min_length <= max_length <= 256.")
        return GeneratorSpec(
            name, "array", min_length=min_length, max_length=max_length, element=element
        )

    if kind == "struct":
        allowed = {"name", "kind", "type", "fields"}
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise TwinSpecError(f"Unknown struct generator option(s): {', '.join(unknown)}.")
        type_name = data.get("type")
        if not _valid_type_expression(type_name):
            raise TwinSpecError(f"Struct generator {name!r} needs a safe nominal or generic type expression.")
        raw_fields = data.get("fields")
        if not isinstance(raw_fields, list) or not raw_fields:
            raise TwinSpecError(f"Struct generator {name!r} needs a non-empty fields array.")
        fields: list[GeneratorSpec] = []
        names: set[str] = set()
        for index, field_data in enumerate(raw_fields, start=1):
            if not isinstance(field_data, dict):
                raise TwinSpecError(f"Struct generator {name!r} field #{index} must be an inline table.")
            field_name = field_data.get("name")
            if not isinstance(field_name, str) or not _IDENTIFIER.fullmatch(field_name):
                raise TwinSpecError(f"Struct generator {name!r} fields need Rifa'i identifier names.")
            if field_name in names:
                raise TwinSpecError(f"Struct generator {name!r} has duplicate field {field_name!r}.")
            names.add(field_name)
            if not isinstance(field_data.get("kind"), str):
                raise TwinSpecError(f"Struct field {field_name!r} needs a generator kind.")
            fields.append(_parse_generator(
                field_data, property_name, _depth=_depth + 1, _node_budget=_node_budget
            ))
        return GeneratorSpec(name, "struct", fields=tuple(fields), type_name=type_name)

    if kind == "enum":
        allowed = {"name", "kind", "type", "variants"}
        unknown = sorted(set(data) - allowed)
        if unknown:
            raise TwinSpecError(f"Unknown enum generator option(s): {', '.join(unknown)}.")
        type_name = data.get("type")
        if not _valid_type_expression(type_name):
            raise TwinSpecError(f"Enum generator {name!r} needs a safe nominal or generic type expression.")
        raw_variants = data.get("variants")
        if not isinstance(raw_variants, list) or not raw_variants:
            raise TwinSpecError(f"Enum generator {name!r} needs a non-empty variants array.")
        variants: list[VariantSpec] = []
        variant_names: set[str] = set()
        for index, variant_data in enumerate(raw_variants, start=1):
            if not isinstance(variant_data, dict) or set(variant_data) - {"name", "fields"}:
                raise TwinSpecError(f"Enum generator {name!r} variant #{index} must contain only name and fields.")
            variant_name = variant_data.get("name")
            if not isinstance(variant_name, str) or not _IDENTIFIER.fullmatch(variant_name):
                raise TwinSpecError(f"Enum generator {name!r} variants need Rifa'i identifier names.")
            if variant_name in variant_names:
                raise TwinSpecError(f"Enum generator {name!r} has duplicate variant {variant_name!r}.")
            variant_names.add(variant_name)
            raw_fields = variant_data.get("fields", [])
            if not isinstance(raw_fields, list):
                raise TwinSpecError(f"Enum variant {variant_name!r} fields must be an array.")
            parsed_fields: list[GeneratorSpec] = []
            for field_index, field_data in enumerate(raw_fields, start=1):
                if not isinstance(field_data, dict) or not isinstance(field_data.get("kind"), str):
                    raise TwinSpecError(
                        f"Enum variant {variant_name!r} field #{field_index} needs a generator kind."
                    )
                payload_generator = dict(field_data)
                payload_generator.setdefault("name", f"arg{field_index}")
                parsed_fields.append(_parse_generator(
                    payload_generator,
                    property_name,
                    _depth=_depth + 1,
                    _node_budget=_node_budget,
                ))
            variants.append(VariantSpec(variant_name, tuple(parsed_fields)))
        return GeneratorSpec(name, "enum", variants=tuple(variants), type_name=type_name)

    allowed = {"name", "kind", "min", "max", "min_length", "max_length", "alphabet"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise TwinSpecError(
            f"Unknown generator option(s) in {property_name!r}: {', '.join(unknown)}."
        )
    if not isinstance(kind, str) or kind not in {"int", "float", "bool", "string"}:
        raise TwinSpecError(
            f"Generator {name!r} in {property_name!r} has unsupported kind {kind!r}; "
            "use int, float, bool, string, array, struct, or enum."
        )

    if kind in {"int", "float"}:
        minimum = data.get("min", -100 if kind == "int" else -100.0)
        maximum = data.get("max", 100 if kind == "int" else 100.0)
        expected = int if kind == "int" else (int, float)
        if type(minimum) not in (expected if isinstance(expected, tuple) else (expected,)):
            raise TwinSpecError(f"Generator {name!r} has an invalid minimum for {kind}.")
        if type(maximum) not in (expected if isinstance(expected, tuple) else (expected,)):
            raise TwinSpecError(f"Generator {name!r} has an invalid maximum for {kind}.")
        if kind == "float":
            minimum, maximum = float(minimum), float(maximum)
            if not math.isfinite(minimum) or not math.isfinite(maximum):
                raise TwinSpecError(f"Generator {name!r} float bounds must be finite.")
        if minimum > maximum:
            raise TwinSpecError(f"Generator {name!r} minimum must not exceed maximum.")
        return GeneratorSpec(name, kind, minimum=minimum, maximum=maximum)

    if kind == "bool":
        if set(data) != {"name", "kind"}:
            raise TwinSpecError(f"Boolean generator {name!r} accepts only name and kind.")
        return GeneratorSpec(name, kind)

    min_length = data.get("min_length", 0)
    max_length = data.get("max_length", 16)
    if type(min_length) is not int or type(max_length) is not int:
        raise TwinSpecError(f"String generator {name!r} length bounds must be integers.")
    if not 0 <= min_length <= max_length <= _MAX_GENERATED_STRING:
        raise TwinSpecError(
            f"String generator {name!r} lengths must satisfy "
            f"0 <= min_length <= max_length <= {_MAX_GENERATED_STRING}."
        )
    alphabet = data.get("alphabet", "abcdefghijklmnopqrstuvwxyz0123456789")
    if not isinstance(alphabet, str) or not alphabet:
        raise TwinSpecError(f"String generator {name!r} alphabet must be a non-empty string.")
    if any(ord(char) < 32 or char == "\x00" for char in alphabet):
        raise TwinSpecError(f"String generator {name!r} alphabet cannot contain control characters.")
    return GeneratorSpec(
        name, kind, min_length=min_length, max_length=max_length, alphabet=alphabet
    )


def load_suite(path: str | Path, *, cases_override: int | None = None) -> SuiteSpec:
    """Load and validate a version-1 TwinSpec TOML suite."""
    suite_path = Path(path).resolve()
    try:
        document = tomllib.loads(suite_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise TwinSpecError(f"Could not read TwinSpec suite {suite_path}: {exc}") from exc

    metadata = document.get("twinspec", {})
    if not isinstance(metadata, dict):
        raise TwinSpecError("[twinspec] must be a TOML table.")
    if set(metadata) - {"version", "name"}:
        raise TwinSpecError("[twinspec] accepts only version and name.")
    if metadata.get("version") != 1:
        raise TwinSpecError("TwinSpec suite version must be 1.")
    suite_name = metadata.get("name", suite_path.stem)
    if not isinstance(suite_name, str) or not suite_name.strip():
        raise TwinSpecError("TwinSpec suite name must be a non-empty string.")

    raw_properties = document.get("properties")
    if not isinstance(raw_properties, list) or not raw_properties:
        raise TwinSpecError("A TwinSpec suite must define at least one [[properties]] table.")

    properties: list[PropertySpec] = []
    seen_names: set[str] = set()
    for index, raw in enumerate(raw_properties, start=1):
        if not isinstance(raw, dict):
            raise TwinSpecError(f"Property #{index} must be a TOML table.")
        allowed = {"name", "program", "source_file", "expression", "cases", "generator", "mode", "min_steps", "max_steps", "state_initial", "state_transition", "contracts"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise TwinSpecError(
                f"Unknown option(s) in property #{index}: {', '.join(unknown)}."
            )
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise TwinSpecError(f"Property #{index} needs a non-empty name.")
        if name in seen_names:
            raise TwinSpecError(f"Duplicate property name: {name!r}.")
        seen_names.add(name)

        has_program = isinstance(raw.get("program"), str)
        has_source_file = isinstance(raw.get("source_file"), str)
        if has_program == has_source_file:
            raise TwinSpecError(
                f"Property {name!r} must define exactly one of program or source_file."
            )
        if has_program:
            program = raw["program"]
            source_name = str(suite_path.with_name(f"{suite_path.stem}.{index}.rif"))
        else:
            source_path = (suite_path.parent / raw["source_file"]).resolve()
            try:
                program = source_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise TwinSpecError(
                    f"Could not read source_file for property {name!r}: {exc}"
                ) from exc
            source_name = str(source_path)

        expression = raw.get("expression")
        if not isinstance(expression, str) or not expression.strip():
            raise TwinSpecError(f"Property {name!r} needs a non-empty boolean expression.")
        mode = raw.get("mode", "property")
        if not isinstance(mode, str) or mode not in {"property", "stateful"}:
            raise TwinSpecError(f"Property {name!r} mode must be 'property' or 'stateful'.")
        min_steps = raw.get("min_steps", 1)
        max_steps = raw.get("max_steps", 16)
        if type(min_steps) is not int or type(max_steps) is not int:
            raise TwinSpecError(f"Property {name!r} min_steps and max_steps must be integers.")
        if not 1 <= min_steps <= max_steps <= 256:
            raise TwinSpecError(f"Property {name!r} step bounds must satisfy 1 <= min_steps <= max_steps <= 256.")
        state_initial = raw.get("state_initial")
        state_transition = raw.get("state_transition", "")
        structured_state = isinstance(state_initial, dict)
        state_fields: set[str] = set()
        if mode == "stateful":
            if structured_state:
                if not state_initial or len(state_initial) > 32:
                    raise TwinSpecError(
                        f"Stateful property {name!r} structured state needs 1 to 32 fields."
                    )
                for field_name, field_value in state_initial.items():
                    if not isinstance(field_name, str) or not _IDENTIFIER.fullmatch(field_name):
                        raise TwinSpecError(
                            f"Stateful property {name!r} has an invalid state field name."
                        )
                    if type(field_value) not in {int, float} or (
                        isinstance(field_value, float) and not math.isfinite(field_value)
                    ):
                        raise TwinSpecError(
                            f"State field {field_name!r} must start with a finite number."
                        )
                state_fields = set(state_initial)
                if not isinstance(state_transition, dict) or set(state_transition) != state_fields:
                    raise TwinSpecError(
                        f"Structured state_transition must define exactly these fields: "
                        + ", ".join(sorted(state_fields)) + "."
                    )
                for field_name, transition in state_transition.items():
                    if not isinstance(transition, str) or not transition.strip():
                        raise TwinSpecError(
                            f"State transition for {field_name!r} must be a non-empty expression."
                        )
            else:
                if type(state_initial) not in {int, float} or isinstance(state_initial, bool):
                    raise TwinSpecError(
                        f"Stateful property {name!r} needs a numeric or structured state_initial."
                    )
                if isinstance(state_initial, float) and not math.isfinite(state_initial):
                    raise TwinSpecError(f"Stateful property {name!r} state_initial must be finite.")
                if not isinstance(state_transition, str) or not state_transition.strip():
                    raise TwinSpecError(f"Stateful property {name!r} needs a safe state_transition expression.")
        elif "state_initial" in raw or "state_transition" in raw:
            raise TwinSpecError(f"Property {name!r} state model fields are only valid when mode='stateful'.")

        raw_generators = raw.get("generator")
        if not isinstance(raw_generators, list) or not raw_generators:
            raise TwinSpecError(
                f"Property {name!r} must define at least one [[properties.generator]] table."
            )
        generator_node_budget = [0]
        generators = tuple(
            _parse_generator(item, name, _node_budget=generator_node_budget)
            for item in raw_generators
        )
        generator_names = [item.name for item in generators]
        if len(generator_names) != len(set(generator_names)):
            raise TwinSpecError(f"Property {name!r} has duplicate generator names.")

        raw_contracts = raw.get("contracts", [])
        if not isinstance(raw_contracts, list) or len(raw_contracts) > 32:
            raise TwinSpecError(f"Property {name!r} contracts must be an array with at most 32 entries.")
        contracts: list[ContractSpec] = []
        contract_names: set[str] = set()
        for contract_index, contract_data in enumerate(raw_contracts, start=1):
            if not isinstance(contract_data, dict):
                raise TwinSpecError(f"Contract #{contract_index} in {name!r} must be a TOML table.")
            unknown_contract_options = sorted(set(contract_data) - {"name", "kind", "expression"})
            if unknown_contract_options:
                raise TwinSpecError(
                    f"Unknown option(s) in contract #{contract_index} of {name!r}: "
                    + ", ".join(unknown_contract_options) + "."
                )
            contract_name = contract_data.get("name")
            contract_kind = contract_data.get("kind")
            contract_expression = contract_data.get("expression")
            if not isinstance(contract_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", contract_name):
                raise TwinSpecError(f"Contract #{contract_index} in {name!r} needs a short identifier name.")
            if contract_name in contract_names:
                raise TwinSpecError(f"Property {name!r} has duplicate contract name {contract_name!r}.")
            contract_names.add(contract_name)
            if contract_kind not in {"precondition", "postcondition", "invariant"}:
                raise TwinSpecError(
                    f"Contract {contract_name!r} kind must be precondition, postcondition, or invariant."
                )
            if not isinstance(contract_expression, str) or not contract_expression.strip() or len(contract_expression) > 1024:
                raise TwinSpecError(f"Contract {contract_name!r} needs a non-empty expression of at most 1024 characters.")
            if contract_kind == "precondition" and mode != "stateful":
                raise TwinSpecError(f"Precondition {contract_name!r} is only valid for stateful properties.")
            contract_placeholders = set(_PLACEHOLDER.findall(contract_expression))
            contract_available = set(generator_names)
            if mode == "stateful":
                if structured_state:
                    contract_available.update(
                        {f"state_{field}" for field in state_fields}
                        | {f"model_{field}" for field in state_fields}
                    )
                else:
                    contract_available.update({"state", "model"})
            missing_contract_values = sorted(contract_placeholders - contract_available)
            if missing_contract_values:
                raise TwinSpecError(
                    f"Contract {contract_name!r} references undefined value(s): "
                    + ", ".join(missing_contract_values) + "."
                )
            if contract_kind == "precondition":
                model_placeholders = (
                    {f"model_{field}" for field in state_fields}
                    if structured_state else {"model"}
                )
                if contract_placeholders.intersection(model_placeholders):
                    raise TwinSpecError(
                        f"Precondition {contract_name!r} must use pre-operation state, not post-operation model values."
                    )
                state_placeholders = (
                    {f"state_{field}" for field in state_fields}
                    if structured_state else {"state"}
                )
                non_scalar = sorted(
                    item for item in contract_placeholders - state_placeholders
                    if item in {generator.name for generator in generators}
                    and next(generator for generator in generators if generator.name == item).kind
                    not in {"int", "float", "bool"}
                )
                if non_scalar:
                    raise TwinSpecError(
                        f"Precondition {contract_name!r} supports only numeric/boolean generator values: "
                        + ", ".join(non_scalar) + "."
                    )
                _validate_precondition_expression(contract_expression, contract_available)
            contracts.append(ContractSpec(contract_name, contract_kind, contract_expression))

        if mode == "stateful":
            reserved = {"state", "model", "_twinspec_skipped", "_twinspec_preconditions"}
            if structured_state:
                reserved.update(
                    {f"state_{field}" for field in state_fields}
                    | {f"model_{field}" for field in state_fields}
                )
            reserved_names = sorted(set(generator_names) & reserved)
            if reserved_names:
                raise TwinSpecError(
                    f"Stateful property {name!r} reserves generator name(s): "
                    + ", ".join(reserved_names) + "."
                )
            if structured_state:
                state_environment_names = {f"state_{field}" for field in state_fields}
                transition_names: set[str] = set()
                for transition in state_transition.values():
                    transition_names.update(_state_transition_names(transition))
            else:
                state_environment_names = {"state"}
                transition_names = _state_transition_names(state_transition)
            unknown_transition_names = sorted(
                transition_names - state_environment_names - set(generator_names)
            )
            if unknown_transition_names:
                raise TwinSpecError(
                    f"State transition in {name!r} references unknown value(s): "
                    + ", ".join(unknown_transition_names) + "."
                )
            generator_by_name = {item.name: item for item in generators}
            non_numeric_names = sorted(
                item for item in transition_names
                if item in generator_by_name
                and generator_by_name[item].kind not in {"int", "float"}
            )
            if non_numeric_names:
                raise TwinSpecError(
                    "Numeric state_transition cannot use non-numeric generator(s): "
                    + ", ".join(non_numeric_names) + "."
                )
        placeholders = set(_PLACEHOLDER.findall(expression))
        available_names = set(generator_names)
        if mode == "stateful":
            if structured_state:
                model_names = {f"model_{field}" for field in state_fields}
                available_names.update(
                    {f"state_{field}" for field in state_fields} | model_names
                )
                if not placeholders.intersection(model_names):
                    raise TwinSpecError(
                        f"Stateful property {name!r} expression must assert against at least one generated model field."
                    )
            else:
                available_names.update({"state", "model"})
                if "model" not in placeholders:
                    raise TwinSpecError(f"Stateful property {name!r} expression must assert against the generated {{model}} state.")
        missing = sorted(placeholders - available_names)
        unused = sorted(set(generator_names) - placeholders)
        if missing:
            raise TwinSpecError(
                f"Property {name!r} references undefined generator(s): {', '.join(missing)}."
            )
        if unused:
            raise TwinSpecError(
                f"Property {name!r} has unused generator(s): {', '.join(unused)}."
            )

        configured_cases = _positive_integer(
            raw.get("cases", 100), f"cases for property {name!r}"
        )
        count = cases_override if cases_override is not None else configured_cases
        count = _positive_integer(count, f"case count for property {name!r}")
        if mode == "stateful" and count > 1_000:
            raise TwinSpecError(f"Stateful property {name!r} is limited to 1000 independent sequences per run.")
        if mode == "property" and ("min_steps" in raw or "max_steps" in raw):
            raise TwinSpecError(f"Property {name!r} step bounds are only valid when mode='stateful'.")
        properties.append(
            PropertySpec(
                name, program, source_name, expression, count, generators,
                mode=mode, min_steps=min_steps, max_steps=max_steps,
                state_initial=state_initial,
                state_transition=state_transition,
                contracts=tuple(contracts),
            )
        )

    return SuiteSpec(suite_path, suite_name, tuple(properties))



def _precondition_python_source(expression: str) -> str:
    """Translate TwinSpec placeholders and Rifa'i boolean operators for safe parsing."""
    source = _PLACEHOLDER.sub(
        lambda match: f"__twinspec_{match.group(1)}", expression
    )
    source = re.sub(r"\s*&&\s*", " and ", source)
    source = re.sub(r"\s*\|\|\s*", " or ", source)
    source = re.sub(r"(?<![=!<>])!(?!=)", " not ", source)
    source = re.sub(r"\btrue\b", "True", source, flags=re.IGNORECASE)
    source = re.sub(r"\bfalse\b", "False", source, flags=re.IGNORECASE)
    return source.strip()


@lru_cache(maxsize=256)
def _precondition_tree(expression: str) -> ast.Expression:
    if len(expression) > 512:
        raise TwinSpecError("Precondition expression is limited to 512 characters.")
    try:
        tree = ast.parse(_precondition_python_source(expression), mode="eval")
    except SyntaxError as exc:
        raise TwinSpecError(f"Invalid precondition expression: {exc.msg}.") from exc
    allowed_nodes = (
        ast.Expression, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.Compare,
        ast.Name, ast.Constant, ast.Add, ast.Sub, ast.Mult, ast.Div,
        ast.FloorDiv, ast.Mod, ast.UAdd, ast.USub, ast.And, ast.Or, ast.Not,
        ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Load,
    )
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise TwinSpecError(
                "Preconditions support only placeholders, numeric/boolean constants, "
                "arithmetic, comparisons, and boolean and/or/not; calls and attribute access are forbidden."
            )
        if isinstance(node, ast.Constant) and (
            type(node.value) not in {int, float, bool}
            or (isinstance(node.value, float) and not math.isfinite(node.value))
        ):
            raise TwinSpecError("Precondition constants must be finite numbers or booleans.")
    return tree


def _validate_precondition_expression(expression: str, available_names: set[str]) -> None:
    tree = _precondition_tree(expression)
    allowed_names = {f"__twinspec_{name}" for name in available_names}
    unknown = sorted(
        node.id for node in ast.walk(tree)
        if isinstance(node, ast.Name) and node.id not in allowed_names
    )
    if unknown:
        raise TwinSpecError(
            "Preconditions must reference declared placeholders; unknown name(s): "
            + ", ".join(unknown) + "."
        )


def _evaluate_precondition_node(node: ast.AST, values: dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _evaluate_precondition_node(node.body, values)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        name = node.id.removeprefix("__twinspec_")
        if name not in values:
            raise TwinSpecError(f"Precondition value {name!r} is unavailable.")
        value = values[name]
        if type(value) not in {int, float, bool}:
            raise TwinSpecError(f"Precondition value {name!r} is not numeric or boolean.")
        return value
    if isinstance(node, ast.UnaryOp):
        value = _evaluate_precondition_node(node.operand, values)
        if isinstance(node.op, ast.Not):
            if type(value) is not bool:
                raise TwinSpecError("The not operator in a precondition requires a boolean.")
            return not value
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for item in node.values:
                value = _evaluate_precondition_node(item, values)
                if type(value) is not bool:
                    raise TwinSpecError("Precondition and/or operands must be boolean.")
                if not value:
                    return False
            return True
        for item in node.values:
            value = _evaluate_precondition_node(item, values)
            if type(value) is not bool:
                raise TwinSpecError("Precondition and/or operands must be boolean.")
            if value:
                return True
        return False
    if isinstance(node, ast.BinOp):
        left = _evaluate_precondition_node(node.left, values)
        right = _evaluate_precondition_node(node.right, values)
        try:
            if isinstance(node.op, ast.Add):
                result = left + right
            elif isinstance(node.op, ast.Sub):
                result = left - right
            elif isinstance(node.op, ast.Mult):
                result = left * right
            elif isinstance(node.op, ast.Div):
                result = left / right
            elif isinstance(node.op, ast.FloorDiv):
                result = left // right
            elif isinstance(node.op, ast.Mod):
                result = left % right
            else:
                raise TwinSpecError("Unsupported precondition arithmetic operator.")
        except (ArithmeticError, OverflowError, TypeError) as exc:
            raise TwinSpecError(f"Precondition could not be evaluated: {exc}") from exc
        if type(result) is int and result.bit_length() > 1_000_000:
            raise TwinSpecError("Precondition arithmetic exceeded the model integer bit limit.")
        if type(result) is float and not math.isfinite(result):
            raise TwinSpecError("Precondition arithmetic produced a non-finite value.")
        return result
    if isinstance(node, ast.Compare):
        left = _evaluate_precondition_node(node.left, values)
        for operator_node, comparator in zip(node.ops, node.comparators):
            right = _evaluate_precondition_node(comparator, values)
            try:
                if isinstance(operator_node, ast.Eq):
                    matched = left == right
                elif isinstance(operator_node, ast.NotEq):
                    matched = left != right
                elif isinstance(operator_node, ast.Lt):
                    matched = left < right
                elif isinstance(operator_node, ast.LtE):
                    matched = left <= right
                elif isinstance(operator_node, ast.Gt):
                    matched = left > right
                elif isinstance(operator_node, ast.GtE):
                    matched = left >= right
                else:
                    raise TwinSpecError("Unsupported precondition comparison operator.")
            except TypeError as exc:
                raise TwinSpecError(f"Precondition comparison failed: {exc}") from exc
            if not matched:
                return False
            left = right
        return True
    raise TwinSpecError("Unsupported precondition expression node.")


def _evaluate_precondition(expression: str, values: dict[str, Any]) -> bool:
    result = _evaluate_precondition_node(_precondition_tree(expression), values)
    if type(result) is not bool:
        raise TwinSpecError("A precondition expression must evaluate to a boolean.")
    return result



def _state_transition_names(expression: str) -> set[str]:
    """Validate a deliberately small arithmetic model language using Python's AST."""
    if len(expression) > 512:
        raise TwinSpecError("state_transition expression is limited to 512 characters.")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise TwinSpecError(f"Invalid state_transition expression: {exc.msg}.") from exc
    allowed_nodes = (
        ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Constant,
        ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
        ast.UAdd, ast.USub, ast.Load,
    )
    for node in ast.walk(tree):
        if not isinstance(node, allowed_nodes):
            raise TwinSpecError(
                "state_transition supports only numeric names, constants, unary signs, "
                "and +, -, *, /, //, % operators."
            )
        if isinstance(node, ast.Constant) and (
            type(node.value) not in {int, float}
            or (isinstance(node.value, float) and not math.isfinite(node.value))
        ):
            raise TwinSpecError("state_transition constants must be finite numbers.")
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def _evaluate_numeric_node(node: ast.AST, values: dict[str, int | float]) -> int | float:
    if isinstance(node, ast.Expression):
        return _evaluate_numeric_node(node.body, values)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.UnaryOp):
        value = _evaluate_numeric_node(node.operand, values)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp):
        left = _evaluate_numeric_node(node.left, values)
        right = _evaluate_numeric_node(node.right, values)
        try:
            if isinstance(node.op, ast.Add):
                result = left + right
            elif isinstance(node.op, ast.Sub):
                result = left - right
            elif isinstance(node.op, ast.Mult):
                result = left * right
            elif isinstance(node.op, ast.Div):
                result = left / right
            elif isinstance(node.op, ast.FloorDiv):
                result = left // right
            elif isinstance(node.op, ast.Mod):
                result = left % right
            else:
                raise TwinSpecError("Unsupported state_transition operator.")
        except (ArithmeticError, OverflowError) as exc:
            raise TwinSpecError(f"state_transition could not be evaluated: {exc}") from exc
        return result
    raise TwinSpecError("Unsupported node in state_transition expression.")


def _apply_state_model(
    property_spec: PropertySpec,
    sequence: Sequence[dict[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Recompute scalar or multi-field reference state for guarded command sequences."""
    if property_spec.state_initial is None or not property_spec.state_transition:
        raise TwinSpecError(f"Stateful property {property_spec.name!r} has no reference state model.")
    structured = isinstance(property_spec.state_initial, dict)
    state_environment_names = (
        {f"state_{field}" for field in property_spec.state_initial}
        if structured else set()
    )
    if structured:
        state: dict[str, int | float] = dict(property_spec.state_initial)
        transition_trees = {
            field: ast.parse(expression, mode="eval")
            for field, expression in property_spec.state_transition.items()
        }
    else:
        state = property_spec.state_initial
        transition_tree = ast.parse(property_spec.state_transition, mode="eval")
    preconditions = tuple(
        item for item in property_spec.contracts if item.kind == "precondition"
    )
    result: list[dict[str, Any]] = []
    for raw_step in sequence:
        step = {
            name: value for name, value in raw_step.items()
            if name not in {"state", "model", "_twinspec_skipped", "_twinspec_preconditions"}
            and (
                not structured
                or not name.startswith(("state_", "model_"))
            )
        }
        if structured:
            step.update({f"state_{field}": value for field, value in state.items()})
            environment: dict[str, int | float] = {
                f"state_{field}": value for field, value in state.items()
            }
        else:
            step["state"] = state
            environment = {"state": state}
        for name, value in step.items():
            if structured and name in state_environment_names:
                continue
            if type(value) not in {int, float}:
                # Non-numeric generated inputs can be used by Rifa'i assertions,
                # but never enter the arithmetic reference model.
                continue
            environment[name] = value

        guard_results = tuple(
            _evaluate_precondition(contract.expression, step)
            for contract in preconditions
        )
        skipped = not all(guard_results)
        if structured:
            next_state = dict(state)
            if not skipped:
                try:
                    for field, tree in transition_trees.items():
                        value = _evaluate_numeric_node(tree, environment)
                        if type(value) is int and value.bit_length() > 1_000_000:
                            raise TwinSpecError(
                                f"state_transition field {field!r} exceeded the model integer bit limit."
                            )
                        if type(value) is float and not math.isfinite(value):
                            raise TwinSpecError(
                                f"state_transition field {field!r} produced a non-finite value."
                            )
                        next_state[field] = value
                except KeyError as exc:
                    raise TwinSpecError(
                        f"state_transition references unavailable numeric value {exc.args[0]!r}."
                    ) from exc
            step.update({f"model_{field}": value for field, value in next_state.items()})
        else:
            next_state = state
            if not skipped:
                try:
                    next_state = _evaluate_numeric_node(transition_tree, environment)
                except KeyError as exc:
                    raise TwinSpecError(
                        f"state_transition references unavailable numeric value {exc.args[0]!r}."
                    ) from exc
                if type(next_state) is int and next_state.bit_length() > 1_000_000:
                    raise TwinSpecError("state_transition exceeded the model integer bit limit.")
                if type(next_state) is float and not math.isfinite(next_state):
                    raise TwinSpecError("state_transition produced a non-finite model state.")
            step["model"] = next_state

        step["_twinspec_preconditions"] = guard_results
        step["_twinspec_skipped"] = skipped
        state = next_state
        result.append(step)
    return tuple(result)


def _generate_value(generator: GeneratorSpec, rng: random.Random) -> Any:
    if generator.kind == "int":
        return rng.randint(int(generator.minimum), int(generator.maximum))
    if generator.kind == "float":
        return rng.uniform(float(generator.minimum), float(generator.maximum))
    if generator.kind == "bool":
        return bool(rng.getrandbits(1))
    if generator.kind == "string":
        length = rng.randint(generator.min_length, generator.max_length)
        return "".join(rng.choice(generator.alphabet) for _ in range(length))
    if generator.kind == "array":
        if generator.element is None:
            raise TwinSpecError(f"Array generator {generator.name!r} has no element domain.")
        length = rng.randint(generator.min_length, generator.max_length)
        return [_generate_value(generator.element, rng) for _ in range(length)]
    if generator.kind == "struct":
        return ConstructorValue(
            generator.type_name,
            tuple(_generate_value(field, rng) for field in generator.fields),
        )
    if generator.kind == "enum":
        variant = rng.choice(generator.variants)
        return ConstructorValue(
            generator.type_name,
            tuple(_generate_value(field, rng) for field in variant.fields),
            variant=variant.name,
        )
    raise TwinSpecError(f"Unsupported generator kind {generator.kind!r}.")


def _value_to_json(value: Any) -> Any:
    if isinstance(value, ConstructorValue):
        return {
            "$type": value.type_name,
            "$variant": value.variant,
            "arguments": [_value_to_json(item) for item in value.arguments],
        }
    if isinstance(value, list):
        return [_value_to_json(item) for item in value]
    if isinstance(value, tuple):
        return [_value_to_json(item) for item in value]
    return value


def _inputs_to_json(values: Any) -> Any:
    if isinstance(values, dict):
        return {
            name: _inputs_to_json(value) if isinstance(value, (dict, list, tuple)) else _value_to_json(value)
            for name, value in values.items()
            if name not in {"_twinspec_skipped", "_twinspec_preconditions"}
        }
    if isinstance(values, (list, tuple)):
        return [_inputs_to_json(item) if isinstance(item, (dict, list, tuple)) else _value_to_json(item) for item in values]
    return _value_to_json(values)

def generate_inputs(
    property_spec: PropertySpec, *, seed: int
) -> tuple[dict[str, Any], ...]:
    """Generate stable inputs independent of Python's randomized hash seed."""
    digest = hashlib.sha256(property_spec.name.encode("utf-8")).digest()
    property_seed = seed ^ int.from_bytes(digest[:8], "big")
    rng = random.Random(property_seed)
    if property_spec.mode != "property":
        raise TwinSpecError("generate_inputs() only applies to stateless property specifications.")
    return tuple(
        {
            generator.name: _generate_value(generator, rng)
            for generator in property_spec.generators
        }
        for _ in range(property_spec.cases)
    )


def generate_sequences(
    property_spec: PropertySpec, *, seed: int
) -> tuple[tuple[dict[str, Any], ...], ...]:
    """Generate independent deterministic command sequences for stateful properties."""
    if property_spec.mode != "stateful":
        raise TwinSpecError("generate_sequences() requires mode='stateful'.")
    digest = hashlib.sha256(property_spec.name.encode("utf-8")).digest()
    property_seed = seed ^ int.from_bytes(digest[:8], "big")
    rng = random.Random(property_seed)
    sequences = []
    for _ in range(property_spec.cases):
        length = rng.randint(property_spec.min_steps, property_spec.max_steps)
        raw_sequence = tuple(
            {
                generator.name: _generate_value(generator, rng)
                for generator in property_spec.generators
            }
            for _ in range(length)
        )
        sequences.append(_apply_state_model(property_spec, raw_sequence))
    return tuple(sequences)


def _rifai_string(value: str) -> str:
    replacements = {
        "\\": "\\\\",
        '"': '\\"',
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
    }
    return '"' + "".join(replacements.get(char, char) for char in value) + '"'


def _literal(value: Any) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        rendered = format(Decimal(repr(value)), "f")
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        else:
            rendered += ".0"
        return rendered
    if isinstance(value, str):
        return _rifai_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_literal(item) for item in value) + "]"
    if isinstance(value, ConstructorValue):
        name = value.type_name
        if value.variant:
            name += "." + value.variant
        if value.arguments:
            return name + "(" + ", ".join(_literal(item) for item in value.arguments) + ")"
        return name
    raise TwinSpecError(f"Cannot render generated value of type {type(value).__name__}.")


def _render_template(
    expression: str,
    values: dict[str, Any],
) -> str:
    """Substitute only explicitly declared TwinSpec placeholders."""
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise TwinSpecError(f"No generated value was provided for {name!r}.")
        return _literal(values[name])

    return _PLACEHOLDER.sub(replace, expression)


def render_expression(
    property_spec: PropertySpec, values: dict[str, Any]
) -> str:
    """Render the primary property expression for one generated case."""
    return _render_template(property_spec.expression, values)


_PASS_MARKER = "__RIFAI_TWINSPEC_PROPERTY_PASS__"
_FAIL_MARKER = "__RIFAI_TWINSPEC_PROPERTY_FAIL__"
_SKIP_MARKER = "__RIFAI_TWINSPEC_PROPERTY_SKIP__"


def _is_marker(line: str) -> bool:
    return (
        line in {_PASS_MARKER, _FAIL_MARKER, _SKIP_MARKER}
        or line.startswith(_FAIL_MARKER + ":")
    )


def _contract_check_names(property_spec: PropertySpec) -> tuple[str, ...]:
    preconditions = [
        f"precondition:{item.name}"
        for item in property_spec.contracts if item.kind == "precondition"
    ]
    postconditions = [
        f"postcondition:{item.name}"
        for item in property_spec.contracts if item.kind == "postcondition"
    ]
    invariants = [
        f"invariant:{item.name}"
        for item in property_spec.contracts if item.kind == "invariant"
    ]
    return tuple(preconditions + ["property"] + postconditions + invariants)


def _append_check(lines: list[str], expression: str, check_index: int) -> None:
    failure_marker = f"{_FAIL_MARKER}:{check_index:04d}"
    lines.extend((
        f"if ({expression}) {{",
        f"    print({_rifai_string(_PASS_MARKER)});",
        "} else {",
        f"    print({_rifai_string(failure_marker)});",
        "}",
    ))


def _append_skip(lines: list[str]) -> None:
    lines.append(f"print({_rifai_string(_SKIP_MARKER)});")


def render_program(
    property_spec: PropertySpec,
    cases: Sequence[dict[str, Any]],
) -> str:
    """Append a property assertion and its postcondition/invariant checks per case."""
    lines = [property_spec.program.rstrip(), "", "// Generated by Rifa'i TwinSpec."]
    postconditions = [
        item for item in property_spec.contracts if item.kind == "postcondition"
    ]
    invariants = [
        item for item in property_spec.contracts if item.kind == "invariant"
    ]
    for values in cases:
        check_index = 0
        _append_check(lines, render_expression(property_spec, values), check_index)
        check_index += 1
        for contract in postconditions + invariants:
            _append_check(
                lines,
                _render_template(contract.expression, values),
                check_index,
            )
            check_index += 1
    return "\n".join(lines) + "\n"


def render_stateful_program(
    property_spec: PropertySpec,
    sequence: Sequence[dict[str, Any]],
) -> str:
    """Render guarded stateful steps and ordered post-operation contract checks."""
    if property_spec.mode != "stateful":
        raise TwinSpecError("render_stateful_program() requires mode='stateful'.")
    if not property_spec.min_steps <= len(sequence) <= property_spec.max_steps:
        raise TwinSpecError("Stateful sequence length is outside the configured step bounds.")

    normalized = _apply_state_model(property_spec, sequence)
    preconditions = [
        item for item in property_spec.contracts if item.kind == "precondition"
    ]
    postconditions = [
        item for item in property_spec.contracts if item.kind == "postcondition"
    ]
    invariants = [
        item for item in property_spec.contracts if item.kind == "invariant"
    ]
    lines = [
        property_spec.program.rstrip(),
        "",
        "// Generated by Rifa'i TwinSpec model-based contract runner.",
    ]
    for step_index, values in enumerate(normalized):
        lines.append(f"// Stateful sequence step {step_index + 1}.")
        check_index = 0
        guard_results = tuple(values.get("_twinspec_preconditions", ()))
        for contract_index, contract in enumerate(preconditions):
            expression = _render_template(contract.expression, values)
            expected = guard_results[contract_index] if contract_index < len(guard_results) else True
            if not expected:
                expression = f"({expression}) == false"
            _append_check(lines, expression, check_index)
            check_index += 1

        skipped = bool(values.get("_twinspec_skipped", False))
        if skipped:
            _append_skip(lines)
            check_index += 1
            for _ in postconditions:
                _append_skip(lines)
                check_index += 1
        else:
            _append_check(
                lines,
                render_expression(property_spec, values),
                check_index,
            )
            check_index += 1
            for contract in postconditions:
                _append_check(
                    lines,
                    _render_template(contract.expression, values),
                    check_index,
                )
                check_index += 1
        for contract in invariants:
            _append_check(
                lines,
                _render_template(contract.expression, values),
                check_index,
            )
            check_index += 1
    return "\n".join(lines) + "\n"


def _error_text(diagnostics: Sequence[Any]) -> str:
    return "\n".join(
        str(getattr(item, "message", item)) for item in diagnostics
    )


def _run_targets(
    source: str,
    source_name: str,
    targets: tuple[str, ...],
    *,
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
) -> tuple[ExecutionOutcome, ...] | str:
    """Compile once, then execute the exact same verified IR on selected targets."""
    compilation = Compiler().compile(source, source_name=source_name)
    if not compilation.is_success or compilation.ir_module is None or compilation.module is None:
        return "Compilation failed:\n" + _error_text(compilation.diagnostics)

    outcomes: list[ExecutionOutcome] = []
    for target in targets:
        if target == "vm":
            try:
                result = VirtualMachine(
                    max_steps=max_steps,
                    allow_file_io=False,
                    enable_superinstructions=False,
                ).execute(compilation.module)
                outcomes.append(ExecutionOutcome("vm", True, tuple(result.output)))
            except (VMRuntimeError, BytecodeValidationError) as exc:
                outcomes.append(ExecutionOutcome("vm", False, error=str(exc)))
            continue

        with tempfile.TemporaryDirectory(prefix="rifai-twinspec-") as folder:
            executable = Path(folder) / ("program.exe" if sys.platform == "win32" else "program")
            try:
                build = NativeCompiler(
                    compile_timeout=compile_timeout,
                    allow_file_io=False,
                    max_steps=max_steps,
                ).compile(
                    compilation.ir_module,
                    executable,
                    compiler=compiler,
                    optimization=2,
                )
            except (NativeBackendError, OSError, ValueError) as exc:
                outcomes.append(
                    ExecutionOutcome("native", False, error=f"native compilation failed: {exc}")
                )
                continue

            try:
                completed = subprocess.run(
                    [str(build.executable_path)],
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=run_timeout,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                outcomes.append(
                    ExecutionOutcome("native", False, error=f"native execution failed: {exc}")
                )
                continue

            output = tuple(
                completed.stdout.replace("\r\n", "\n").replace("\r", "\n").splitlines()
            )
            if completed.returncode != 0:
                detail = completed.stderr.strip() or (
                    f"native process exited with code {completed.returncode}"
                )
                outcomes.append(
                    ExecutionOutcome("native", False, output, f"native runtime failed: {detail}")
                )
            else:
                outcomes.append(ExecutionOutcome("native", True, output))

    return tuple(outcomes)

def _find_failures(
    outcomes: tuple[ExecutionOutcome, ...] | str,
    case_count: int,
    check_names: Sequence[str] = ("property",),
) -> tuple[dict[str, Any], ...]:
    if isinstance(outcomes, str):
        return ({"index": 0, "reason": outcomes},)
    checks = tuple(check_names) or ("property",)
    checks_per_case = len(checks)
    unsuccessful = [item for item in outcomes if not item.success]
    if unsuccessful:
        errors = "; ".join(f"{item.backend}: {item.error}" for item in unsuccessful)
        return ({"index": 0, "reason": "Execution failed: " + errors},)

    by_backend = {item.backend: item.output for item in outcomes}
    markers = {
        backend: tuple(line for line in output if _is_marker(line))
        for backend, output in by_backend.items()
    }
    failures: dict[int, dict[str, Any]] = {}

    for case_index in range(case_count):
        details: list[str] = []
        contract_failures: list[dict[str, Any]] = []
        check_markers: dict[str, dict[str, str]] = {}
        for check_index, check_name in enumerate(checks):
            marker_index = case_index * checks_per_case + check_index
            values = {
                backend: (
                    marker_stream[marker_index]
                    if marker_index < len(marker_stream)
                    else "<missing check marker>"
                )
                for backend, marker_stream in markers.items()
            }
            check_markers[check_name] = values
            failed_values = {
                backend: value for backend, value in values.items()
                if value != _PASS_MARKER and value != _SKIP_MARKER
            }
            if failed_values:
                if check_name == "property":
                    details.append("property expression failed")
                else:
                    details.append(f"{check_name.replace(':', ' ')} failed")
                    contract_failures.append({
                        "check": check_name,
                        "markers": failed_values,
                    })
            if len(set(values.values())) > 1:
                details.append(f"backend check markers differ for {check_name}")

        if details:
            entry: dict[str, Any] = {
                "index": case_index,
                "reason": "; ".join(dict.fromkeys(details)),
                "check_markers": check_markers,
            }
            if contract_failures:
                entry["contract_failures"] = contract_failures
            entry["property_markers"] = {
                backend: marker_stream[case_index * checks_per_case]
                if case_index * checks_per_case < len(marker_stream)
                else "<missing property marker>"
                for backend, marker_stream in markers.items()
            }
            failures[case_index] = entry

    # Compare complete observable output too, including ordinary user output.
    if len(by_backend) > 1:
        reference_backend = next(iter(by_backend))
        reference_output = by_backend[reference_backend]
        for backend, output in by_backend.items():
            if backend == reference_backend or output == reference_output:
                continue
            divergence = 0
            limit = min(len(reference_output), len(output))
            while divergence < limit and reference_output[divergence] == output[divergence]:
                divergence += 1
            markers_before = sum(1 for line in reference_output[:divergence] if _is_marker(line))
            case_index = min(markers_before // checks_per_case, max(0, case_count - 1))
            entry = failures.setdefault(
                case_index,
                {
                    "index": case_index,
                    "reason": "",
                    "property_markers": {
                        name: (
                            marker_stream[case_index * checks_per_case]
                            if case_index * checks_per_case < len(marker_stream)
                            else "<missing property marker>"
                        )
                        for name, marker_stream in markers.items()
                    },
                },
            )
            detail = (
                f"backend outputs differ ({reference_backend} vs {backend}) "
                f"at output line {divergence + 1}"
            )
            entry["reason"] = (entry["reason"] + "; " if entry["reason"] else "") + detail
            entry["outputs"] = {
                reference_backend: reference_output[max(0, divergence - 1):divergence + 2],
                backend: output[max(0, divergence - 1):divergence + 2],
            }

    expected_markers = case_count * checks_per_case
    for backend, marker_stream in markers.items():
        if len(marker_stream) != expected_markers:
            index = min(len(marker_stream) // checks_per_case, max(0, case_count - 1))
            entry = failures.setdefault(
                index,
                {
                    "index": index,
                    "reason": "",
                    "property_markers": {
                        name: (
                            marker_stream[index * checks_per_case]
                            if index * checks_per_case < len(marker_stream)
                            else "<missing property marker>"
                        )
                        for name, marker_stream in markers.items()
                    },
                },
            )
            detail = (
                f"{backend} emitted {len(marker_stream)} check marker(s), "
                f"expected {expected_markers}"
            )
            entry["reason"] = (entry["reason"] + "; " if entry["reason"] else "") + detail

    return tuple(failures[index] for index in sorted(failures))


def _single_case_fails(
    property_spec: PropertySpec,
    values: dict[str, int | float | bool | str],
    targets: tuple[str, ...],
    *,
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
) -> bool:
    source = render_program(property_spec, [values])
    outcomes = _run_targets(
        source, property_spec.source_name, targets,
        compiler=compiler, compile_timeout=compile_timeout,
        run_timeout=run_timeout, max_steps=max_steps,
    )
    return bool(_find_failures(outcomes, 1, _contract_check_names(property_spec)))


def _single_stateful_sequence_fails(
    property_spec: PropertySpec,
    sequence: Sequence[dict[str, Any]],
    targets: tuple[str, ...],
    *,
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
) -> bool:
    source = render_stateful_program(property_spec, sequence)
    outcomes = _run_targets(
        source, property_spec.source_name, targets,
        compiler=compiler, compile_timeout=compile_timeout,
        run_timeout=run_timeout, max_steps=max_steps,
    )
    return bool(_find_failures(outcomes, len(sequence), _contract_check_names(property_spec)))


def minimize_stateful_sequence(
    property_spec: PropertySpec,
    original: Sequence[dict[str, Any]],
    targets: tuple[str, ...],
    *,
    compiler: str | None = None,
    compile_timeout: int = 120,
    run_timeout: float = 10.0,
    max_steps: int = 1_000_000,
    budget: int = 64,
) -> tuple[dict[str, Any], ...]:
    """Shrink a failing command sequence and its arguments within a fixed budget."""
    if type(budget) is not int or budget < 0:
        raise TwinSpecError("minimize budget must be a non-negative integer.")
    current = list(_apply_state_model(property_spec, original))
    attempts = 0
    changed = True
    while changed and attempts < budget:
        changed = False

        # First reduce sequence length using deterministic chunk deletion.
        if len(current) > property_spec.min_steps:
            widths = sorted({
                max(1, len(current) // 2),
                max(1, len(current) // 4),
                1,
            }, reverse=True)
            for width in widths:
                for start in range(0, len(current) - width + 1):
                    if attempts >= budget:
                        break
                    candidate = current[:start] + current[start + width:]
                    if len(candidate) < property_spec.min_steps:
                        continue
                    candidate = list(_apply_state_model(property_spec, candidate))
                    attempts += 1
                    if _single_stateful_sequence_fails(
                        property_spec, candidate, targets,
                        compiler=compiler, compile_timeout=compile_timeout,
                        run_timeout=run_timeout, max_steps=max_steps,
                    ):
                        current = candidate
                        changed = True
                        break
                if changed or attempts >= budget:
                    break
        if changed or attempts >= budget:
            continue

        # Then simplify operation arguments, including arrays and nominal values.
        for step_index, step in enumerate(current):
            for generator in property_spec.generators:
                for smaller in _shrink_candidates(generator, step[generator.name]):
                    if attempts >= budget:
                        break
                    candidate = [dict(item) for item in current]
                    candidate[step_index][generator.name] = smaller
                    candidate = list(_apply_state_model(property_spec, candidate))
                    attempts += 1
                    if _single_stateful_sequence_fails(
                        property_spec, candidate, targets,
                        compiler=compiler, compile_timeout=compile_timeout,
                        run_timeout=run_timeout, max_steps=max_steps,
                    ):
                        current = candidate
                        changed = True
                        break
                if changed or attempts >= budget:
                    break
            if changed or attempts >= budget:
                break
    return tuple(current)


def _shrink_candidates(generator: GeneratorSpec, value: Any) -> tuple[Any, ...]:
    candidates: list[Any] = []
    if generator.kind == "int":
        current = int(value)
        candidates.append(0)
        while current:
            current = (abs(current) // 2) * (1 if current > 0 else -1)
            candidates.append(current)
    elif generator.kind == "float":
        current = float(value)
        candidates.extend((0.0, round(current / 2.0, 8)))
        for precision in range(0, 7):
            candidates.append(round(float(value), precision))
    elif generator.kind == "bool":
        candidates.append(False)
    elif generator.kind == "string":
        text = str(value)
        candidates.append("")
        if text:
            candidates.append(text[: len(text) // 2])
            chunk = max(1, len(text) // 2)
            for start in range(0, len(text), chunk):
                candidates.append(text[:start] + text[start + chunk :])
            for index in range(len(text)):
                candidates.append(text[:index] + text[index + 1 :])
    elif generator.kind == "array":
        current = list(value)
        minimum = generator.min_length
        if len(current) > minimum:
            candidates.append(current[:minimum])
            if len(current) // 2 >= minimum:
                candidates.append(current[: max(minimum, len(current) // 2)])
            # Deterministic contiguous chunk removal (coarse-to-fine).
            for width in sorted({max(1, len(current) // 2), max(1, len(current) // 4), 1}, reverse=True):
                for start in range(0, len(current) - width + 1):
                    reduced = current[:start] + current[start + width :]
                    if len(reduced) >= minimum:
                        candidates.append(reduced)
        if generator.element is not None:
            for index, item in enumerate(current):
                for smaller in _shrink_candidates(generator.element, item):
                    reduced = list(current)
                    reduced[index] = smaller
                    candidates.append(reduced)
    elif generator.kind == "struct" and isinstance(value, ConstructorValue):
        for index, field in enumerate(generator.fields):
            for smaller in _shrink_candidates(field, value.arguments[index]):
                arguments = list(value.arguments)
                arguments[index] = smaller
                candidates.append(ConstructorValue(value.type_name, tuple(arguments)))
    elif generator.kind == "enum" and isinstance(value, ConstructorValue):
        current_variant = next((item for item in generator.variants if item.name == value.variant), None)
        if current_variant is not None:
            for field_index, field in enumerate(current_variant.fields):
                for smaller in _shrink_candidates(field, value.arguments[field_index]):
                    arguments = list(value.arguments)
                    arguments[field_index] = smaller
                    candidates.append(ConstructorValue(value.type_name, tuple(arguments), value.variant))
        for variant in generator.variants:
            if variant.name == value.variant:
                continue
            # Use each alternate constructor's minimal deterministic payload.
            minimal_rng = random.Random(0)
            arguments = tuple(
                _minimum_value(field, minimal_rng) for field in variant.fields
            )
            candidates.append(ConstructorValue(value.type_name, arguments, variant.name))
    result: list[Any] = []
    for candidate in candidates:
        if generator.kind == "int" and not (
            int(generator.minimum) <= candidate <= int(generator.maximum)
        ):
            continue
        if generator.kind == "float" and not (
            float(generator.minimum) <= candidate <= float(generator.maximum)
        ):
            continue
        if generator.kind == "string" and not (
            generator.min_length <= len(candidate) <= generator.max_length
        ):
            continue
        if candidate != value and candidate not in result:
            result.append(candidate)
    return tuple(result)


def _minimum_value(generator: GeneratorSpec, rng: random.Random) -> Any:
    if generator.kind == "int":
        return 0 if int(generator.minimum) <= 0 <= int(generator.maximum) else generator.minimum
    if generator.kind == "float":
        return 0.0 if float(generator.minimum) <= 0 <= float(generator.maximum) else generator.minimum
    if generator.kind == "bool":
        return False
    if generator.kind == "string":
        return generator.alphabet[0] * generator.min_length
    if generator.kind == "array":
        return [] if generator.min_length == 0 else [
            _minimum_value(generator.element, rng)
            for _ in range(generator.min_length)
        ]
    if generator.kind == "struct":
        return ConstructorValue(
            generator.type_name,
            tuple(_minimum_value(item, rng) for item in generator.fields),
        )
    if generator.kind == "enum":
        variant = min(generator.variants, key=lambda item: (len(item.fields), item.name))
        return ConstructorValue(
            generator.type_name,
            tuple(_minimum_value(item, rng) for item in variant.fields),
            variant.name,
        )
    return None

def minimize_failure(
    property_spec: PropertySpec,
    original: dict[str, int | float | bool | str],
    targets: tuple[str, ...],
    *,
    compiler: str | None = None,
    compile_timeout: int = 120,
    run_timeout: float = 10.0,
    max_steps: int = 1_000_000,
    budget: int = 64,
) -> dict[str, int | float | bool | str]:
    """Greedily shrink one failing case while preserving its failure."""
    if type(budget) is not int or budget < 0:
        raise TwinSpecError("minimize budget must be a non-negative integer.")
    current = dict(original)
    attempts = 0
    changed = True
    while changed and attempts < budget:
        changed = False
        for generator in property_spec.generators:
            for candidate in _shrink_candidates(generator, current[generator.name]):
                if attempts >= budget:
                    break
                attempts += 1
                trial = dict(current)
                trial[generator.name] = candidate
                if _single_case_fails(
                    property_spec, trial, targets,
                    compiler=compiler, compile_timeout=compile_timeout,
                    run_timeout=run_timeout, max_steps=max_steps,
                ):
                    current = trial
                    changed = True
                    break
            if changed or attempts >= budget:
                break
    return current


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-_").lower()
    return (slug or "property")[:48]


def _write_failure_artifacts(
    directory: Path,
    suite: SuiteSpec,
    property_spec: PropertySpec,
    seed: int,
    failures: tuple[dict[str, Any], ...],
    initial_inputs: Any,
    minimized_inputs: Any | None,
    *,
    source_override: str | None = None,
) -> tuple[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{_safe_slug(property_spec.name)}-seed-{seed}-case-{failures[0]['index']:04d}"
    initial = initial_inputs
    minimized = minimized_inputs if minimized_inputs is not None else initial
    if source_override is not None:
        source = source_override
    elif property_spec.mode == "stateful":
        source = render_stateful_program(property_spec, minimized)
    else:
        source = render_program(property_spec, [minimized])
    source_path = directory / f"{stem}.rif"
    json_path = directory / f"{stem}.json"
    source_path.write_text(source, encoding="utf-8", newline="\n")
    bundle_path = directory / f"{stem}-replay.zip"
    payload = {
        "format": "rifai.twinspec.failure.v1",
        "suite": suite.name,
        "suite_path": str(suite.path),
        "property": property_spec.name,
        "mode": property_spec.mode,
        "seed": seed,
        "first_failing_case": failures[0],
        "failing_cases": list(failures),
        "initial_inputs": _inputs_to_json(initial),
        "minimized_inputs": _inputs_to_json(minimized),
        "source_file": source_path.name,
        "reproduction": f"rifai run {source_path}",
        "replay_bundle": bundle_path.name,
    }
    if property_spec.mode == "stateful":
        payload["initial_sequence"] = _inputs_to_json(initial)
        payload["minimized_sequence"] = _inputs_to_json(minimized)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    excluded = {
        ".git", ".venv", "venv", "__pycache__", "node_modules",
        "dist", "build", ".rifai", ".pytest_cache",
    }
    project_root = next(
        (parent for parent in (suite.path.parent, *suite.path.parents)
         if (parent / "pyproject.toml").is_file()),
        suite.path.parent,
    )
    project_files: list[Path] = []
    file_limit_exceeded = False
    if (project_root / "pyproject.toml").is_file():
        for candidate in project_root.rglob("*"):
            if (
                candidate.is_file()
                and not candidate.is_symlink()
                and candidate.suffix.lower() in {".rif", ".toml"}
                and not excluded.intersection(candidate.relative_to(project_root).parts)
            ):
                project_files.append(candidate)
                if len(project_files) > 4096:
                    file_limit_exceeded = True
                    break
    if suite.path not in project_files:
        project_files.append(suite.path)
    try:
        if file_limit_exceeded or len(project_files) > 4096:
            payload.pop("replay_bundle", None)
            payload["replay_bundle_error"] = (
                "Project source snapshot exceeds the 4096-file replay bundle limit."
            )
            json_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            return str(json_path), str(source_path)
        source_origin = Path(property_spec.source_name).resolve()
        if source_origin.is_relative_to(project_root):
            source_relative = source_origin.relative_to(project_root)
        else:
            source_relative = Path("reproducer") / source_path.name
        estimated_size = sum(item.stat().st_size for item in project_files if item.is_file())
        if estimated_size <= 32 * 1024 * 1024:
            with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for item in project_files:
                    if item == suite.path or item == source_origin:
                        continue
                    archive.write(item, Path("project") / item.relative_to(project_root))
                suite_archive_name = (
                    Path("project") / suite.path.relative_to(project_root)
                    if suite.path.is_relative_to(project_root)
                    else Path("project") / "suite" / suite.path.name
                )
                archive.writestr(suite_archive_name.as_posix(), suite.path.read_bytes())
                archive.writestr(
                    (Path("project") / source_relative).as_posix(),
                    source_path.read_bytes(),
                )
                archive.writestr(
                    (Path("project") / ".rifai-replay" / json_path.name).as_posix(),
                    json_path.read_bytes(),
                )
                archive.writestr(
                    "REPLAY.txt",
                    "Rifa'i TwinSpec deterministic failure replay bundle\n"
                    "1. Extract this archive without changing the project/ directory layout.\n"
                    "2. Enter the extracted project/ directory.\n"
                    f"3. Run: rifai run {source_relative.as_posix()}\n"
                    f"Suite: {suite.path.name}\n"
                    f"Property: {property_spec.name}\n"
                    f"Seed: {seed}\n"
                    "The archive includes project .rif/.toml inputs and the minimized reproducer.\n",
                )
        else:
            payload.pop("replay_bundle", None)
            payload["replay_bundle_error"] = (
                "Project source snapshot exceeds the 32 MiB replay bundle limit."
            )
            json_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        bundle_path.unlink(missing_ok=True)
        payload.pop("replay_bundle", None)
        payload["replay_bundle_error"] = str(exc)
        json_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return str(json_path), str(source_path)



def _run_stateful_property(
    suite: SuiteSpec,
    property_spec: PropertySpec,
    *,
    seed: int,
    targets: tuple[str, ...],
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
    minimize: bool,
    minimize_budget: int,
    failures_dir: Path,
    output_fn: Callable[[str], None],
) -> dict[str, Any]:
    """Run independent stateful sequences, retaining state across every step."""
    sequences = generate_sequences(property_spec, seed=seed)
    check_names = _contract_check_names(property_spec)
    sequence_results: list[dict[str, Any]] = []
    failed_sequences: list[dict[str, Any]] = []
    first_minimized_sequence: tuple[dict[str, Any], ...] | None = None
    first_failure_artifact = ""
    first_minimized_source = ""
    total_steps = sum(len(sequence) for sequence in sequences)
    skipped_steps = sum(
        1 for sequence in sequences for step in sequence
        if step.get("_twinspec_skipped", False)
    )
    executed_steps = total_steps - skipped_steps

    for sequence_index, sequence in enumerate(sequences):
        source = render_stateful_program(property_spec, sequence)
        outcomes = _run_targets(
            source,
            property_spec.source_name,
            targets,
            compiler=compiler,
            compile_timeout=compile_timeout,
            run_timeout=run_timeout,
            max_steps=max_steps,
        )
        step_failures = _find_failures(outcomes, len(sequence), check_names)
        if not step_failures and sequence and all(
            step.get("_twinspec_skipped", False) for step in sequence
        ):
            guard_names = [
                f"precondition:{item.name}"
                for item in property_spec.contracts if item.kind == "precondition"
            ]
            step_failures = ({
                "index": 0,
                "reason": "stateful sequence was vacuous: every generated command was skipped by its preconditions",
                "contract_failures": [{
                    "check": guard_names[0] if guard_names else "precondition",
                    "reason": "no command was executed",
                }],
            },)

        # A runtime trap can stop execution before marker output is returned.
        # Replay prefixes on this exceptional path to identify the earliest
        # command that makes the sequence fail.
        if (
            step_failures
            and not isinstance(outcomes, str)
            and any(not item.success for item in outcomes)
        ):
            for prefix_length in range(property_spec.min_steps, len(sequence) + 1):
                prefix = sequence[:prefix_length]
                prefix_outcomes = _run_targets(
                    render_stateful_program(property_spec, prefix),
                    property_spec.source_name,
                    targets,
                    compiler=compiler,
                    compile_timeout=compile_timeout,
                    run_timeout=run_timeout,
                    max_steps=max_steps,
                )
                prefix_failures = _find_failures(prefix_outcomes, len(prefix), check_names)
                if prefix_failures:
                    step_failures = prefix_failures
                    break

        sequence_results.append({
            "sequence_index": sequence_index,
            "step_count": len(sequence),
            "backend_results": (
                [asdict(item) for item in outcomes]
                if not isinstance(outcomes, str) else []
            ),
            "compile_error": outcomes if isinstance(outcomes, str) else "",
            "passed": not step_failures,
        })
        if not step_failures:
            continue

        if step_failures[0].get("reason", "").startswith("Execution failed:") and any(
            not item.success and item.error.startswith("native compilation failed:")
            for item in outcomes if not isinstance(outcomes, str)
        ):
            can_minimize = False
        else:
            can_minimize = (
                minimize
                and not isinstance(outcomes, str)
                and not (
                    sequence and all(step.get("_twinspec_skipped", False) for step in sequence)
                )
            )

        minimized_sequence = (
            minimize_stateful_sequence(
                property_spec,
                sequence,
                targets,
                compiler=compiler,
                compile_timeout=compile_timeout,
                run_timeout=run_timeout,
                max_steps=max_steps,
                budget=minimize_budget,
            )
            if can_minimize else tuple(dict(item) for item in sequence)
        )

        failure = {
            "index": sequence_index,
            "sequence_index": sequence_index,
            "reason": step_failures[0]["reason"],
            "sequence_length": len(sequence),
            "failed_steps": sorted({
                min(len(sequence), int(item.get("index", 0)) + 1)
                for item in step_failures
            }),
            "step_failures": list(step_failures),
        }
        failed_sequences.append(failure)

        try:
            json_path, source_path = _write_failure_artifacts(
                failures_dir,
                suite,
                property_spec,
                seed,
                (failure,),
                sequence,
                minimized_sequence,
                source_override=render_stateful_program(property_spec, minimized_sequence),
            )
        except OSError as exc:
            output_fn(f"TwinSpec could not write stateful failure artifacts: {exc}")
            failure["artifact_error"] = str(exc)
            continue

        failure["failure_artifact"] = json_path
        failure["minimized_source"] = source_path
        if not first_failure_artifact:
            first_failure_artifact = json_path
            first_minimized_source = source_path
            first_minimized_sequence = minimized_sequence

    for result in sequence_results:
        if result["passed"]:
            continue
        failure = next(
            item for item in failed_sequences
            if item["sequence_index"] == result["sequence_index"]
        )
        result["failure"] = failure

    if failed_sequences:
        first = failed_sequences[0]
        output_fn(
            f"FAIL {property_spec.name}: {len(failed_sequences)} failing sequence(s) "
            f"out of {len(sequences)}; first sequence #{first['sequence_index'] + 1}, "
            f"step(s) {first['failed_steps']}."
        )
        if first_minimized_sequence is not None:
            output_fn(
                "  minimized sequence: "
                + json.dumps(_inputs_to_json(first_minimized_sequence), ensure_ascii=False, sort_keys=True)
            )
        if first_failure_artifact:
            output_fn(f"  reproducer: {first_minimized_source}")
            output_fn(f"  failure report: {first_failure_artifact}")
    else:
        output_fn(
            f"PASS {property_spec.name}: {len(sequences)} stateful sequence(s), "
            f"{total_steps} transition step(s) on {', '.join(targets)}."
        )

    return {
        "name": property_spec.name,
        "mode": "stateful",
        "passed": not failed_sequences,
        "cases": len(sequences),
        "sequences": len(sequences),
        "total_steps": total_steps,
        "executed_steps": executed_steps,
        "skipped_steps": skipped_steps,
        "contract_checks": sum(
            total_steps if item.kind in {"precondition", "invariant"}
            else executed_steps
            for item in property_spec.contracts
        ),
        "contract_failures": sum(
            len(case.get("contract_failures", []))
            for sequence_failure in failed_sequences
            for case in sequence_failure.get("step_failures", [])
        ),
        "contracts": [
            {
                "name": item.name,
                "kind": item.kind,
                "checked": (
                    total_steps if item.kind in {"precondition", "invariant"}
                    else executed_steps
                ),
                "skipped": skipped_steps if item.kind == "postcondition" else 0,
            }
            for item in property_spec.contracts
        ],
        "failed_cases": failed_sequences,
        "backend_results": sequence_results,
        "compile_error": "",
        "minimized_inputs": (
            _inputs_to_json(first_minimized_sequence)
            if first_minimized_sequence is not None else None
        ),
        "minimized_sequence": (
            _inputs_to_json(first_minimized_sequence)
            if first_minimized_sequence is not None else None
        ),
        "failure_artifact": first_failure_artifact,
        "minimized_source": first_minimized_source,
        "failure_artifacts": [
            item.get("failure_artifact", "")
            for item in failed_sequences if item.get("failure_artifact")
        ],
    }


def run_twinspec(
    path: str | Path,
    *,
    targets: str | Sequence[str] = ("vm", "native"),
    seed: int = 42,
    cases: int | None = None,
    compiler: str | None = None,
    compile_timeout: int = 120,
    run_timeout: float = 10.0,
    max_steps: int = 1_000_000,
    minimize: bool = True,
    minimize_budget: int = 64,
    failures_dir: str | Path = "twinspec-failures",
    json_output: str | Path | None = None,
    output_fn: Callable[[str], None] = print,
) -> int:
    """Run deterministic generated properties on selected execution targets."""
    try:
        selected_targets = parse_targets(targets)
        if type(seed) is not int or not 0 <= seed <= 2**64 - 1:
            raise TwinSpecError("seed must be an integer between 0 and 2^64-1.")
        if cases is not None:
            _positive_integer(cases, "case override")
        if type(compile_timeout) is not int or compile_timeout < 1:
            raise TwinSpecError("compile timeout must be a positive integer.")
        if (
            isinstance(run_timeout, bool)
            or not isinstance(run_timeout, (int, float))
            or not math.isfinite(run_timeout)
            or run_timeout <= 0
        ):
            raise TwinSpecError("run timeout must be a finite positive number.")
        if type(max_steps) is not int or max_steps < 1:
            raise TwinSpecError("max_steps must be a positive integer.")
        if type(minimize_budget) is not int or minimize_budget < 0:
            raise TwinSpecError("minimize budget must be a non-negative integer.")
        suite = load_suite(path, cases_override=cases)
    except TwinSpecError as exc:
        output_fn(f"TwinSpec configuration error: {exc}")
        return 2

    report: dict[str, Any] = {
        "format": "rifai.twinspec.report.v1",
        "suite": suite.name,
        "suite_path": str(suite.path),
        "seed": seed,
        "targets": list(selected_targets),
        "properties": [],
        "passed": True,
    }

    for property_spec in suite.properties:
        if property_spec.mode == "stateful":
            try:
                property_report = _run_stateful_property(
                    suite,
                    property_spec,
                    seed=seed,
                    targets=selected_targets,
                    compiler=compiler,
                    compile_timeout=compile_timeout,
                    run_timeout=float(run_timeout),
                    max_steps=max_steps,
                    minimize=minimize,
                    minimize_budget=minimize_budget,
                    failures_dir=Path(failures_dir) / _safe_slug(property_spec.name),
                    output_fn=output_fn,
                )
            except TwinSpecError as exc:
                output_fn(f"TwinSpec evaluation error in {property_spec.name!r}: {exc}")
                return 2
            report["properties"].append(property_report)
            if not property_report["passed"]:
                report["passed"] = False
            continue

        generated = generate_inputs(property_spec, seed=seed)
        source = render_program(property_spec, generated)
        outcomes = _run_targets(
            source,
            property_spec.source_name,
            selected_targets,
            compiler=compiler,
            compile_timeout=compile_timeout,
            run_timeout=float(run_timeout),
            max_steps=max_steps,
        )
        failures = _find_failures(outcomes, len(generated), _contract_check_names(property_spec))
        minimized_inputs = None
        failure_artifact = ""
        minimized_source = ""
        if failures:
            report["passed"] = False
            # Runtime traps do not return the VM's partial captured output. Replay
            # cases individually only on this exceptional path to locate the
            # actual failing input instead of assuming that case zero failed.
            if (
                not isinstance(outcomes, str)
                and any(not item.success for item in outcomes)
                and not any(
                    not item.success and item.error.startswith("native compilation failed:")
                    for item in outcomes
                )
            ):
                for isolated_index, isolated_values in enumerate(generated):
                    isolated_source = render_program(property_spec, [isolated_values])
                    isolated_outcomes = _run_targets(
                        isolated_source,
                        property_spec.source_name,
                        selected_targets,
                        compiler=compiler,
                        compile_timeout=compile_timeout,
                        run_timeout=float(run_timeout),
                        max_steps=max_steps,
                    )
                    isolated_failures = _find_failures(isolated_outcomes, 1)
                    if isolated_failures:
                        failures = ({
                            "index": isolated_index,
                            "reason": isolated_failures[0]["reason"],
                            "isolated": True,
                        },)
                        break

            first_index = min(failures[0]["index"], len(generated) - 1)
            initial_inputs = generated[first_index]
            can_minimize = (
                minimize
                and not isinstance(outcomes, str)
                and not any(
                    not item.success and item.error.startswith("native compilation failed:")
                    for item in outcomes
                )
            )
            if can_minimize:
                minimized_inputs = minimize_failure(
                    property_spec,
                    initial_inputs,
                    selected_targets,
                    compiler=compiler,
                    compile_timeout=compile_timeout,
                    run_timeout=float(run_timeout),
                    max_steps=max_steps,
                    budget=minimize_budget,
                )
            else:
                minimized_inputs = dict(initial_inputs)
            try:
                json_path, source_path = _write_failure_artifacts(
                    Path(failures_dir),
                    suite,
                    property_spec,
                    seed,
                    failures,
                    initial_inputs,
                    minimized_inputs,
                )
            except OSError as exc:
                output_fn(f"TwinSpec could not write failure artifacts: {exc}")
                return 2
            failure_artifact = json_path
            minimized_source = source_path

        property_report = {
            "name": property_spec.name,
            "mode": "property",
            "passed": not failures,
            "cases": len(generated),
            "failed_cases": list(failures),
            "backend_results": [asdict(item) for item in outcomes] if not isinstance(outcomes, str) else [],
            "compile_error": outcomes if isinstance(outcomes, str) else "",
            "minimized_inputs": _inputs_to_json(minimized_inputs) if minimized_inputs is not None else None,
            "failure_artifact": failure_artifact,
            "minimized_source": minimized_source,
            "contract_checks": len(generated) * len(property_spec.contracts),
            "contract_failures": sum(
                len(item.get("contract_failures", [])) for item in failures
            ),
            "contracts": [
                {
                    "name": item.name,
                    "kind": item.kind,
                    "checked": len(generated),
                    "skipped": 0,
                }
                for item in property_spec.contracts
            ],
        }
        report["properties"].append(property_report)
        if failures:
            output_fn(
                f"FAIL {property_spec.name}: {len(failures)} failing case(s) "
                f"out of {len(generated)}; first: {failures[0]['reason']}"
            )
            if minimized_inputs is not None:
                output_fn(f"  minimized inputs: {json.dumps(_inputs_to_json(minimized_inputs), ensure_ascii=False, sort_keys=True)}")
            if failure_artifact:
                output_fn(f"  reproducer: {minimized_source}")
                output_fn(f"  failure report: {failure_artifact}")
        else:
            output_fn(
                f"PASS {property_spec.name}: {len(generated)} case(s) "
                f"on {', '.join(selected_targets)}"
            )

    passed = sum(1 for item in report["properties"] if item["passed"])
    failed = len(report["properties"]) - passed
    total_cases = sum(item["cases"] for item in report["properties"])
    total_steps = sum(
        item.get("executed_steps", item.get("cases", 0))
        for item in report["properties"]
    )
    stateful_sequences = sum(
        item.get("sequences", 0)
        for item in report["properties"]
        if item.get("mode") == "stateful"
    )
    report["summary"] = {
        "properties_passed": passed,
        "properties_failed": failed,
        "generated_cases": total_cases,
        "stateful_sequences": stateful_sequences,
        "executed_steps": total_steps,
        "contract_checks": sum(item.get("contract_checks", 0) for item in report["properties"]),
        "contract_failures": sum(item.get("contract_failures", 0) for item in report["properties"]),
        "skipped_steps": sum(item.get("skipped_steps", 0) for item in report["properties"]),
    }
    output_fn(
        f"TwinSpec: {passed} propert(y/ies) passed, {failed} failed; "
        f"{total_cases} generated case(s), {stateful_sequences} stateful sequence(s), "
        f"{total_steps} executed step(s), seed={seed}."
    )

    if json_output is not None:
        destination = Path(json_output)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
        except OSError as exc:
            output_fn(f"TwinSpec could not write JSON report {destination}: {exc}")
            return 2
        output_fn(f"JSON report: {destination}")
    return 0 if report["passed"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Standalone entrypoint for environments that prefer rifai-twinspec."""
    parser = argparse.ArgumentParser(
        prog="rifai-twinspec",
        description="Run deterministic Rifa'i property tests on VM and Native C11.",
    )
    parser.add_argument("suite", type=Path)
    parser.add_argument("--targets", default="vm,native")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cases", type=int)
    parser.add_argument("--compiler")
    parser.add_argument("--compile-timeout", type=int, default=120)
    parser.add_argument("--run-timeout", type=float, default=10.0)
    parser.add_argument("--max-steps", type=int, default=1_000_000)
    parser.add_argument("--failures-dir", type=Path, default=Path("twinspec-failures"))
    parser.add_argument("--json-output", type=Path)
    parser.add_argument("--no-minimize", action="store_true")
    parser.add_argument("--minimize-budget", type=int, default=64)
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_twinspec(
        args.suite,
        targets=args.targets,
        seed=args.seed,
        cases=args.cases,
        compiler=args.compiler,
        compile_timeout=args.compile_timeout,
        run_timeout=args.run_timeout,
        max_steps=args.max_steps,
        minimize=not args.no_minimize,
        minimize_budget=args.minimize_budget,
        failures_dir=args.failures_dir,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    raise SystemExit(main())
