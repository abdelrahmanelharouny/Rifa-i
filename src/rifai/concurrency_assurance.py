"""Bounded, deterministic model checking for concurrent operation schedules.

This module is an assurance tool. It does not alter Rifa'i execution semantics,
bytecode, the VM scheduler, or the Native ABI. Scenarios are declarative JSON
documents so Assurance can run them without importing arbitrary Python code.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import hashlib
import json
import math
import random
import re
from pathlib import Path
from typing import Any, Mapping, Sequence


FORMAT = "rifai.concurrent-scenario.v1"
REPORT_FORMAT = "rifai.schedule-exploration.report.v1"
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,95}$")
_MAX_SCENARIO_BYTES = 2 * 1024 * 1024
_MAX_OPERATIONS = 256
_MAX_INVARIANTS = 64
_MAX_JSON_DEPTH = 32
_MAX_JSON_NODES = 20_000
_MAX_STATES = 250_000
_MAX_SCHEDULES = 50_000
_MAX_DEPTH = 256
_MAX_INTEGER_BITS = 4096


class ScheduleExplorationError(ValueError):
    """A scenario is invalid, unsafe, or exceeds a supported configuration."""


def _bounded_number(value: int | float, label: str) -> int | float:
    if type(value) is int and value.bit_length() > _MAX_INTEGER_BITS:
        raise ScheduleExplorationError(f"{label} exceeds the {_MAX_INTEGER_BITS}-bit integer limit.")
    if type(value) is float and not math.isfinite(value):
        raise ScheduleExplorationError(f"{label} must be finite.")
    return value


def _json_value(value: Any, *, depth: int = 0, budget: list[int] | None = None) -> None:
    if budget is None:
        budget = [_MAX_JSON_NODES]
    budget[0] -= 1
    if budget[0] < 0 or depth > _MAX_JSON_DEPTH:
        raise ScheduleExplorationError("Scenario JSON exceeds its structural limits.")
    if value is None or type(value) in (bool, int, float, str):
        if type(value) in (int, float):
            _bounded_number(value, "Scenario number")
        if isinstance(value, str) and len(value) > 65_536:
            raise ScheduleExplorationError("Scenario strings are limited to 65536 characters.")
        return
    if isinstance(value, list):
        for item in value:
            _json_value(item, depth=depth + 1, budget=budget)
        return
    if isinstance(value, dict):
        if any(not isinstance(key, str) or len(key) > 128 for key in value):
            raise ScheduleExplorationError("Scenario object keys must be strings of at most 128 characters.")
        for item in value.values():
            _json_value(item, depth=depth + 1, budget=budget)
        return
    raise ScheduleExplorationError(f"Unsupported scenario value type: {type(value).__name__}.")


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ScheduleExplorationError(f"Duplicate JSON key: {key!r}.")
        result[key] = value
    return result


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ScheduleExplorationError(f"{label} must be a valid identifier.")
    return value


def _expression_tree(source: Any, label: str) -> ast.Expression:
    if not isinstance(source, str) or not source.strip() or len(source) > 1024:
        raise ScheduleExplorationError(f"{label} must be a non-empty expression of at most 1024 characters.")
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as exc:
        raise ScheduleExplorationError(f"Invalid {label}: {exc.msg}.") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > 128:
        raise ScheduleExplorationError(f"{label} is too complex.")
    allowed = (
        ast.Expression, ast.Constant, ast.Name, ast.List, ast.Tuple, ast.Subscript,
        ast.Load, ast.UnaryOp, ast.Not, ast.USub, ast.UAdd, ast.BinOp,
        ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.BoolOp,
        ast.And, ast.Or, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE,
        ast.Gt, ast.GtE, ast.In, ast.NotIn, ast.Call,
    )
    for node in nodes:
        if not isinstance(node, allowed):
            raise ScheduleExplorationError(
                f"{label} contains unsupported syntax ({type(node).__name__})."
            )
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ScheduleExplorationError(f"{label} contains a reserved identifier.")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id != "len" or len(node.args) != 1 or node.keywords:
                raise ScheduleExplorationError(f"{label} only permits len(value).")
    return tree


def _eval_node(node: ast.AST, state: Mapping[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, state)
    if isinstance(node, ast.Constant):
        if node.value is None or type(node.value) in (bool, int, float, str):
            if type(node.value) in (int, float):
                _bounded_number(node.value, "Expression number")
            return node.value
        raise ScheduleExplorationError("Expression contains an unsupported literal.")
    if isinstance(node, ast.Name):
        if node.id == "true":
            return True
        if node.id == "false":
            return False
        if node.id == "null":
            return None
        if node.id == "len":
            raise ScheduleExplorationError("len is only available as len(value).")
        if node.id not in state:
            raise ScheduleExplorationError(f"Expression references missing state value {node.id!r}.")
        return state[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        values = [_eval_node(item, state) for item in node.elts]
        return values if isinstance(node, ast.List) else tuple(values)
    if isinstance(node, ast.Subscript):
        target = _eval_node(node.value, state)
        index = _eval_node(node.slice, state)
        try:
            return target[index]
        except (KeyError, IndexError, TypeError) as exc:
            raise ScheduleExplorationError(f"Invalid state subscript: {exc}.") from exc
    if isinstance(node, ast.UnaryOp):
        value = _eval_node(node.operand, state)
        if isinstance(node.op, ast.Not):
            return not value
        if isinstance(node.op, ast.USub) and type(value) in (int, float):
            return -value
        if isinstance(node.op, ast.UAdd) and type(value) in (int, float):
            return +value
        raise ScheduleExplorationError("Invalid unary operation in scenario expression.")
    if isinstance(node, ast.BinOp):
        left, right = _eval_node(node.left, state), _eval_node(node.right, state)
        if type(left) not in (int, float) or type(right) not in (int, float):
            raise ScheduleExplorationError("Arithmetic expressions require numeric values.")
        if isinstance(node.op, ast.Add):
            result = left + right
        elif isinstance(node.op, ast.Sub):
            result = left - right
        elif isinstance(node.op, ast.Mult):
            result = left * right
        elif isinstance(node.op, ast.FloorDiv):
            if right == 0:
                raise ScheduleExplorationError("Division by zero in scenario expression.")
            result = left // right
        elif isinstance(node.op, ast.Mod):
            if right == 0:
                raise ScheduleExplorationError("Modulo by zero in scenario expression.")
            result = left % right
        else:
            raise ScheduleExplorationError("Unsupported arithmetic operator.")
        return _bounded_number(result, "Expression result")
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for item in node.values:
                if not _eval_node(item, state):
                    return False
            return True
        for item in node.values:
            if _eval_node(item, state):
                return True
        return False
    if isinstance(node, ast.Compare):
        left = _eval_node(node.left, state)
        for operator, comparator in zip(node.ops, node.comparators):
            right = _eval_node(comparator, state)
            try:
                if isinstance(operator, ast.Eq):
                    result = left == right
                elif isinstance(operator, ast.NotEq):
                    result = left != right
                elif isinstance(operator, ast.Lt):
                    result = left < right
                elif isinstance(operator, ast.LtE):
                    result = left <= right
                elif isinstance(operator, ast.Gt):
                    result = left > right
                elif isinstance(operator, ast.GtE):
                    result = left >= right
                elif isinstance(operator, ast.In):
                    result = left in right
                elif isinstance(operator, ast.NotIn):
                    result = left not in right
                else:
                    raise ScheduleExplorationError("Unsupported comparison operator.")
            except (TypeError, ValueError) as exc:
                raise ScheduleExplorationError(f"Invalid comparison in scenario expression: {exc}.") from exc
            if not result:
                return False
            left = right
        return True
    if isinstance(node, ast.Call):
        value = _eval_node(node.args[0], state)
        try:
            return len(value)
        except TypeError as exc:
            raise ScheduleExplorationError("len() requires a sized value.") from exc
    raise ScheduleExplorationError(f"Unsupported expression node: {type(node).__name__}.")


def _evaluate(source: str, tree: ast.Expression, state: Mapping[str, Any], label: str) -> bool:
    try:
        value = _eval_node(tree, state)
    except ScheduleExplorationError as exc:
        raise ScheduleExplorationError(f"{label}: {exc}") from exc
    if type(value) is not bool:
        raise ScheduleExplorationError(f"{label} must evaluate to a boolean.")
    return value


@dataclass(frozen=True, slots=True)
class ScheduleOperation:
    operation_id: str
    task: str
    kind: str
    target: str | None = None
    queue: str | None = None
    source: str | None = None
    value: Any = None
    capacity: int | None = None
    after: tuple[str, ...] = ()
    when: str | None = None
    _when_tree: ast.Expression | None = None

    @property
    def reads(self) -> frozenset[str]:
        values: set[str] = set()
        if self.kind in {"copy", "append", "send"} and self.source:
            values.add(self.source)
        if self.kind == "add" and self.target:
            values.add(self.target)
        if self.kind in {"append"} and self.target:
            values.add(self.target)
        if self.kind in {"send", "receive"} and self.queue:
            values.add(self.queue)
        if self._when_tree is not None:
            values.update(
                node.id for node in ast.walk(self._when_tree)
                if isinstance(node, ast.Name) and node.id not in {"len", "true", "false", "null"}
            )
        return frozenset(values)

    @property
    def writes(self) -> frozenset[str]:
        values: set[str] = set()
        if self.target:
            values.add(self.target)
        if self.queue and self.kind == "receive":
            values.add(self.queue)
        if self.queue and self.kind == "send":
            values.add(self.queue)
        if self.kind in {"append", "send"} and self.target:
            values.add(self.target)
        return frozenset(values)


@dataclass(frozen=True, slots=True)
class ScheduleInvariant:
    name: str
    expression: str
    terminal_only: bool
    _tree: ast.Expression


@dataclass(frozen=True, slots=True)
class ScheduleScenario:
    name: str
    initial_state: Mapping[str, Any]
    operations: tuple[ScheduleOperation, ...]
    invariants: tuple[ScheduleInvariant, ...]
    max_depth: int = 128
    max_states: int = 50_000
    max_schedules: int = 10_000
    partial_order_reduction: bool = True
    require_consistent_results: bool = False
    source_path: str | None = None

    @classmethod
    def from_document(cls, document: Any, *, source_path: str | None = None) -> "ScheduleScenario":
        if not isinstance(document, dict):
            raise ScheduleExplorationError("Scenario document must be a JSON object.")
        if any(not isinstance(key, str) for key in document):
            raise ScheduleExplorationError("Scenario document keys must be strings.")
        allowed = {"format", "name", "initial_state", "operations", "invariants", "options"}
        unknown = sorted(set(document) - allowed)
        if unknown:
            raise ScheduleExplorationError("Unknown scenario field(s): " + ", ".join(unknown) + ".")
        if document.get("format") != FORMAT:
            raise ScheduleExplorationError(f"Scenario format must be {FORMAT!r}.")
        name = document.get("name", "unnamed-concurrent-scenario")
        if not isinstance(name, str) or not name.strip() or len(name) > 128:
            raise ScheduleExplorationError("Scenario name must be a non-empty string of at most 128 characters.")
        initial = document.get("initial_state")
        if not isinstance(initial, dict):
            raise ScheduleExplorationError("initial_state must be a JSON object.")
        _json_value(initial)
        initial = json.loads(json.dumps(initial, ensure_ascii=False, allow_nan=False))
        for key in initial:
            _name(key, "initial_state key")
            if key in {"true", "false", "null", "len"} or key.startswith("__"):
                raise ScheduleExplorationError(f"initial_state key {key!r} is reserved.")

        raw_operations = document.get("operations")
        if not isinstance(raw_operations, list) or not 1 <= len(raw_operations) <= _MAX_OPERATIONS:
            raise ScheduleExplorationError(f"operations must contain 1 to {_MAX_OPERATIONS} entries.")
        operations: list[ScheduleOperation] = []
        seen: set[str] = set()
        previous_by_task: dict[str, str] = {}
        known_fields = {"id", "task", "kind", "target", "queue", "source", "value", "capacity", "after", "when"}
        for index, raw in enumerate(raw_operations, start=1):
            if not isinstance(raw, dict):
                raise ScheduleExplorationError(f"Operation #{index} must be an object.")
            if any(not isinstance(key, str) for key in raw):
                raise ScheduleExplorationError(f"Operation #{index} keys must be strings.")
            extra = sorted(set(raw) - known_fields)
            if extra:
                raise ScheduleExplorationError(f"Operation #{index} has unknown field(s): {', '.join(extra)}.")
            operation_id = raw.get("id")
            task = raw.get("task")
            kind = raw.get("kind")
            if not isinstance(operation_id, str) or not _ID.fullmatch(operation_id):
                raise ScheduleExplorationError(f"Operation #{index} needs a valid id.")
            if operation_id in seen:
                raise ScheduleExplorationError(f"Duplicate operation id {operation_id!r}.")
            if not isinstance(task, str) or not _NAME.fullmatch(task):
                raise ScheduleExplorationError(f"Operation {operation_id!r} needs a valid task identifier.")
            if not isinstance(kind, str) or kind not in {"set", "copy", "add", "append", "send", "receive"}:
                raise ScheduleExplorationError(f"Operation {operation_id!r} has unsupported kind {kind!r}.")
            target = raw.get("target")
            queue = raw.get("queue")
            source = raw.get("source")
            if target is not None:
                target = _name(target, f"target for {operation_id!r}")
            if queue is not None:
                queue = _name(queue, f"queue for {operation_id!r}")
            if source is not None:
                source = _name(source, f"source for {operation_id!r}")
            value = raw.get("value")
            if "value" in raw:
                _json_value(value)
                value = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
            capacity = raw.get("capacity")
            if capacity is not None and (type(capacity) is not int or not 1 <= capacity <= 1_000_000):
                raise ScheduleExplorationError(f"Operation {operation_id!r} capacity must be between 1 and 1000000.")
            if target is not None and kind not in {"set", "copy", "add", "append", "receive"}:
                raise ScheduleExplorationError(f"target is not valid for {kind} operation {operation_id!r}.")
            if queue is not None and kind not in {"send", "receive"}:
                raise ScheduleExplorationError(f"queue is not valid for {kind} operation {operation_id!r}.")
            if source is not None and kind not in {"copy", "append", "send"}:
                raise ScheduleExplorationError(f"source is not valid for {kind} operation {operation_id!r}.")
            if "value" in raw and kind not in {"set", "add", "append", "send"}:
                raise ScheduleExplorationError(f"value is not valid for {kind} operation {operation_id!r}.")
            if kind == "append" and source == target:
                raise ScheduleExplorationError(f"append operation {operation_id!r} cannot append a collection to itself.")
            if kind == "send" and source == queue:
                raise ScheduleExplorationError(f"send operation {operation_id!r} cannot enqueue a queue into itself.")
            if kind == "receive" and target == queue:
                raise ScheduleExplorationError(f"receive operation {operation_id!r} must store its message outside the queue.")
            if kind == "set" and (target is None or "value" not in raw):
                raise ScheduleExplorationError(f"set operation {operation_id!r} needs target and value.")
            if kind == "copy" and (target is None or source is None):
                raise ScheduleExplorationError(f"copy operation {operation_id!r} needs target and source.")
            if kind == "add" and (target is None or type(value) not in (int, float)):
                raise ScheduleExplorationError(f"add operation {operation_id!r} needs a numeric value and target.")
            if kind == "append" and (target is None or (("value" in raw) == (source is not None))):
                raise ScheduleExplorationError(f"append operation {operation_id!r} needs target and exactly one of value/source.")
            if kind == "send" and (queue is None or (("value" in raw) == (source is not None))):
                raise ScheduleExplorationError(f"send operation {operation_id!r} needs queue and exactly one of value/source.")
            if kind == "receive" and (queue is None or target is None):
                raise ScheduleExplorationError(f"receive operation {operation_id!r} needs queue and target.")
            if kind not in {"send"} and capacity is not None:
                raise ScheduleExplorationError(f"capacity is only valid for send operation {operation_id!r}.")
            after_raw = raw.get("after", [])
            if not isinstance(after_raw, list) or any(not isinstance(item, str) or not _ID.fullmatch(item) for item in after_raw):
                raise ScheduleExplorationError(f"after for {operation_id!r} must be an array of operation ids.")
            if len(set(after_raw)) != len(after_raw):
                raise ScheduleExplorationError(f"after for {operation_id!r} contains duplicates.")
            when = raw.get("when")
            when_tree = _expression_tree(when, f"when condition for {operation_id!r}") if when is not None else None
            dependencies = list(after_raw)
            if task in previous_by_task:
                dependencies.append(previous_by_task[task])
            operations.append(ScheduleOperation(
                operation_id, task, kind, target, queue, source, value, capacity,
                tuple(dependencies), when, when_tree,
            ))
            previous_by_task[task] = operation_id
            seen.add(operation_id)

        operation_ids = {item.operation_id for item in operations}
        for operation in operations:
            missing = sorted(set(operation.after) - operation_ids)
            if missing:
                raise ScheduleExplorationError(f"Operation {operation.operation_id!r} depends on unknown id(s): {', '.join(missing)}.")
            if operation.operation_id in operation.after:
                raise ScheduleExplorationError(f"Operation {operation.operation_id!r} cannot depend on itself.")
        _validate_dependency_graph(operations)

        raw_invariants = document.get("invariants", [])
        if not isinstance(raw_invariants, list) or len(raw_invariants) > _MAX_INVARIANTS:
            raise ScheduleExplorationError(f"invariants must be an array with at most {_MAX_INVARIANTS} entries.")
        invariants: list[ScheduleInvariant] = []
        invariant_names: set[str] = set()
        for index, raw in enumerate(raw_invariants, start=1):
            if (
                not isinstance(raw, dict)
                or any(not isinstance(key, str) for key in raw)
                or set(raw) - {"name", "expression", "terminal_only"}
            ):
                raise ScheduleExplorationError(f"Invariant #{index} must contain only name, expression, and terminal_only.")
            inv_name = raw.get("name")
            if not isinstance(inv_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", inv_name):
                raise ScheduleExplorationError(f"Invariant #{index} needs a valid name.")
            if inv_name in invariant_names:
                raise ScheduleExplorationError(f"Duplicate invariant name {inv_name!r}.")
            invariant_names.add(inv_name)
            expression = raw.get("expression")
            tree = _expression_tree(expression, f"expression for invariant {inv_name!r}")
            terminal_only = raw.get("terminal_only", False)
            if type(terminal_only) is not bool:
                raise ScheduleExplorationError(f"terminal_only for invariant {inv_name!r} must be a boolean.")
            invariants.append(ScheduleInvariant(inv_name, expression, terminal_only, tree))

        options = document.get("options", {})
        if not isinstance(options, dict):
            raise ScheduleExplorationError("options must be a JSON object.")
        if any(not isinstance(key, str) for key in options):
            raise ScheduleExplorationError("Scenario option keys must be strings.")
        unknown_options = sorted(set(options) - {
            "max_depth", "max_states", "max_schedules", "partial_order_reduction",
            "require_consistent_results",
        })
        if unknown_options:
            raise ScheduleExplorationError("Unknown scenario option(s): " + ", ".join(unknown_options) + ".")
        max_depth = _bounded_int(options.get("max_depth", 128), "max_depth", 1, _MAX_DEPTH)
        max_states = _bounded_int(options.get("max_states", 50_000), "max_states", 1, _MAX_STATES)
        max_schedules = _bounded_int(options.get("max_schedules", 10_000), "max_schedules", 1, _MAX_SCHEDULES)
        por = options.get("partial_order_reduction", True)
        consistent = options.get("require_consistent_results", False)
        if type(por) is not bool or type(consistent) is not bool:
            raise ScheduleExplorationError("partial_order_reduction and require_consistent_results must be booleans.")
        return cls(name, initial, tuple(operations), tuple(invariants), max_depth,
                   max_states, max_schedules, por, consistent, source_path)


def _bounded_int(value: Any, label: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ScheduleExplorationError(f"{label} must be an integer from {minimum} through {maximum}.")
    return value


def _validate_dependency_graph(operations: Sequence[ScheduleOperation]) -> None:
    dependencies = {item.operation_id: set(item.after) for item in operations}
    resolved: set[str] = set()
    while dependencies:
        ready = [key for key, values in dependencies.items() if values <= resolved]
        if not ready:
            raise ScheduleExplorationError("Operation dependencies contain a cycle.")
        for key in ready:
            resolved.add(key)
            dependencies.pop(key)


def load_scenario(path: str | Path) -> ScheduleScenario:
    source = Path(path).expanduser().resolve()
    try:
        size = source.stat().st_size
        if size > _MAX_SCENARIO_BYTES:
            raise ScheduleExplorationError("Scenario file exceeds the 2 MiB limit.")
        raw = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ScheduleExplorationError(f"Could not read scenario {source}: {exc}") from exc
    try:
        document = json.loads(raw, object_pairs_hook=_strict_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ScheduleExplorationError(f"Invalid scenario JSON: {exc}.") from exc
    return ScheduleScenario.from_document(document, source_path=source.name)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _independent(left: ScheduleOperation, right: ScheduleOperation) -> bool:
    return not (
        left.writes.intersection(right.reads | right.writes)
        or right.writes.intersection(left.reads | left.writes)
    )


def _copy_state(state: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(_canonical(state))


def _read_value(operation: ScheduleOperation, state: Mapping[str, Any]) -> Any:
    if operation.source is not None:
        if operation.source not in state:
            raise ScheduleExplorationError(f"Operation {operation.operation_id!r} reads missing state {operation.source!r}.")
        return state[operation.source]
    return json.loads(_canonical(operation.value))


def _is_enabled(operation: ScheduleOperation, state: Mapping[str, Any]) -> bool:
    if operation.kind == "send":
        queue = state.get(operation.queue or "")
        if not isinstance(queue, list):
            raise ScheduleExplorationError(f"Queue {operation.queue!r} must be an array.")
        if operation.capacity is not None and len(queue) >= operation.capacity:
            return False
    if operation.kind == "receive":
        queue = state.get(operation.queue or "")
        if not isinstance(queue, list):
            raise ScheduleExplorationError(f"Queue {operation.queue!r} must be an array.")
        if not queue:
            return False
    if operation.when is not None and operation._when_tree is not None:
        if not _evaluate(operation.when, operation._when_tree, state, f"when condition for {operation.operation_id!r}"):
            return False
    return True


def _apply(operation: ScheduleOperation, state: Mapping[str, Any]) -> dict[str, Any]:
    updated = _copy_state(state)
    target = operation.target
    if operation.kind == "set":
        updated[target or ""] = json.loads(_canonical(operation.value))
    elif operation.kind == "copy":
        if operation.source not in updated:
            raise ScheduleExplorationError(f"Operation {operation.operation_id!r} reads missing state {operation.source!r}.")
        updated[target or ""] = json.loads(_canonical(updated[operation.source or ""]))
    elif operation.kind == "add":
        current = updated.get(target or "")
        if type(current) not in (int, float):
            raise ScheduleExplorationError(f"add target {target!r} must contain a number.")
        updated[target or ""] = _bounded_number(
            current + operation.value,
            f"add operation {operation.operation_id!r} result",
        )
    elif operation.kind in {"append", "send"}:
        destination = target if operation.kind == "append" else operation.queue
        values = updated.get(destination or "")
        if not isinstance(values, list):
            raise ScheduleExplorationError(f"Operation {operation.operation_id!r} target {destination!r} must be an array.")
        values.append(_read_value(operation, updated))
    elif operation.kind == "receive":
        values = updated.get(operation.queue or "")
        if not isinstance(values, list) or not values:
            raise ScheduleExplorationError(f"Operation {operation.operation_id!r} cannot receive from an empty queue.")
        updated[target or ""] = values.pop(0)
    return updated


def _check_invariants(
    scenario: ScheduleScenario,
    state: Mapping[str, Any],
    *,
    terminal: bool,
) -> dict[str, Any] | None:
    for invariant in scenario.invariants:
        if invariant.terminal_only and not terminal:
            continue
        try:
            valid = _evaluate(
                invariant.expression,
                invariant._tree,
                state,
                f"invariant {invariant.name!r}",
            )
        except ScheduleExplorationError as exc:
            return {
                "kind": "invariant_error",
                "invariant": invariant.name,
                "message": str(exc),
                "state": _copy_state(state),
            }
        if not valid:
            return {
                "kind": "invariant_violation",
                "invariant": invariant.name,
                "message": f"Invariant {invariant.name!r} evaluated to false.",
                "state": _copy_state(state),
            }
    return None


@dataclass(slots=True)
class _Exploration:
    scenario: ScheduleScenario
    seed: int
    max_schedules: int
    max_states: int
    por: bool
    visited: set[tuple[tuple[str, ...], str]]
    terminal_states: set[str]
    terminal_witnesses: dict[str, list[str]]
    findings: list[dict[str, Any]]
    finding_keys: set[tuple[Any, ...]]
    findings_total: int = 0
    states_visited: int = 0
    schedules: int = 0
    deadlocks: int = 0
    pruned: int = 0
    truncated: bool = False
    first_failure: dict[str, Any] | None = None

    def record_finding(self, failure: dict[str, Any]) -> None:
        key = (
            failure.get("kind"),
            failure.get("invariant"),
            failure.get("operation"),
        )
        if key not in self.finding_keys:
            self.finding_keys.add(key)
            self.findings_total += 1
            if len(self.findings) < 100:
                self.findings.append(failure)
        if self.first_failure is None:
            self.first_failure = failure

    def fail(self, failure: dict[str, Any], schedule: list[str]) -> None:
        self.schedules += 1
        self.record_finding({**failure, "schedule": list(schedule)})

    def visit(self, state: dict[str, Any], done: frozenset[str], path: list[str], depth: int) -> None:
        if self.schedules >= self.max_schedules or self.states_visited >= self.max_states:
            self.truncated = True
            return
        key = (tuple(sorted(done)), _digest(state))
        if key in self.visited:
            return
        self.visited.add(key)
        self.states_visited += 1

        violation = _check_invariants(self.scenario, state, terminal=False)
        if violation is not None:
            self.fail(violation, path)
            return

        if len(done) == len(self.scenario.operations):
            terminal_violation = _check_invariants(self.scenario, state, terminal=True)
            if terminal_violation is not None:
                self.fail(terminal_violation, path)
            else:
                self.schedules += 1
                state_hash = _digest(state)
                self.terminal_states.add(state_hash)
                if (
                    self.scenario.require_consistent_results
                    and state_hash not in self.terminal_witnesses
                    and len(self.terminal_witnesses) < 2
                ):
                    self.terminal_witnesses[state_hash] = list(path)
            return
        if depth >= self.scenario.max_depth:
            self.truncated = True
            return

        completed = set(done)
        enabled: list[ScheduleOperation] = []
        evaluation_errors = False
        for item in self.scenario.operations:
            if item.operation_id in completed or not set(item.after) <= completed:
                continue
            try:
                ready = _is_enabled(item, state)
            except ScheduleExplorationError as exc:
                evaluation_errors = True
                self.fail({
                    "kind": "operation_error",
                    "operation": item.operation_id,
                    "message": str(exc),
                    "state": _copy_state(state),
                }, path + [item.operation_id])
                continue
            if ready:
                enabled.append(item)
        if not enabled:
            if evaluation_errors:
                return
            self.deadlocks += 1
            blocked = [
                item.operation_id for item in self.scenario.operations
                if item.operation_id not in completed
            ]
            self.fail({
                "kind": "deadlock",
                "message": "No operation is enabled while the scenario still has pending operations.",
                "blocked_operations": blocked,
                "state": _copy_state(state),
            }, path)
            return

        rng = random.Random(self.seed ^ int(_digest({"done": sorted(done), "path": path})[:16], 16))
        rng.shuffle(enabled)
        selected = enabled
        if self.por and len(enabled) > 1 and all(
            _independent(enabled[i], enabled[j])
            for i in range(len(enabled)) for j in range(i + 1, len(enabled))
        ):
            selected = enabled[:1]
            self.pruned += len(enabled) - 1

        for operation in selected:
            if self.schedules >= self.max_schedules or self.states_visited >= self.max_states:
                self.truncated = True
                break
            try:
                next_state = _apply(operation, state)
            except (ScheduleExplorationError, KeyError, IndexError, TypeError, ValueError) as exc:
                self.fail({
                    "kind": "operation_error",
                    "operation": operation.operation_id,
                    "message": str(exc),
                    "state": _copy_state(state),
                }, path + [operation.operation_id])
                continue
            self.visit(
                next_state,
                frozenset((*done, operation.operation_id)),
                path + [operation.operation_id],
                depth + 1,
            )


def _replay_selected(
    scenario: ScheduleScenario,
    schedule: Sequence[str],
    *,
    blocked: Sequence[str] = (),
) -> dict[str, Any] | None:
    selected_ids = set(schedule) | set(blocked)
    operations = [item for item in scenario.operations if item.operation_id in selected_ids]
    if not operations:
        initial_state = _copy_state(scenario.initial_state)
        violation = _check_invariants(scenario, initial_state, terminal=False)
        if violation is None:
            violation = _check_invariants(scenario, initial_state, terminal=True)
        return {**violation, "schedule": []} if violation is not None else None
    # A reduced trace must retain every causal predecessor of each retained op.
    if any(not set(item.after) <= selected_ids for item in operations):
        return None
    rewritten = tuple(
        ScheduleOperation(
            item.operation_id, item.task, item.kind, item.target, item.queue,
            item.source, item.value, item.capacity,
            item.after, item.when, item._when_tree,
        )
        for item in operations
    )
    candidate = ScheduleScenario(
        scenario.name, scenario.initial_state, rewritten, scenario.invariants,
        max(scenario.max_depth, len(rewritten)), scenario.max_states,
        scenario.max_schedules, False, False, scenario.source_path,
    )
    by_id = {item.operation_id: item for item in candidate.operations}
    state = _copy_state(candidate.initial_state)
    done: set[str] = set()
    for operation_id in schedule:
        operation = by_id.get(operation_id)
        if operation is None:
            return None
        if not set(operation.after) <= done:
            return None
        try:
            ready = _is_enabled(operation, state)
        except ScheduleExplorationError as exc:
            return {
                "kind": "operation_error",
                "operation": operation.operation_id,
                "message": str(exc),
                "state": _copy_state(state),
                "schedule": list(schedule[:len(done)]) + [operation_id],
            }
        if not ready:
            return None
        try:
            state = _apply(operation, state)
        except (ScheduleExplorationError, KeyError, IndexError, TypeError, ValueError) as exc:
            return {
                "kind": "operation_error",
                "operation": operation.operation_id,
                "message": str(exc),
                "state": _copy_state(state),
                "schedule": list(schedule[:len(done)]) + [operation_id],
            }
        done.add(operation_id)
        failure = _check_invariants(candidate, state, terminal=False)
        if failure is not None:
            return {**failure, "schedule": [item for item in schedule if item in done]}

    if blocked:
        pending = [
            item for item in candidate.operations
            if item.operation_id not in done
        ]
        if not pending:
            return None
        try:
            enabled = [
                item for item in pending
                if set(item.after) <= done and _is_enabled(item, state)
            ]
        except ScheduleExplorationError:
            return None
        if enabled:
            return None
        return {
            "kind": "deadlock",
            "message": "No operation is enabled while the scenario still has pending operations.",
            "blocked_operations": [item.operation_id for item in pending],
            "schedule": list(schedule),
            "state": _copy_state(state),
        }

    if len(done) == len(candidate.operations):
        failure = _check_invariants(candidate, state, terminal=True)
        if failure is not None:
            return {**failure, "schedule": list(schedule)}
    return None


def _replay_terminal_state(
    scenario: ScheduleScenario,
    schedule: Sequence[str],
) -> dict[str, Any] | None:
    selected_ids = set(schedule)
    operations = [item for item in scenario.operations if item.operation_id in selected_ids]
    if len(operations) != len(selected_ids) or len(schedule) != len(selected_ids):
        return None
    if any(not set(item.after) <= selected_ids for item in operations):
        return None
    rewritten = tuple(
        ScheduleOperation(
            item.operation_id, item.task, item.kind, item.target, item.queue,
            item.source, item.value, item.capacity,
            item.after, item.when, item._when_tree,
        )
        for item in operations
    )
    by_id = {item.operation_id: item for item in rewritten}
    state = _copy_state(scenario.initial_state)
    done: set[str] = set()
    for operation_id in schedule:
        operation = by_id.get(operation_id)
        if operation is None or not set(operation.after) <= done:
            return None
        try:
            if not _is_enabled(operation, state):
                return None
            state = _apply(operation, state)
        except (ScheduleExplorationError, KeyError, IndexError, TypeError, ValueError):
            return None
        done.add(operation_id)
    return state if len(done) == len(rewritten) else None


def _shrink_consistency_pair(
    scenario: ScheduleScenario,
    schedules: Sequence[Sequence[str]],
    *,
    budget: int,
) -> tuple[list[list[str]], int]:
    if len(schedules) != 2:
        return [list(item) for item in schedules], 0
    current = [list(schedules[0]), list(schedules[1])]
    if set(current[0]) != set(current[1]) or budget <= 0:
        return current, 0
    attempts = 0
    granularity = 2
    while len(current[0]) >= 2 and attempts < budget:
        operation_ids = current[0]
        chunk_size = max(1, (len(operation_ids) + granularity - 1) // granularity)
        reduced = False
        for start in range(0, len(operation_ids), chunk_size):
            if attempts >= budget:
                break
            removed = set(operation_ids[start:start + chunk_size])
            candidate = [
                [operation_id for operation_id in schedule if operation_id not in removed]
                for schedule in current
            ]
            if not candidate[0] or not candidate[1]:
                continue
            attempts += 1
            first_state = _replay_terminal_state(scenario, candidate[0])
            second_state = _replay_terminal_state(scenario, candidate[1])
            if (
                first_state is not None
                and second_state is not None
                and _digest(first_state) != _digest(second_state)
            ):
                current = candidate
                granularity = max(2, granularity - 1)
                reduced = True
                break
        if not reduced:
            if granularity >= len(current[0]):
                break
            granularity = min(len(current[0]), granularity * 2)
    return current, attempts


def _shrink_failure(
    scenario: ScheduleScenario,
    failure: Mapping[str, Any],
    *,
    budget: int,
) -> tuple[list[str], list[str], int]:
    schedule = list(failure.get("schedule", []))
    blocked = list(failure.get("blocked_operations", [])) if failure.get("kind") == "deadlock" else []
    if budget <= 0 or (not schedule and not blocked):
        return schedule, blocked, 0

    target = (failure.get("kind"), failure.get("invariant"), failure.get("operation"))
    if failure.get("kind") == "deadlock":
        attempts = 0
        granularity = 2
        current_schedule = schedule[:]
        current_blocked = blocked[:]
        while len(current_schedule) + len(current_blocked) >= 2 and attempts < budget:
            combined = current_schedule + current_blocked
            chunk_size = max(1, (len(combined) + granularity - 1) // granularity)
            reduced = False
            for start in range(0, len(combined), chunk_size):
                if attempts >= budget:
                    break
                removed = set(combined[start:start + chunk_size])
                candidate_schedule = [item for item in current_schedule if item not in removed]
                candidate_blocked = [item for item in current_blocked if item not in removed]
                if not candidate_blocked:
                    continue
                attempts += 1
                reproduced = _replay_selected(
                    scenario, candidate_schedule, blocked=candidate_blocked
                )
                if reproduced is not None and reproduced.get("kind") == "deadlock":
                    current_schedule = candidate_schedule
                    current_blocked = candidate_blocked
                    granularity = max(2, granularity - 1)
                    reduced = True
                    break
            if not reduced:
                if granularity >= len(current_schedule) + len(current_blocked):
                    break
                granularity = min(
                    len(current_schedule) + len(current_blocked),
                    granularity * 2,
                )
        return current_schedule, current_blocked, attempts

    if not schedule:
        return schedule, blocked, 0
    observed: set[str] = set()
    for invariant in scenario.invariants:
        observed.update(
            node.id for node in ast.walk(invariant._tree)
            if isinstance(node, ast.Name) and node.id not in {"len", "true", "false", "null"}
        )
    protected = {
        operation.operation_id
        for operation in scenario.operations
        if (operation.reads | operation.writes).intersection(observed)
    }
    attempts = 0
    granularity = 2
    current = schedule[:]
    while len(current) >= 1 and attempts < budget:
        chunk_size = max(1, (len(current) + granularity - 1) // granularity)
        reduced = False
        for start in range(0, len(current), chunk_size):
            if attempts >= budget:
                break
            removed = current[start:start + chunk_size]
            if any(operation_id in protected for operation_id in removed):
                continue
            candidate = current[:start] + current[start + chunk_size:]
            attempts += 1
            reproduced = _replay_selected(scenario, candidate)
            if reproduced is not None and (
                reproduced.get("kind"), reproduced.get("invariant"), reproduced.get("operation")
            ) == target:
                current = candidate
                granularity = max(2, granularity - 1)
                reduced = True
                break
        if not reduced:
            if granularity >= len(current):
                break
            granularity = min(len(current), granularity * 2)
    return current, [], attempts


@dataclass(frozen=True, slots=True)
class ScheduleExplorationResult:
    report: Mapping[str, Any]

    @property
    def passed(self) -> bool:
        return self.report.get("summary", {}).get("status") == "PASS"


def explore_schedules(
    scenario: ScheduleScenario,
    *,
    seed: int = 42,
    max_schedules: int | None = None,
    max_states: int | None = None,
    partial_order_reduction: bool | None = None,
    minimize: bool = True,
    minimize_budget: int = 64,
) -> ScheduleExplorationResult:
    if type(seed) is not int or not 0 <= seed <= 2**64 - 1:
        raise ScheduleExplorationError("seed must be an unsigned 64-bit integer.")
    schedule_limit = scenario.max_schedules if max_schedules is None else _bounded_int(max_schedules, "max_schedules", 1, _MAX_SCHEDULES)
    state_limit = scenario.max_states if max_states is None else _bounded_int(max_states, "max_states", 1, _MAX_STATES)
    requested_por = scenario.partial_order_reduction if partial_order_reduction is None else partial_order_reduction
    if type(requested_por) is not bool:
        raise ScheduleExplorationError("partial_order_reduction must be a boolean.")
    # An invariant checked after each transition is order-sensitive even when
    # the transitions' data footprints are disjoint. Keep all interleavings.
    has_transition_invariants = any(not item.terminal_only for item in scenario.invariants)
    por = requested_por and not has_transition_invariants
    if type(minimize) is not bool:
        raise ScheduleExplorationError("minimize must be a boolean.")
    shrink_budget = _bounded_int(minimize_budget, "minimize_budget", 0, 100_000)
    run = _Exploration(scenario, seed, schedule_limit, state_limit, por, set(), set(), {}, set())
    run.visit(_copy_state(scenario.initial_state), frozenset(), [], 0)

    first_failure = run.first_failure
    if scenario.require_consistent_results and len(run.terminal_states) > 1:
        witnesses = [
            {"terminal_state_hash": state_hash, "schedule": schedule}
            for state_hash, schedule in run.terminal_witnesses.items()
        ]
        finding = {
            "kind": "inconsistent_terminal_state",
            "message": "Successful schedules produced different terminal states.",
            "terminal_state_hashes": sorted(run.terminal_states),
            "witnesses": witnesses,
        }
        run.record_finding(finding)
        first_failure = run.first_failure

    minimized_schedule: list[str] | None = None
    minimized_blocked_operations: list[str] = []
    minimized_schedules: list[list[str]] | None = None
    shrink_attempts = 0
    if first_failure is not None and minimize:
        if first_failure.get("kind") == "inconsistent_terminal_state":
            witness_schedules = [
                item["schedule"] for item in first_failure.get("witnesses", [])
                if isinstance(item, dict) and isinstance(item.get("schedule"), list)
            ]
            if len(witness_schedules) == 2:
                minimized_schedules, shrink_attempts = _shrink_consistency_pair(
                    scenario, witness_schedules, budget=shrink_budget
                )
        else:
            (
                minimized_schedule,
                minimized_blocked_operations,
                shrink_attempts,
            ) = _shrink_failure(scenario, first_failure, budget=shrink_budget)

    summary = {
        "status": "FAIL" if run.findings else "INCOMPLETE" if run.truncated else "PASS",
        "states_visited": run.states_visited,
        "schedules_explored": run.schedules,
        "terminal_states": len(run.terminal_states),
        "deadlocks": run.deadlocks,
        "findings": run.findings_total,
        "findings_truncated": run.findings_total > len(run.findings),
        "partial_order_reduction": por,
        "pruned_branches": run.pruned,
        "truncated": run.truncated,
    }
    report: dict[str, Any] = {
        "format": REPORT_FORMAT,
        "version": 1,
        "scenario": scenario.name,
        "source": scenario.source_path,
        "seed": seed,
        "limits": {
            "max_depth": scenario.max_depth,
            "max_states": state_limit,
            "max_schedules": schedule_limit,
        },
        "summary": summary,
        "findings": run.findings[:100],
        "first_failure": None,
    }
    if first_failure is not None:
        report["first_failure"] = {
            **dict(first_failure),
            "minimized_schedule": minimized_schedule,
            "minimized_blocked_operations": minimized_blocked_operations,
            "minimized_schedules": minimized_schedules,
            "shrink_attempts": shrink_attempts,
            "minimized_reproduced": (
                (
                    minimized_schedules is not None
                    and len(minimized_schedules) == 2
                    and (first_state := _replay_terminal_state(scenario, minimized_schedules[0])) is not None
                    and (second_state := _replay_terminal_state(scenario, minimized_schedules[1])) is not None
                    and _digest(first_state) != _digest(second_state)
                )
                if first_failure.get("kind") == "inconsistent_terminal_state"
                else (
                    minimized_schedule is not None
                    and (
                        lambda reproduced: reproduced is not None
                        and reproduced.get("kind") == first_failure.get("kind")
                        and reproduced.get("invariant") == first_failure.get("invariant")
                        and reproduced.get("operation") == first_failure.get("operation")
                        and (
                            first_failure.get("kind") != "deadlock"
                            or set(reproduced.get("blocked_operations", []))
                            == set(minimized_blocked_operations)
                        )
                    )(
                        _replay_selected(
                            scenario,
                            minimized_schedule,
                            blocked=minimized_blocked_operations,
                        )
                    )
                )
            ),
        }
    return ScheduleExplorationResult(report)


def run_schedule_file(
    path: str | Path,
    *,
    seed: int = 42,
    max_schedules: int | None = None,
    max_states: int | None = None,
    partial_order_reduction: bool | None = None,
    minimize: bool = True,
    minimize_budget: int = 64,
) -> ScheduleExplorationResult:
    scenario = load_scenario(path)
    return explore_schedules(
        scenario, seed=seed, max_schedules=max_schedules, max_states=max_states,
        partial_order_reduction=partial_order_reduction, minimize=minimize,
        minimize_budget=minimize_budget,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="rifai-schedule-explore",
        description="Explore bounded concurrent schedules and report invariant/deadlock failures.",
    )
    parser.add_argument("scenario", type=Path, help="Path to a .schedule.json scenario.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-schedules", type=int)
    parser.add_argument("--max-states", type=int)
    parser.add_argument("--no-por", action="store_true")
    parser.add_argument("--no-minimize", action="store_true")
    parser.add_argument("--minimize-budget", type=int, default=64)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("-o", "--output", type=Path)
    args = parser.parse_args(argv)
    if (
        args.output is not None
        and args.output.expanduser().resolve() == args.scenario.expanduser().resolve()
    ):
        print("Schedule exploration error: report output must not overwrite the scenario file.")
        return 2
    try:
        result = run_schedule_file(
            args.scenario, seed=args.seed, max_schedules=args.max_schedules,
            max_states=args.max_states,
            partial_order_reduction=False if args.no_por else None,
            minimize=not args.no_minimize, minimize_budget=args.minimize_budget,
        )
    except (ScheduleExplorationError, OSError) as exc:
        print(f"Schedule exploration error: {exc}")
        return 2
    rendered = (
        json.dumps(result.report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.format == "json"
        else (
            "Rifa'i Schedule Exploration — "
            + str(result.report["summary"]["status"]) + "\n"
            + f"Scenario: {result.report['scenario']}\n"
            + "States: {states_visited} | schedules: {schedules_explored} | "
              "deadlocks: {deadlocks} | POR pruned: {pruned_branches}\n".format(**result.report["summary"])
            + "".join(
                f"Finding: {item['kind']}: {item['message']}\n"
                for item in result.report["findings"]
            )
        )
    )
    if args.output:
        output = args.output.expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.name + ".tmp")
        temporary.write_text(rendered, encoding="utf-8", newline="\n")
        temporary.replace(output)
    else:
        print(rendered, end="" if rendered.endswith("\n") else "\n")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
