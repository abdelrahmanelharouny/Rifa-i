"""Conservative effect classification for IR optimization.

The optimizer distinguishes memory effects, observable effects, potentially
trapping operations, and total/speculatable operations. This keeps global
value reuse and loop motion separate from the more permissive notion of
operations that merely do not write memory.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from rifai.bytecode.instructions import Opcode
from rifai.ir.model import IROperation, IRFunction, IRModule


@dataclass(frozen=True, slots=True)
class IROperationEffects:
    side_effecting: bool
    reads_memory: bool
    writes_memory: bool
    may_trap: bool
    speculatable: bool
    removable_if_dead: bool
    commonable: bool


@dataclass(frozen=True, slots=True)
class IRSideEffectSummary:
    operation_count: int
    side_effecting_operations: int
    memory_reads: int
    memory_writes: int
    potentially_trapping_operations: int
    speculatable_operations: int


class IRSideEffectAnalysis:
    """Classify the effects of Rifa'i IR operations conservatively."""

    _WRITES_MEMORY = frozenset({
        Opcode.STORE_LOCAL,
        Opcode.STORE_GLOBAL,
        Opcode.ARRAY_SET,
        Opcode.ARRAY_PUSH,
        Opcode.ARRAY_POP,
        Opcode.FIELD_SET,
    })
    _OBSERVABLE = frozenset({
        Opcode.STORE_LOCAL,
        Opcode.STORE_GLOBAL,
        Opcode.ARRAY_SET,
        Opcode.ARRAY_PUSH,
        Opcode.ARRAY_POP,
        Opcode.FIELD_SET,
        Opcode.CALL,
        Opcode.CALL_INDIRECT,
        Opcode.MAKE_CLOSURE,
        Opcode.TASK_SCOPE_ENTER,
        Opcode.TASK_SCOPE_EXIT,
        Opcode.TASK_SPAWN,
        Opcode.TASK_AWAIT,
        Opcode.TASK_CANCEL,
        Opcode.ACTOR_NEW,
        Opcode.ACTOR_SEND,
        Opcode.ACTOR_ASK,
        Opcode.PRINT,
    })
    _READS_MEMORY = frozenset({
        Opcode.LOAD_LOCAL,
        Opcode.LOAD_GLOBAL,
        Opcode.ARRAY_GET,
        Opcode.LENGTH,
        Opcode.FIELD_GET,
    })
    _MAY_TRAP = frozenset({
        Opcode.LOAD_LOCAL,
        Opcode.LOAD_GLOBAL,
        Opcode.ARRAY_NEW_INT,
        Opcode.ARRAY_NEW_FLOAT,
        Opcode.ARRAY_NEW_BOOL,
        Opcode.ARRAY_NEW_STRING,
        Opcode.ARRAY_NEW_TYPED,
        Opcode.ARRAY_GET,
        Opcode.ARRAY_SET,
        Opcode.LENGTH,
        Opcode.ARRAY_PUSH,
        Opcode.ARRAY_POP,
        Opcode.STRUCT_NEW,
        Opcode.FIELD_GET,
        Opcode.FIELD_SET,
        Opcode.ENUM_NEW,
        Opcode.ENUM_NEW_PAYLOAD,
        Opcode.ENUM_GET,
        Opcode.CALL,
        Opcode.CALL_INDIRECT,
        Opcode.MAKE_CLOSURE,
        Opcode.TASK_SCOPE_ENTER,
        Opcode.TASK_SCOPE_EXIT,
        Opcode.TASK_SPAWN,
        Opcode.TASK_AWAIT,
        Opcode.TASK_CANCEL,
        Opcode.ACTOR_NEW,
        Opcode.ACTOR_SEND,
        Opcode.ACTOR_ASK,
        Opcode.ADD,
        Opcode.SUBTRACT,
        Opcode.MULTIPLY,
        Opcode.DIVIDE,
        Opcode.MODULO,
        Opcode.NEGATE,
    })
    # This subset is total once its input types have passed IR verification.
    # It can be speculated into a loop preheader without moving a runtime fault.
    _SPECULATABLE = frozenset({
        Opcode.CONSTANT,
        Opcode.NOT,
        Opcode.EQUAL,
        Opcode.NOT_EQUAL,
        Opcode.LESS,
        Opcode.LESS_EQUAL,
        Opcode.GREATER,
        Opcode.GREATER_EQUAL,
        Opcode.AND,
        Opcode.OR,
        Opcode.ENUM_IS,
    })
    # Reuse is safe for deterministic operations over immutable SSA values.
    # Arithmetic may trap, but a dominating first evaluation would already
    # have raised the same fault before any later common use could be reached.
    _COMMONABLE = frozenset({
        Opcode.CONSTANT,
        Opcode.LOAD_LOCAL,
        Opcode.NEGATE,
        Opcode.NOT,
        Opcode.ADD,
        Opcode.SUBTRACT,
        Opcode.MULTIPLY,
        Opcode.DIVIDE,
        Opcode.MODULO,
        # Equality on enums can observe mutable array references nested in
        # payloads. Until the optimizer tracks heap-memory versions, these
        # comparisons must not be reused across intervening mutations.
        Opcode.LESS,
        Opcode.LESS_EQUAL,
        Opcode.GREATER,
        Opcode.GREATER_EQUAL,
        Opcode.AND,
        Opcode.OR,
    })
    _REMOVABLE_IF_DEAD = _SPECULATABLE

    def effects(self, opcode: Opcode) -> IROperationEffects:
        """Return the conservative effect contract for an opcode."""
        writes = opcode in self._WRITES_MEMORY
        reads = opcode in self._READS_MEMORY
        trap = opcode in self._MAY_TRAP
        side_effecting = opcode in self._OBSERVABLE
        speculatable = opcode in self._SPECULATABLE
        return IROperationEffects(
            side_effecting=side_effecting,
            reads_memory=reads,
            writes_memory=writes,
            may_trap=trap,
            speculatable=speculatable,
            removable_if_dead=opcode in self._REMOVABLE_IF_DEAD,
            commonable=opcode in self._COMMONABLE,
        )


    @classmethod
    def is_commonable(
        cls,
        operation: IROperation,
        value_types: dict[int, str | None],
    ) -> bool:
        """Allow equality CSE only when operands are immutable primitive values."""
        if operation.opcode in (Opcode.EQUAL, Opcode.NOT_EQUAL):
            return cls.is_speculatable(operation, value_types)
        return cls().effects(operation.opcode).commonable

    @staticmethod
    def is_speculatable(
        operation: IROperation,
        value_types: dict[int, str | None],
    ) -> bool:
        """Require complete, valid static input types before moving an op."""
        if operation.opcode is Opcode.CONSTANT:
            return not operation.inputs
        input_types = tuple(value_types.get(item) for item in operation.inputs)
        if not input_types or any(item is None for item in input_types):
            return False
        if operation.opcode is Opcode.NOT:
            return input_types == ("bool",)
        if operation.opcode is Opcode.ENUM_IS:
            return len(input_types) == 1 and input_types[0] == operation.operand.split("|", 1)[0]
        if operation.opcode in (Opcode.AND, Opcode.OR):
            return input_types == ("bool", "bool")
        if operation.opcode in (Opcode.EQUAL, Opcode.NOT_EQUAL):
            return (
                len(input_types) == 2
                and input_types[0] == input_types[1]
                and input_types[0] in ("int", "float", "bool", "string")
            )
        if operation.opcode in (
            Opcode.LESS, Opcode.LESS_EQUAL, Opcode.GREATER, Opcode.GREATER_EQUAL,
        ):
            return (
                len(input_types) == 2
                and input_types[0] == input_types[1]
                and input_types[0] in ("int", "float")
            )
        return False

    @classmethod
    def is_removable_if_dead(
        cls,
        operation: IROperation,
        value_types: dict[int, str | None],
    ) -> bool:
        """A dead result is removable only when its operation is total."""
        return (
            cls().effects(operation.opcode).removable_if_dead
            and cls.is_speculatable(operation, value_types)
        )


    def analyze(self, module: IRModule) -> IRSideEffectSummary:
        """Aggregate effect information across all functions in a module."""
        operations = [
            operation
            for function in (module.main, *module.functions)
            for block in function.blocks
            for operation in block.operations
        ]
        classified = [self.effects(item.opcode) for item in operations]
        return IRSideEffectSummary(
            operation_count=len(operations),
            side_effecting_operations=sum(item.side_effecting for item in classified),
            memory_reads=sum(item.reads_memory for item in classified),
            memory_writes=sum(item.writes_memory for item in classified),
            potentially_trapping_operations=sum(item.may_trap for item in classified),
            speculatable_operations=sum(item.speculatable for item in classified),
        )


@dataclass(frozen=True, slots=True)
class IRCapabilityEffectResult:
    """Effect rows reconstructed from optimized IR, plus contract diagnostics."""

    module: IRModule
    diagnostics: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return not self.diagnostics


_CORE_CAPABILITIES = frozenset({
    "ConsoleWrite",
    "FileRead",
    "FileWrite",
    "State",
})


def _function_effect_row(signature: object) -> tuple[str, ...] | None:
    """Extract the outer callable effect row without confusing nested parameters."""
    if not isinstance(signature, str) or not signature.startswith("fn("):
        return None
    depth = 0
    close = -1
    for index, character in enumerate(signature[2:], start=2):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                close = index
                break
    if close < 0 or not signature.startswith("->", close + 1):
        return None
    result_type = signature[close + 3:]
    # CALL_INDIRECT operands carry the invocation's closed effect row as the
    # final suffix, even when the callable returns another function. Strip
    # that suffix before recursively interpreting the result type; otherwise
    # a known curried closure is misclassified as an unresolved callback.
    marker = result_type.find("!{")
    if marker < 0:
        return None
    if not result_type.endswith("}") or result_type.find("!{", marker + 2) >= 0:
        return None
    raw = result_type[marker + 2:-1]
    effects = tuple(raw.split(",")) if raw else ()
    if effects != tuple(sorted(set(effects))) or set(effects) - _CORE_CAPABILITIES:
        return None
    return effects


def infer_ir_effects(module: IRModule) -> IRCapabilityEffectResult:
    """Rebuild function and entry effect rows from verified, optimized IR.

    The source analyzer provides closed declared contracts. This pass reconstructs
    actual effects after IR transformations so that lowering never trusts stale
    pre-optimization summaries. Legacy IR versions retain their original
    metadata-free behavior.
    """
    if not isinstance(module, IRModule):
        raise TypeError("module must be an IRModule.")
    from rifai.bytecode.module import EFFECTS_FORMAT_VERSION
    from rifai.stdlib import BUILTIN_FUNCTIONS, FILE_IO_FUNCTIONS

    if module.format_version < EFFECTS_FORMAT_VERSION:
        return IRCapabilityEffectResult(module, ())

    functions = {item.name: item for item in module.functions}
    direct_effects: dict[str, set[str]] = {
        name: set() for name in functions
    }
    call_edges: dict[str, set[str]] = {
        name: set() for name in functions
    }
    diagnostics: list[str] = []

    def scan(function: IRFunction) -> tuple[set[str], set[str]]:
        effects: set[str] = set()
        calls: set[str] = set()
        for block in function.blocks:
            for operation in block.operations:
                opcode = operation.opcode
                operand = operation.operand
                if opcode is Opcode.PRINT:
                    effects.add("ConsoleWrite")
                elif opcode in {
                    Opcode.STORE_GLOBAL,
                    Opcode.ARRAY_SET,
                    Opcode.ARRAY_PUSH,
                    Opcode.ARRAY_POP,
                    Opcode.FIELD_SET,
                    Opcode.ACTOR_NEW,
                }:
                    effects.add("State")
                elif opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                    # Actor message dispatch is an observable state transition.
                    # Its handler executes on a later scheduler turn, so model
                    # it as a call-graph edge before rebuilding closed effect rows.
                    effects.add("State")
                    parts = operand.split("|", 2) if isinstance(operand, str) else ()
                    actor_name, method_name = parts[:2] if len(parts) == 3 else (None, None)
                    actor = next(
                        (item for item in module.actor_definitions if item.name == actor_name),
                        None,
                    )
                    method = next(
                        (item for item in actor.methods if item.name == method_name),
                        None,
                    ) if actor is not None else None
                    target_name = method.function_name if method is not None else None
                    if target_name in functions:
                        calls.add(target_name)
                    else:
                        # An unresolved actor descriptor is malformed or outside
                        # the verifier's assumptions; never infer it as pure.
                        effects.update(_CORE_CAPABILITIES)
                elif opcode in (Opcode.CALL, Opcode.TASK_SPAWN):
                    if not isinstance(operand, str):
                        effects.update(_CORE_CAPABILITIES)
                    elif operand in FILE_IO_FUNCTIONS:
                        effects.add(
                            "FileWrite" if operand == "write_text" else "FileRead"
                        )
                    elif operand in {"push", "pop"}:
                        effects.add("State")
                    elif operand in functions:
                        calls.add(operand)
                    elif operand in BUILTIN_FUNCTIONS:
                        # The remaining standard-library intrinsics are pure.
                        pass
                    else:
                        # Unknown host/FFI targets are not allowed to silently
                        # disappear from the inferred capability set.
                        effects.update(_CORE_CAPABILITIES)
                elif opcode is Opcode.CALL_INDIRECT:
                    row = _function_effect_row(operand)
                    if row is None:
                        # An unresolved callback must be treated as maximally
                        # effectful; source lowering normally supplies an inferred
                        # row even when its source-level type omitted one.
                        effects.update(_CORE_CAPABILITIES)
                    else:
                        effects.update(row)
        return effects, calls

    for name, function in functions.items():
        effects, calls = scan(function)
        direct_effects[name].update(effects)
        call_edges[name].update(calls)

    entry_direct, entry_calls = scan(module.main)
    inferred = {
        name: set(effects) for name, effects in direct_effects.items()
    }
    changed = True
    while changed:
        changed = False
        for name in sorted(functions):
            combined = set(direct_effects[name])
            for target in sorted(call_edges[name]):
                combined.update(inferred.get(target, _CORE_CAPABILITIES))
            if combined != inferred[name]:
                inferred[name] = combined
                changed = True

    declared_rows = dict(module.declared_effects)
    for name, effects in inferred.items():
        declared = declared_rows.get(name)
        if declared is None:
            continue
        unknown = sorted(set(declared) - _CORE_CAPABILITIES)
        if unknown:
            diagnostics.append(
                f"IR function '{name}' declares unknown effect(s): {', '.join(unknown)}."
            )
        excess = sorted(effects - set(declared))
        if excess:
            diagnostics.append(
                f"IR effect contract violation in '{name}': optimized IR requires "
                f"{{{', '.join(sorted(effects))}}}, but the declared row is "
                f"{{{', '.join(declared)}}}; excess effect(s): {', '.join(excess)}."
            )

    entry_effects = set(entry_direct)
    for target in entry_calls:
        entry_effects.update(inferred.get(target, _CORE_CAPABILITIES))

    updated_functions = tuple(
        replace(function, effects=tuple(sorted(inferred[function.name])))
        for function in module.functions
    )
    updated_module = replace(
        module,
        functions=updated_functions,
        required_effects=tuple(sorted(entry_effects)),
    )
    return IRCapabilityEffectResult(updated_module, tuple(diagnostics))