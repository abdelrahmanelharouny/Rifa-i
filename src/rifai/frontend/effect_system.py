"""Source-level effect inference, effect contracts, and call-graph propagation."""

from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from typing import Iterable

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.frontend.ast_nodes import (
    ASTNode,
    AssignmentStatement,
    FunctionCallExpression,
    FunctionDeclaration,
    ImportDeclaration,
    StructDeclaration,
    EnumDeclaration,
    TraitDeclaration,
    TraitImplementation,
    IndexAssignmentStatement,
    LambdaExpression,
    MemberAssignmentStatement,
    MethodCallExpression,
    PrintStatement,
    Program,
    ReturnStatement,
    SpawnExpression,
    SourceSpan,
    VariableDeclaration,
    VariableExpression,
)
from rifai.frontend.semantic import SemanticResult
from rifai.frontend.symbol_table import FunctionSymbol, VariableSymbol
from rifai.frontend.types import FunctionType

CORE_EFFECTS = frozenset({"ConsoleWrite", "FileRead", "FileWrite", "State"})
_DYNAMIC_EFFECTS = CORE_EFFECTS


@dataclass(frozen=True, slots=True)
class EffectAnalysis:
    """Immutable effect rows inferred for functions and the executable entry point."""

    function_effects: tuple[tuple[str, tuple[str, ...]], ...]
    declared_effects: tuple[tuple[str, tuple[str, ...] | None], ...]
    entry_effects: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    indirect_call_effects: tuple[tuple[int, tuple[str, ...]], ...] = ()
    indirect_call_targets: tuple[
        tuple[int, tuple[str, ...], tuple[str, ...], bool], ...
    ] = ()

    def effects_for_indirect_call(self, expression: ASTNode) -> tuple[str, ...]:
        """Return the inferred effect row for one indirect call expression."""
        return dict(self.indirect_call_effects).get(id(expression), ())

    def effects_for(self, function_name: str) -> tuple[str, ...]:
        """Return the inferred closed effect row for one function."""
        return dict(self.function_effects).get(function_name, ())

    def as_dict(self) -> dict[str, object]:
        """Serialize deterministic inference evidence for analysis and reports."""
        return {
            "entry_effects": list(self.entry_effects),
            "functions": {
                name: {
                    "inferred": list(effects),
                    "declared": None if declared is None else list(declared),
                }
                for (name, effects), (_, declared) in zip(
                    self.function_effects, self.declared_effects
                )
            },
            "indirect_calls": [
                {
                    "expression_id": expression_id,
                    "targets": list(targets),
                    "declared": list(stated),
                    "unknown": unknown,
                    "inferred": list(
                        dict(self.indirect_call_effects).get(expression_id, ())
                    ),
                }
                for expression_id, targets, stated, unknown
                in self.indirect_call_targets
            ],
        }


@dataclass(frozen=True, slots=True)
class _FunctionUnit:
    name: str
    body: ASTNode
    span: SourceSpan
    declared: tuple[str, ...] | None


def _walk_nodes(root: ASTNode, *, skip_lambdas: bool = False) -> Iterable[ASTNode]:
    """Walk only AST nodes, keeping scopes separate from nested lambda bodies."""
    yield root
    if not is_dataclass(root):
        return
    for field in fields(root):
        child = getattr(root, field.name)
        children = child if isinstance(child, tuple) else (child,)
        for item in children:
            if not isinstance(item, ASTNode):
                continue
            if skip_lambdas and isinstance(item, LambdaExpression):
                continue
            yield from _walk_nodes(item, skip_lambdas=skip_lambdas)


def _function_effect_annotation(unit: _FunctionUnit) -> tuple[str, ...] | None:
    return unit.declared


class EffectAnalyzer:
    """Infer effects to a fixed point and validate explicit signature upper bounds."""

    def analyze(self, program: Program, semantic: SemanticResult) -> EffectAnalysis:
        if not isinstance(program, Program):
            raise TypeError("program must be a Program.")
        if not isinstance(semantic, SemanticResult):
            raise TypeError("semantic must be a SemanticResult.")

        units: dict[str, _FunctionUnit] = {}
        for declaration in program.declarations:
            if isinstance(declaration, FunctionDeclaration):
                units[declaration.name] = _FunctionUnit(
                    declaration.name,
                    declaration.body,
                    declaration.span,
                    declaration.effect_annotation,
                )
        for expression, symbol in semantic.lambda_function_bindings.items():
            # The AST is recovered by identity below; this avoids synthetic names
            # leaking into user diagnostics while keeping closures in the effect graph.
            lambda_node = next(
                (node for node in _walk_nodes(program) if id(node) == expression),
                None,
            )
            if isinstance(lambda_node, LambdaExpression):
                units[symbol.name] = _FunctionUnit(
                    symbol.name,
                    lambda_node.body,
                    lambda_node.span,
                    lambda_node.effect_annotation,
                )

        variable_targets: dict[int, set[str]] = {}
        variable_effects: dict[int, set[str]] = {}
        returned_callable_targets: dict[str, set[str]] = {
            name: set() for name in units
        }
        effect_constraints: list[
            tuple[SourceSpan, str, ASTNode, tuple[str, ...]]
        ] = []

        def callable_info(
            expression: ASTNode | None,
        ) -> tuple[set[str], set[str], bool]:
            """Return statically known targets, declared row, and unknown-state flag."""
            targets: set[str] = set()
            stated: set[str] = set()
            has_known_row = False
            if isinstance(expression, VariableExpression):
                referenced = semantic.function_reference_bindings.get(id(expression))
                if referenced is not None:
                    targets.add(referenced.name)
                    if referenced.effects is not None:
                        stated.update(referenced.effects)
                        has_known_row = True
                source = semantic.variable_bindings.get(id(expression))
                if source is not None:
                    targets.update(variable_targets.get(id(source), set()))
                    stated.update(variable_effects.get(id(source), set()))
                    source_type = source.rifai_type
                    if isinstance(source_type, FunctionType) and source_type.effects is not None:
                        stated.update(source_type.effects)
                        has_known_row = True
            elif isinstance(expression, LambdaExpression):
                target = semantic.lambda_function_bindings.get(id(expression))
                if target is not None:
                    targets.add(target.name)
                if expression.effect_annotation is not None:
                    stated.update(expression.effect_annotation)
                    has_known_row = True
            elif isinstance(expression, FunctionCallExpression):
                called = semantic.function_bindings.get(id(expression))
                if called is not None:
                    targets.update(returned_callable_targets.get(called.name, set()))
                    if (
                        isinstance(called.return_type, FunctionType)
                        and called.return_type.effects is not None
                    ):
                        stated.update(called.return_type.effects)
                        has_known_row = True
                invoked = semantic.indirect_call_bindings.get(id(expression))
                if invoked is not None:
                    # Calling a closure that itself came from a factory is also
                    # a callable-producing expression. Follow the known closure
                    # target(s), then inspect the callable targets they return.
                    invoked_targets = variable_targets.get(id(invoked), set())
                    for invoked_name in invoked_targets:
                        targets.update(
                            returned_callable_targets.get(invoked_name, set())
                        )
                    invoked_type = invoked.rifai_type
                    if (
                        isinstance(invoked_type, FunctionType)
                        and isinstance(invoked_type.return_type, FunctionType)
                        and invoked_type.return_type.effects is not None
                    ):
                        stated.update(invoked_type.return_type.effects)
                        has_known_row = True
            expression_type = (
                semantic.expression_types.get(id(expression))
                if expression is not None else None
            )
            if isinstance(expression_type, FunctionType) and expression_type.effects is not None:
                stated.update(expression_type.effects)
                has_known_row = True
            return targets, stated, not targets and not has_known_row

        def add_effect_constraint(
            expected: FunctionType,
            expression: ASTNode,
            span: SourceSpan,
            label: str,
        ) -> None:
            if expected.effects is None:
                return
            effect_constraints.append((
                span,
                label,
                expression,
                expected.effects,
            ))

        def record_callable(symbol: VariableSymbol | None, expression: ASTNode | None) -> bool:
            if symbol is None or expression is None:
                return False
            target_names, row, _unknown = callable_info(expression)
            targets = variable_targets.setdefault(id(symbol), set())
            rows = variable_effects.setdefault(id(symbol), set())
            before = (len(targets), len(rows))
            targets.update(target_names)
            rows.update(row)
            return before != (len(targets), len(rows))

        callable_nodes = tuple(_walk_nodes(program))
        for node in callable_nodes:
            if isinstance(node, VariableDeclaration):
                bound = semantic.variable_bindings.get(id(node))
                record_callable(bound, node.initializer)
                if bound is not None and isinstance(bound.rifai_type, FunctionType):
                    add_effect_constraint(
                        bound.rifai_type,
                        node.initializer,
                        node.initializer.span,
                        f"initializer of '{node.name}'",
                    )
            elif isinstance(node, AssignmentStatement):
                bound = semantic.variable_bindings.get(id(node))
                record_callable(bound, node.value)
                if bound is not None and isinstance(bound.rifai_type, FunctionType):
                    add_effect_constraint(
                        bound.rifai_type,
                        node.value,
                        node.value.span,
                        f"assignment to '{node.name}'",
                    )

        # Propagate known returned closures through factory calls and local aliases.
        changed_callables = True
        while changed_callables:
            changed_callables = False
            for name, unit in units.items():
                targets = returned_callable_targets.setdefault(name, set())
                before = len(targets)
                for returned in _walk_nodes(unit.body, skip_lambdas=True):
                    if isinstance(returned, ReturnStatement) and returned.value is not None:
                        returned_targets, _row, _unknown = callable_info(returned.value)
                        targets.update(returned_targets)
                if len(targets) != before:
                    changed_callables = True
            for node in callable_nodes:
                if isinstance(node, VariableDeclaration):
                    changed_callables = record_callable(
                        semantic.variable_bindings.get(id(node)), node.initializer
                    ) or changed_callables
                elif isinstance(node, AssignmentStatement):
                    changed_callables = record_callable(
                        semantic.variable_bindings.get(id(node)), node.value
                    ) or changed_callables
                elif isinstance(node, FunctionCallExpression):
                    target = semantic.function_bindings.get(id(node))
                    if target is not None:
                        for index, argument in enumerate(node.arguments):
                            if index >= len(target.params):
                                continue
                            parameter = target.params[index]
                            if not isinstance(parameter.rifai_type, FunctionType):
                                continue
                            argument_targets, argument_row, _unknown = callable_info(argument)
                            targets = variable_targets.setdefault(id(parameter), set())
                            rows = variable_effects.setdefault(id(parameter), set())
                            before = (len(targets), len(rows))
                            targets.update(argument_targets)
                            rows.update(argument_row)
                            if before != (len(targets), len(rows)):
                                changed_callables = True

            # Callable values captured by lambdas keep the statically known target
            # set of their source variables, including captures forwarded through
            # nested closure environments.
            for expression_id, captures in semantic.lambda_captures.items():
                sources = semantic.lambda_capture_sources.get(expression_id, ())
                for capture, source in zip(captures, sources):
                    capture_targets = variable_targets.setdefault(id(capture), set())
                    capture_rows = variable_effects.setdefault(id(capture), set())
                    source_targets = variable_targets.get(id(source), set())
                    source_rows = variable_effects.get(id(source), set())
                    before = (len(capture_targets), len(capture_rows))
                    capture_targets.update(source_targets)
                    capture_rows.update(source_rows)
                    if before != (len(capture_targets), len(capture_rows)):
                        changed_callables = True

        direct_effects: dict[str, set[str]] = {name: set() for name in units}
        call_edges: dict[str, set[str]] = {name: set() for name in units}
        actor_effects_by_owner: dict[str, set[str]] = {}
        actor_calls_by_owner: dict[str, set[str]] = {}
        actor_entry_effects: set[str] = set()
        actor_entry_calls: set[str] = set()
        for expression_id, owner_name in semantic.actor_message_call_owners.items():
            actor_method = semantic.actor_method_bindings.get(expression_id)
            target_name = actor_method.function_name if actor_method is not None else None
            if owner_name is None:
                effects_for_owner = actor_entry_effects
                calls_for_owner = actor_entry_calls
            elif owner_name in units:
                effects_for_owner = actor_effects_by_owner.setdefault(owner_name, set())
                calls_for_owner = actor_calls_by_owner.setdefault(owner_name, set())
            else:
                # A message call whose owning function cannot be identified is
                # conservatively treated as an entry-point dynamic capability.
                actor_entry_effects.update(_DYNAMIC_EFFECTS)
                continue
            effects_for_owner.add("State")
            if target_name and target_name in units:
                calls_for_owner.add(target_name)
            else:
                effects_for_owner.update(_DYNAMIC_EFFECTS)

        indirect_call_targets: dict[
            int, tuple[tuple[str, ...], tuple[str, ...], bool]
        ] = {}
        diagnostics: list[Diagnostic] = []

        def add_diagnostic(span: SourceSpan, message: str) -> None:
            diagnostics.append(Diagnostic(
                phase=DiagnosticPhase.SEMANTIC,
                message=message,
                line=span.line,
                column=span.column,
                start_offset=span.start_offset,
                end_offset=span.end_offset,
            ))

        def scan_scope(root: ASTNode, owner: str | None) -> tuple[set[str], set[str]]:
            effects: set[str] = set()
            calls: set[str] = set()
            for node in _walk_nodes(root, skip_lambdas=True):
                if isinstance(node, PrintStatement):
                    effects.add("ConsoleWrite")
                elif isinstance(node, SpawnExpression):
                    # Creating an actor allocates an identity and initializes
                    # actor-owned state. Task spawns retain their structured
                    # concurrency semantics and do not use this capability row.
                    if id(node.call) in semantic.actor_spawn_bindings:
                        effects.add("State")
                elif isinstance(node, VariableDeclaration):
                    symbol = semantic.variable_bindings.get(id(node))
                    if symbol is not None and symbol.is_global:
                        effects.add("State")
                elif isinstance(node, (IndexAssignmentStatement, MemberAssignmentStatement)):
                    effects.add("State")
                elif isinstance(node, AssignmentStatement):
                    symbol = semantic.variable_bindings.get(id(node))
                    if symbol is not None and symbol.is_global:
                        effects.add("State")
                elif isinstance(node, FunctionCallExpression):
                    name = node.callee
                    if name in {"read_text", "file_exists"}:
                        effects.add("FileRead")
                    elif name == "write_text":
                        effects.add("FileWrite")
                    elif name in {"push", "pop"}:
                        effects.add("State")
                    if id(node) in semantic.constructor_bindings:
                        # Struct construction lowers to STRUCT_NEW plus FIELD_SET
                        # for its initial fields; account for those writes here.
                        effects.add("State")
                    target = semantic.function_bindings.get(id(node))
                    if target is not None and target.name in units:
                        calls.add(target.name)
                        for index, argument in enumerate(node.arguments):
                            if index < len(target.params):
                                expected = target.params[index].rifai_type
                                if isinstance(expected, FunctionType):
                                    add_effect_constraint(
                                        expected,
                                        argument,
                                        argument.span,
                                        f"callback argument {index + 1} passed to '{target.name}'",
                                    )
                                    callback_targets, callback_row, _unknown = callable_info(argument)
                                    calls.update(
                                        callback_name
                                        for callback_name in callback_targets
                                        if callback_name in units
                                    )
                                    effects.update(callback_row)
                    indirect = semantic.indirect_call_bindings.get(id(node))
                    if indirect is not None:
                        indirect_targets = set(variable_targets.get(id(indirect), set()))
                        calls.update(name for name in indirect_targets if name in units)
                        stated = set(variable_effects.get(id(indirect), set()))
                        signature = indirect.rifai_type
                        if isinstance(signature, FunctionType) and signature.effects is not None:
                            stated.update(signature.effects)
                        unresolved = any(name not in units for name in indirect_targets)
                        has_explicit_row = (
                            isinstance(signature, FunctionType)
                            and signature.effects is not None
                        )
                        unknown = (
                            not indirect_targets
                            and not has_explicit_row
                            and not stated
                        ) or unresolved
                        indirect_call_targets[id(node)] = (
                            tuple(sorted(indirect_targets)),
                            tuple(sorted(stated)),
                            unknown,
                        )
                        effects.update(stated)
                        if unknown:
                            effects.update(_DYNAMIC_EFFECTS)
                elif isinstance(node, MethodCallExpression):
                    # Trait dispatch can hide the concrete implementation at this
                    # layer; conservatively expose shared-state behavior.
                    effects.add("State")
            return effects, calls

        for name, unit in units.items():
            effects, calls = scan_scope(unit.body, name)
            direct_effects[name].update(effects)
            direct_effects[name].update(actor_effects_by_owner.get(name, set()))
            call_edges[name].update(calls)
            call_edges[name].update(actor_calls_by_owner.get(name, set()))

        main_root = Program(
            declarations=tuple(
                item for item in program.declarations
                if not isinstance(
                    item,
                    (
                        FunctionDeclaration,
                        ImportDeclaration,
                        StructDeclaration,
                        EnumDeclaration,
                        TraitDeclaration,
                        TraitImplementation,
                    ),
                )
            ),
            span=program.span,
        )
        entry_direct, entry_calls = scan_scope(main_root, None)
        entry_direct.update(actor_entry_effects)
        entry_calls.update(actor_entry_calls)

        inferred = {name: set(effects) for name, effects in direct_effects.items()}
        changed = True
        while changed:
            changed = False
            for name in sorted(units):
                combined = set(direct_effects[name])
                for target in sorted(call_edges[name]):
                    combined.update(inferred.get(target, set()))
                if combined != inferred[name]:
                    inferred[name] = combined
                    changed = True

        entry_effects = set(entry_direct)
        for target in entry_calls:
            entry_effects.update(inferred.get(target, set()))

        resolved_indirect_effects: list[tuple[int, tuple[str, ...]]] = []
        for expression_id, (targets, stated, unknown) in indirect_call_targets.items():
            required = set(stated)
            for target in targets:
                if target in inferred:
                    required.update(inferred[target])
                else:
                    required.update(_DYNAMIC_EFFECTS)
            if unknown:
                required.update(_DYNAMIC_EFFECTS)
            resolved_indirect_effects.append(
                (expression_id, tuple(sorted(required)))
            )

        for span, label, expression, allowed in effect_constraints:
            targets, stated, unknown = callable_info(expression)
            required = set(stated)
            unresolved = False
            for target in targets:
                if target in inferred:
                    required.update(inferred[target])
                else:
                    unresolved = True
            if unknown or unresolved:
                required.update(_DYNAMIC_EFFECTS)
            excess = sorted(required - set(allowed))
            if excess:
                add_diagnostic(
                    span,
                    f"Effect constraint violation for {label}: callback may perform "
                    f"{{{', '.join(sorted(required))}}}, but its effect bound is "
                    f"{{{', '.join(allowed)}}}; excess effect(s): {', '.join(excess)}.",
                )

        declared_rows: dict[str, tuple[str, ...] | None] = {}
        for name, unit in units.items():
            declared = _function_effect_annotation(unit)
            declared_rows[name] = declared
            if declared is not None:
                unknown = sorted(set(declared) - CORE_EFFECTS)
                if unknown:
                    add_diagnostic(
                        unit.span,
                        f"Function '{name}' declares unknown effect(s): {', '.join(unknown)}.",
                    )
                excess = sorted(inferred[name] - set(declared))
                if excess:
                    allowed = ", ".join(declared) if declared else "<pure: !{}>"
                    add_diagnostic(
                        unit.span,
                        f"Effect contract violation in '{name}': inferred "
                        f"{{{', '.join(sorted(inferred[name]))}}} exceeds declared "
                        f"{{{allowed}}}; add the missing effect(s) or remove the effectful operation.",
                    )

        ordered_names = tuple(sorted(units))
        return EffectAnalysis(
            function_effects=tuple(
                (name, tuple(sorted(inferred[name]))) for name in ordered_names
            ),
            declared_effects=tuple(
                (name, declared_rows[name]) for name in ordered_names
            ),
            entry_effects=tuple(sorted(entry_effects)),
            diagnostics=tuple(diagnostics),
            indirect_call_effects=tuple(sorted(resolved_indirect_effects)),
            indirect_call_targets=tuple(
                (expression_id, targets, stated, unknown)
                for expression_id, (targets, stated, unknown)
                in sorted(indirect_call_targets.items())
            ),
        )
