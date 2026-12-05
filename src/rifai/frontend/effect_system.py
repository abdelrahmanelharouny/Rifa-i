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
    IndexAssignmentStatement,
    LambdaExpression,
    MemberAssignmentStatement,
    MethodCallExpression,
    PrintStatement,
    Program,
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

        def record_callable(symbol: VariableSymbol | None, expression: ASTNode | None) -> None:
            if symbol is None or expression is None:
                return
            target_names: set[str] = set()
            row: set[str] = set()
            if isinstance(expression, VariableExpression):
                referenced = semantic.function_reference_bindings.get(id(expression))
                if referenced is not None:
                    target_names.add(referenced.name)
                source_symbol = semantic.variable_bindings.get(id(expression))
                if source_symbol is not None:
                    target_names.update(variable_targets.get(id(source_symbol), set()))
                    row.update(variable_effects.get(id(source_symbol), set()))
            elif isinstance(expression, LambdaExpression):
                target = semantic.lambda_function_bindings.get(id(expression))
                if target is not None:
                    target_names.add(target.name)
            expression_type = semantic.expression_types.get(id(expression))
            if isinstance(expression_type, FunctionType) and expression_type.effects is not None:
                row.update(expression_type.effects)
            if target_names:
                variable_targets.setdefault(id(symbol), set()).update(target_names)
            if row:
                variable_effects.setdefault(id(symbol), set()).update(row)

        for node in _walk_nodes(program):
            if isinstance(node, VariableDeclaration):
                record_callable(
                    semantic.variable_bindings.get(id(node)),
                    node.initializer,
                )
            elif isinstance(node, AssignmentStatement):
                record_callable(
                    semantic.variable_bindings.get(id(node)),
                    node.value,
                )

        direct_effects: dict[str, set[str]] = {name: set() for name in units}
        call_edges: dict[str, set[str]] = {name: set() for name in units}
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
                    target = semantic.function_bindings.get(id(node))
                    if target is not None and target.name in units:
                        calls.add(target.name)
                    indirect = semantic.indirect_call_bindings.get(id(node))
                    if indirect is not None:
                        indirect_targets = variable_targets.get(id(indirect), set())
                        calls.update(name for name in indirect_targets if name in units)
                        effects.update(variable_effects.get(id(indirect), set()))
                        signature = indirect.rifai_type
                        if isinstance(signature, FunctionType):
                            if signature.effects is not None:
                                effects.update(signature.effects)
                            elif not indirect_targets:
                                effects.update(_DYNAMIC_EFFECTS)
                elif isinstance(node, MethodCallExpression):
                    # Trait dispatch can hide the concrete implementation at this
                    # layer; conservatively expose shared-state behavior.
                    effects.add("State")
            return effects, calls

        for name, unit in units.items():
            effects, calls = scan_scope(unit.body, name)
            direct_effects[name].update(effects)
            call_edges[name].update(calls)

        main_root = Program(
            declarations=tuple(
                item for item in program.declarations
                if not isinstance(item, FunctionDeclaration)
            ),
            span=program.span,
        )
        entry_direct, entry_calls = scan_scope(main_root, None)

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
        )
