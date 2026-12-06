"""Direct AST-to-IR lowering for the Rifa'i compiler.

Unlike BytecodeToIR, this builder consumes the semantically-bound source AST
and creates explicit-value IR directly.  Values are block-local: variables are
represented by typed LOAD/STORE operations, so control-flow edges do not need
to carry expression temporaries or synthesize phi nodes.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from rifai.bytecode.instructions import Opcode, SourceLocation
from rifai.bytecode.module import ActorDefinition, ActorFieldDefinition, ActorMethodDefinition, BytecodeDebugInfo, BytecodeDebugLocal, FORMAT_VERSION, TASKS_FORMAT_VERSION, ACTORS_FORMAT_VERSION
from rifai.frontend.ast_nodes import (
    ASTNode,
    ArrayLiteralExpression,
    AssignmentStatement,
    BinaryExpression,
    BlockStatement,
    TaskScopeStatement,
    CancelStatement,
    SpawnExpression,
    AwaitExpression,
    ActorDeclaration,
    ActorAskExpression,
    ActorSendExpression,
    Expression,
    ExpressionStatement,
    FunctionCallExpression,
    LambdaExpression,
    EnumConstructorExpression,
    MatchExpression,
    FunctionDeclaration,
    GroupingExpression,
    IndexAssignmentStatement,
    IndexExpression,
    MemberAssignmentStatement,
    MemberExpression,
    IfStatement,
    LiteralExpression,
    PrintStatement,
    Program,
    ReturnStatement,
    SourceSpan,
    Statement,
    UnaryExpression,
    TryExpression,
    VariableDeclaration,
    VariableExpression,
    WhileStatement,
    ForStatement,
    BreakStatement,
    ContinueStatement,
)
from rifai.frontend.semantic import SemanticResult
from rifai.frontend.symbol_table import FunctionSymbol, VariableSymbol
from rifai.frontend.tokens import TokenType
from rifai.frontend.types import FunctionType, type_name
from rifai.ir.model import (
    IRBlock,
    IRBranch,
    IRFunction,
    IRHalt,
    IRJump,
    IRLocal,
    IROperation,
    IRModule,
    IRReturn,
    IRValue,
)


_ARRAY_CONSTRUCTORS = {
    "int[]": Opcode.ARRAY_NEW_INT,
    "float[]": Opcode.ARRAY_NEW_FLOAT,
    "bool[]": Opcode.ARRAY_NEW_BOOL,
    "string[]": Opcode.ARRAY_NEW_STRING,
}
_BINARY_OPCODES = {
    TokenType.PLUS: Opcode.ADD,
    TokenType.MINUS: Opcode.SUBTRACT,
    TokenType.STAR: Opcode.MULTIPLY,
    TokenType.SLASH: Opcode.DIVIDE,
    TokenType.MODULO: Opcode.MODULO,
    TokenType.EQUAL_EQUAL: Opcode.EQUAL,
    TokenType.BANG_EQUAL: Opcode.NOT_EQUAL,
    TokenType.LESS: Opcode.LESS,
    TokenType.LESS_EQUAL: Opcode.LESS_EQUAL,
    TokenType.GREATER: Opcode.GREATER,
    TokenType.GREATER_EQUAL: Opcode.GREATER_EQUAL,
    TokenType.AND: Opcode.AND,
    TokenType.OR: Opcode.OR,
}


@dataclass(slots=True)
class _MutableBlock:
    block_id: int
    parameters: list[IRValue] = field(default_factory=list)
    operations: list[IROperation] = field(default_factory=list)
    terminator: IRJump | IRBranch | IRReturn | IRHalt | None = None


def _walk(root: ASTNode):
    """Walk one function body without entering nested lambda bodies."""
    yield root
    if isinstance(root, LambdaExpression):
        return
    if isinstance(root, FunctionDeclaration):
        yield from _walk(root.body)
    elif isinstance(root, BlockStatement):
        for statement in root.statements:
            yield from _walk(statement)
    elif isinstance(root, TaskScopeStatement):
        yield from _walk(root.body)
    elif isinstance(root, CancelStatement):
        yield from _walk(root.task)
    elif isinstance(root, SpawnExpression):
        yield from _walk(root.call)
    elif isinstance(root, (ActorAskExpression, ActorSendExpression)):
        yield from _walk(root.call.receiver)
        for argument in root.call.arguments:
            yield from _walk(argument)
    elif isinstance(root, AwaitExpression):
        yield from _walk(root.task)
    elif isinstance(root, VariableDeclaration):
        yield from _walk(root.initializer)
    elif isinstance(root, AssignmentStatement):
        yield from _walk(root.value)
    elif isinstance(root, IndexAssignmentStatement):
        yield from _walk(root.array)
        yield from _walk(root.index)
        yield from _walk(root.value)
    elif isinstance(root, MemberAssignmentStatement):
        yield from _walk(root.object)
        yield from _walk(root.value)
    elif isinstance(root, MemberExpression):
        yield from _walk(root.object)
    elif isinstance(root, ArrayLiteralExpression):
        for element in root.elements:
            yield from _walk(element)
    elif isinstance(root, IndexExpression):
        yield from _walk(root.array)
        yield from _walk(root.index)
    elif isinstance(root, IfStatement):
        yield from _walk(root.condition)
        yield from _walk(root.then_branch)
        if root.else_branch is not None:
            yield from _walk(root.else_branch)
    elif isinstance(root, WhileStatement):
        yield from _walk(root.condition)
        yield from _walk(root.body)
    elif isinstance(root, ForStatement):
        if root.initializer is not None:
            yield from _walk(root.initializer)
        if root.condition is not None:
            yield from _walk(root.condition)
        if root.increment is not None:
            yield from _walk(root.increment)
        yield from _walk(root.body)
    elif isinstance(root, ReturnStatement) and root.value is not None:
        yield from _walk(root.value)
    elif isinstance(root, PrintStatement):
        yield from _walk(root.expression)
    elif isinstance(root, ExpressionStatement):
        yield from _walk(root.expression)
    elif isinstance(root, UnaryExpression):
        yield from _walk(root.operand)
    elif isinstance(root, TryExpression):
        yield from _walk(root.expression)
    elif isinstance(root, BinaryExpression):
        yield from _walk(root.left)
        yield from _walk(root.right)
    elif isinstance(root, GroupingExpression):
        yield from _walk(root.expression)
    elif isinstance(root, FunctionCallExpression):
        for argument in root.arguments:
            yield from _walk(argument)
    elif isinstance(root, EnumConstructorExpression):
        for argument in root.arguments:
            yield from _walk(argument)
    elif isinstance(root, MatchExpression):
        yield from _walk(root.subject)
        for arm in root.arms:
            if arm.guard is not None:
                yield from _walk(arm.guard)
            yield from _walk(arm.body)


def _walk_all(root: ASTNode):
    """Walk nested lambda bodies as well; used to collect all generated functions."""
    yield root
    if isinstance(root, LambdaExpression):
        yield from _walk_all(root.body)
    elif isinstance(root, Program):
        for item in root.declarations:
            yield from _walk_all(item)
    elif isinstance(root, FunctionDeclaration):
        yield from _walk_all(root.body)
    elif isinstance(root, BlockStatement):
        for item in root.statements:
            yield from _walk_all(item)
    elif isinstance(root, VariableDeclaration):
        yield from _walk_all(root.initializer)
    elif isinstance(root, AssignmentStatement):
        yield from _walk_all(root.value)
    elif isinstance(root, IndexAssignmentStatement):
        yield from _walk_all(root.array)
        yield from _walk_all(root.index)
        yield from _walk_all(root.value)
    elif isinstance(root, MemberAssignmentStatement):
        yield from _walk_all(root.object)
        yield from _walk_all(root.value)
    elif isinstance(root, MemberExpression):
        yield from _walk_all(root.object)
    elif isinstance(root, ArrayLiteralExpression):
        for item in root.elements:
            yield from _walk_all(item)
    elif isinstance(root, IndexExpression):
        yield from _walk_all(root.array)
        yield from _walk_all(root.index)
    elif isinstance(root, IfStatement):
        yield from _walk_all(root.condition)
        yield from _walk_all(root.then_branch)
        if root.else_branch is not None:
            yield from _walk_all(root.else_branch)
    elif isinstance(root, WhileStatement):
        yield from _walk_all(root.condition)
        yield from _walk_all(root.body)
    elif isinstance(root, ForStatement):
        for item in (root.initializer, root.condition, root.increment, root.body):
            if isinstance(item, ASTNode):
                yield from _walk_all(item)
    elif isinstance(root, ReturnStatement) and root.value is not None:
        yield from _walk_all(root.value)
    elif isinstance(root, PrintStatement):
        yield from _walk_all(root.expression)
    elif isinstance(root, ExpressionStatement):
        yield from _walk_all(root.expression)
    elif isinstance(root, UnaryExpression):
        yield from _walk_all(root.operand)
    elif isinstance(root, TryExpression):
        yield from _walk_all(root.expression)
    elif isinstance(root, BinaryExpression):
        yield from _walk_all(root.left)
        yield from _walk_all(root.right)
    elif isinstance(root, GroupingExpression):
        yield from _walk_all(root.expression)
    elif isinstance(root, FunctionCallExpression):
        for item in root.arguments:
            yield from _walk_all(item)
    elif isinstance(root, EnumConstructorExpression):
        for item in root.arguments:
            yield from _walk_all(item)
    elif isinstance(root, MatchExpression):
        yield from _walk_all(root.subject)
        for arm in root.arms:
            if arm.guard is not None:
                yield from _walk_all(arm.guard)
            yield from _walk_all(arm.body)


class ASTToIR:
    """Build verified-ready IR directly from a typed and semantically-bound AST."""

    def __init__(self) -> None:
        self._constants: list[int | float | bool | str] = []
        self._constant_indices: dict[tuple[type, object], int] = {}
        self._semantic: SemanticResult | None = None
        self._effect_analysis = None
        self._slots: dict[int, int] = {}
        self._blocks: dict[int, _MutableBlock] = {}
        self._block_order: list[int] = []
        self._current: int | None = None
        self._next_value = 0
        self._function_name = "<main>"
        self._loop_stack: list[tuple[int, int, int]] = []
        self._task_scope_depth = 0

    def build(
        self,
        program: Program,
        semantic: SemanticResult,
        *,
        source_name: str | None = None,
        source_text: str | None = None,
    ) -> IRModule:
        """Translate a valid Program and its matching SemanticResult into IR."""
        if not isinstance(program, Program):
            raise TypeError("program must be a Program.")
        if not isinstance(semantic, SemanticResult):
            raise TypeError("semantic must be a SemanticResult.")
        if not semantic.is_valid:
            raise ValueError("Cannot lower an AST with semantic errors.")

        self._constants = []
        self._constant_indices = {}
        self._semantic = semantic
        effect_analysis = semantic.effect_analysis
        if effect_analysis is None:
            # ASTToIR is a public entry point as well as a Compiler dependency.
            from rifai.frontend.effect_system import EffectAnalyzer

            effect_analysis = EffectAnalyzer().analyze(program, semantic)
        if effect_analysis.diagnostics:
            messages = "; ".join(item.message for item in effect_analysis.diagnostics[:5])
            raise ValueError("Source effect analysis failed: " + messages)
        self._effect_analysis = effect_analysis

        declarations = tuple(
            item for item in program.declarations
            if isinstance(item, FunctionDeclaration)
        )
        actor_declarations = tuple(item for item in program.declarations if isinstance(item, ActorDeclaration))
        actor_definitions = tuple(
            ActorDefinition(
                actor.name,
                actor.state_type_name or "",
                tuple(ActorFieldDefinition(field.name, field.type_annotation.name, self._actor_default_value(field.initializer)) for field in actor.fields),
                tuple(ActorMethodDefinition(method.name, method.function_name, tuple(item.type_annotation.name for item in method.params), method.return_type.name, self._effect_analysis.effects_for(method.function_name)) for method in actor.methods),
            )
            for actor in actor_declarations
        )
        functions: list[IRFunction] = []
        for declaration in declarations:
            generated = self._build_function(declaration, semantic)
            if generated is not None:
                functions.append(generated)

        lambda_expressions = [
            item for item in _walk_all(program)
            if isinstance(item, LambdaExpression)
        ]
        for expression in lambda_expressions:
            functions.append(self._build_lambda_function(expression, semantic))

        main_statements = tuple(
            item for item in program.declarations
            if not isinstance(item, (FunctionDeclaration, ActorDeclaration))
        )
        main = self._build_main(main_statements, program.span, semantic)

        functions = [
            replace(
                function,
                effects=effect_analysis.effects_for(function.name),
            )
            for function in functions
        ]
        local_symbols = ()
        debug_info = BytecodeDebugInfo(
            source_text=source_text,
            local_symbols=tuple(
                (
                    function.name,
                    tuple(
                        BytecodeDebugLocal(item.slot, item.name, item.type_name)
                        for item in function.local_symbols
                    ),
                )
                for function in (main, *functions)
            ),
        )
        return IRModule(
            constants=tuple(self._constants),
            main=main,
            functions=tuple(functions),
            source_name=source_name,
            format_version=ACTORS_FORMAT_VERSION if actor_definitions else TASKS_FORMAT_VERSION,
            debug_info=debug_info,
            requires_materialized_values=True,
            required_effects=effect_analysis.entry_effects,
            declared_effects=effect_analysis.declared_effects,
            actor_definitions=actor_definitions,
        )

    @staticmethod
    def _actor_default_value(expression: Expression):
        if isinstance(expression, LiteralExpression):
            return expression.value
        if isinstance(expression, ArrayLiteralExpression):
            return tuple(item.value for item in expression.elements if isinstance(item, LiteralExpression))
        raise ValueError("Actor state defaults must be literal values.")

    def _reset_function(self, name: str, roots, parameters, semantic: SemanticResult) -> None:
        self._active_capture_types = ()
        self._active_parameters = tuple(parameters)
        self._function_name = name
        self._blocks = {}
        self._block_order = []
        self._next_value = 0
        self._loop_stack = []
        self._task_scope_depth = 0
        self._slots = self._allocate_slots(roots, parameters, semantic)
        entry = self._new_block()
        if entry != 0:
            raise RuntimeError("IR entry block must have identifier zero.")
        self._current = entry

    @staticmethod
    def _allocate_slots(roots, parameters, semantic: SemanticResult) -> dict[int, int]:
        slots: dict[int, int] = {}

        def add(symbol: VariableSymbol | None) -> None:
            if symbol is None or symbol.is_global:
                return
            key = id(symbol)
            if key not in slots:
                slots[key] = len(slots)

        for parameter in parameters:
            add(parameter)
        for root in roots:
            for node in _walk(root):
                if isinstance(node, (VariableDeclaration, AssignmentStatement, VariableExpression)):
                    add(semantic.variable_bindings.get(id(node)))
                if isinstance(node, FunctionCallExpression):
                    add(semantic.indirect_call_bindings.get(id(node)))
                if isinstance(node, MatchExpression):
                    for arm in node.arms:
                        for symbol in semantic.pattern_bindings.get(id(arm), ()):
                            add(symbol)
        return slots

    def _build_main(
        self,
        statements: tuple[Statement, ...],
        program_span: SourceSpan,
        semantic: SemanticResult,
    ) -> IRFunction:
        self._reset_function("<main>", statements, (), semantic)
        self._compile_statements(statements)
        if self._current is None:
            raise RuntimeError("The main program unexpectedly has no exit block.")
        self._terminate(IRHalt(self._location(program_span)))

        # The backend expects entry-first layout and the main HALT in the final
        # block. Explicit terminators make all intermediate layout choices safe.
        terminal = self._current
        order = [0]
        order.extend(
            item for item in self._block_order
            if item not in (0, terminal)
        )
        if terminal != 0:
            order.append(terminal)
        return self._freeze_function(
            name="<main>",
            order=order,
            parameter_types=(),
            return_type="void",
            arity=0,
        )

    def _build_function(
        self,
        declaration: FunctionDeclaration,
        semantic: SemanticResult,
    ) -> IRFunction | None:
        symbol = semantic.function_for(declaration)
        if symbol is None:
            raise ValueError(
                f"Missing semantic binding for function '{declaration.name}'."
            )
        parameters = tuple(symbol.params)
        self._reset_function(
            declaration.name,
            declaration.body.statements,
            parameters,
            semantic,
        )
        self._compile_statements(declaration.body.statements)

        if self._current is not None:
            if symbol.return_type.value == "void":
                self._terminate(IRReturn(None, self._location(declaration.body.span)))
            else:
                # Semantic definite-return analysis guarantees that a valid
                # non-void function cannot reach this point at runtime.
                raise ValueError(
                    f"Non-void function '{declaration.name}' has a reachable fallthrough."
                )

        self._active_capture_types = ()
        return self._freeze_function(
            name=symbol.name,
            order=list(self._block_order),
            parameter_types=tuple(type_name(item.rifai_type) for item in symbol.params),
            return_type=type_name(symbol.return_type),
            arity=len(symbol.params),
            is_task=declaration.is_task,
        )

    def _build_lambda_function(
        self,
        expression: LambdaExpression,
        semantic: SemanticResult,
    ) -> IRFunction:
        symbol = semantic.lambda_function_bindings.get(id(expression))
        captures = semantic.lambda_captures.get(id(expression), ())
        if symbol is None:
            raise ValueError("Missing semantic function binding for lambda expression.")
        parameters = (*symbol.params, *captures)
        self._reset_function(
            symbol.name,
            expression.body.statements,
            parameters,
            semantic,
        )
        self._compile_statements(expression.body.statements)
        if self._current is not None:
            if type_name(symbol.return_type) == "void":
                self._terminate(IRReturn(None, self._location(expression.body.span)))
            else:
                raise ValueError(
                    f"Non-void lambda '{symbol.name}' has a reachable fallthrough."
                )
        self._active_capture_types = tuple(type_name(item.rifai_type) for item in captures)
        return self._freeze_function(
            name=symbol.name,
            order=list(self._block_order),
            parameter_types=tuple(type_name(item.rifai_type) for item in symbol.params),
            return_type=type_name(symbol.return_type),
            arity=len(parameters),
        )

    def _freeze_function(
        self,
        *,
        name: str,
        order: list[int],
        parameter_types: tuple[str, ...],
        return_type: str,
        arity: int,
        is_task: bool = False,
    ) -> IRFunction:
        block_ids = set(self._blocks)
        reachable: set[int] = set()
        pending = [0]
        while pending:
            block_id = pending.pop()
            if block_id in reachable or block_id not in block_ids:
                continue
            reachable.add(block_id)
            term = self._blocks[block_id].terminator
            if isinstance(term, IRJump):
                pending.append(term.target)
            elif isinstance(term, IRBranch):
                pending.extend((term.false_target, term.true_target))

        symbols_by_id = {
            id(symbol): symbol
            for symbol in self._semantic.variable_bindings.values()
        }
        symbols_by_id.update({
            id(symbol): symbol
            for bindings in self._semantic.pattern_bindings.values()
            for symbol in bindings
        })
        symbols_by_id.update({
            id(symbol): symbol
            for symbol in getattr(self, "_active_parameters", ())
        })
        local_symbols = tuple(
            IRLocal(
                slot=slot,
                name=symbols_by_id[symbol_id].name,
                type_name=symbols_by_id[symbol_id].rifai_type.value,
            )
            for symbol_id, slot in sorted(self._slots.items(), key=lambda item: item[1])
            if symbol_id in symbols_by_id
        )

        blocks: list[IRBlock] = []
        for layout_index, block_id in enumerate(order):
            state = self._blocks.get(block_id)
            if state is None:
                continue
            if state.terminator is None:
                raise RuntimeError(
                    f"IR block {block_id} in '{name}' has no terminator."
                )
            blocks.append(
                IRBlock(
                    block_id=block_id,
                    parameters=tuple(state.parameters),
                    operations=tuple(state.operations),
                    terminator=state.terminator,
                    source_start=layout_index,
                    source_end=layout_index,
                    reachable=block_id in reachable,
                )
            )
        return IRFunction(
            name=name,
            blocks=tuple(blocks),
            local_count=len(self._slots),
            arity=arity,
            parameter_types=parameter_types,
            return_type=return_type,
            local_symbols=local_symbols,
            capture_types=getattr(self, "_active_capture_types", ()),
            is_task=is_task,
        )

    def _new_block(self, parameter_types: tuple[str, ...] = ()) -> int:
        block_id = len(self._block_order)
        parameters = [
            IRValue(self._next_value + index, item_type)
            for index, item_type in enumerate(parameter_types)
        ]
        self._next_value += len(parameters)
        self._blocks[block_id] = _MutableBlock(block_id, parameters=parameters)
        self._block_order.append(block_id)
        return block_id

    def _set_current(self, block_id: int | None) -> None:
        self._current = block_id

    def _terminate(self, terminator: IRJump | IRBranch | IRReturn | IRHalt) -> None:
        if self._current is None:
            raise RuntimeError("Cannot terminate a missing IR insertion block.")
        block = self._blocks[self._current]
        if block.terminator is not None:
            raise RuntimeError(f"IR block {block.block_id} is already terminated.")
        block.terminator = terminator

    def _emit(
        self,
        opcode: Opcode,
        inputs: tuple[int, ...] = (),
        *,
        output_type: str | None = None,
        operand: int | str | None = None,
        span: SourceSpan | None = None,
    ) -> int | None:
        if self._current is None:
            raise RuntimeError("Cannot emit an IR operation without an insertion block.")
        outputs: tuple[IRValue, ...] = ()
        result: int | None = None
        if output_type is not None:
            result = self._next_value
            self._next_value += 1
            outputs = (IRValue(result, output_type),)
        self._blocks[self._current].operations.append(
            IROperation(
                opcode=opcode,
                outputs=outputs,
                inputs=inputs,
                operand=operand,
                location=self._location(span),
            )
        )
        return result

    def _constant_index(self, value: int | float | bool | str) -> int:
        key = (type(value), value)
        existing = self._constant_indices.get(key)
        if existing is not None:
            return existing
        index = len(self._constants)
        self._constants.append(value)
        self._constant_indices[key] = index
        return index

    @staticmethod
    def _location(span: SourceSpan | None) -> SourceLocation | None:
        if span is None:
            return None
        return SourceLocation(
            line=span.line,
            column=span.column,
            start_offset=span.start_offset,
            end_offset=span.end_offset,
        )

    def _function_value_type(self, value_type, function_name: str) -> str:
        """Render a function value with the inferred effects of its concrete target."""
        if not isinstance(value_type, FunctionType):
            raise ValueError("Function reference is missing a function type.")
        if self._effect_analysis is None:
            raise RuntimeError("ASTToIR has no active effect analysis.")
        # The source grammar associates a suffix row with the innermost
        # function-valued result. Preserve historical nested callable syntax;
        # effect rows for nested returned closures are carried by that closure.
        if isinstance(value_type.return_type, FunctionType):
            return value_type.value
        effects = self._effect_analysis.effects_for(function_name)
        if not effects:
            return value_type.value
        return replace(value_type, effects=effects).value

    def _type_of(self, expression: Expression) -> str:
        if self._semantic is None:
            raise RuntimeError("ASTToIR has no active semantic result.")
        result = self._semantic.type_of(expression)
        if result is None:
            raise ValueError(
                f"Missing semantic type for {type(expression).__name__}."
            )
        return type_name(result)

    def _variable_symbol(self, node: ASTNode) -> VariableSymbol:
        if self._semantic is None:
            raise RuntimeError("ASTToIR has no active semantic result.")
        symbol = self._semantic.variable_bindings.get(id(node))
        if symbol is None:
            raise ValueError(
                f"Missing semantic variable binding for {type(node).__name__}."
            )
        return symbol

    def _load(self, symbol: VariableSymbol, span: SourceSpan) -> int:
        if symbol.is_global:
            result = self._emit(
                Opcode.LOAD_GLOBAL,
                output_type=type_name(symbol.rifai_type),
                operand=symbol.name,
                span=span,
            )
        else:
            slot = self._slots.get(id(symbol))
            if slot is None:
                raise ValueError(f"No local slot allocated for '{symbol.name}'.")
            result = self._emit(
                Opcode.LOAD_LOCAL,
                output_type=type_name(symbol.rifai_type),
                operand=slot,
                span=span,
            )
        if result is None:
            raise RuntimeError("Variable load did not produce a value.")
        return result

    def _store(self, symbol: VariableSymbol, value: int, span: SourceSpan) -> None:
        if symbol.is_global:
            self._emit(
                Opcode.STORE_GLOBAL,
                (value,),
                operand=symbol.name,
                span=span,
            )
            return
        slot = self._slots.get(id(symbol))
        if slot is None:
            raise ValueError(f"No local slot allocated for '{symbol.name}'.")
        self._emit(Opcode.STORE_LOCAL, (value,), operand=slot, span=span)

    def _compile_statements(self, statements: tuple[Statement, ...]) -> None:
        for statement in statements:
            if self._current is None:
                break
            self._compile_statement(statement)

    def _compile_statement(self, statement: Statement) -> None:
        if isinstance(statement, VariableDeclaration):
            value = self._compile_value(statement.initializer)
            self._store(self._variable_symbol(statement), value, statement.span)
        elif isinstance(statement, AssignmentStatement):
            value = self._compile_value(statement.value)
            self._store(self._variable_symbol(statement), value, statement.span)
        elif isinstance(statement, IndexAssignmentStatement):
            array = self._compile_value(statement.array)
            index = self._compile_value(statement.index)
            value = self._compile_value(statement.value)
            self._emit(
                Opcode.ARRAY_SET,
                (array, index, value),
                span=statement.span,
            )
        elif isinstance(statement, MemberAssignmentStatement):
            object_value = self._compile_value(statement.object)
            value = self._compile_value(statement.value)
            self._emit(
                Opcode.FIELD_SET,
                (object_value, value),
                operand=statement.name,
                span=statement.span,
            )
        elif isinstance(statement, BlockStatement):
            self._compile_statements(statement.statements)
        elif isinstance(statement, TaskScopeStatement):
            self._emit(Opcode.TASK_SCOPE_ENTER, span=statement.span)
            self._task_scope_depth += 1
            try:
                self._compile_statements(statement.body.statements)
                if self._current is not None:
                    self._emit(Opcode.TASK_SCOPE_EXIT, span=statement.span)
            finally:
                self._task_scope_depth -= 1
        elif isinstance(statement, CancelStatement):
            handle = self._compile_value(statement.task)
            self._emit(Opcode.TASK_CANCEL, (handle,), span=statement.span)
        elif isinstance(statement, IfStatement):
            self._compile_if(statement)
        elif isinstance(statement, WhileStatement):
            self._compile_while(statement)
        elif isinstance(statement, ForStatement):
            self._compile_for(statement)
        elif isinstance(statement, BreakStatement):
            if not self._loop_stack:
                raise ValueError("'break' reached IR lowering outside a loop.")
            target_scope_depth = self._loop_stack[-1][2]
            for _ in range(self._task_scope_depth - target_scope_depth):
                self._emit(Opcode.TASK_SCOPE_EXIT, span=statement.span)
            self._terminate(IRJump(self._loop_stack[-1][0], (), False, self._location(statement.span)))
            self._set_current(None)
        elif isinstance(statement, ContinueStatement):
            if not self._loop_stack:
                raise ValueError("'continue' reached IR lowering outside a loop.")
            target_scope_depth = self._loop_stack[-1][2]
            for _ in range(self._task_scope_depth - target_scope_depth):
                self._emit(Opcode.TASK_SCOPE_EXIT, span=statement.span)
            self._terminate(IRJump(self._loop_stack[-1][1], (), False, self._location(statement.span)))
            self._set_current(None)
        elif isinstance(statement, ReturnStatement):
            value = (
                self._compile_value(statement.value)
                if statement.value is not None
                else None
            )
            self._terminate(IRReturn(value, self._location(statement.span)))
            self._set_current(None)
        elif isinstance(statement, PrintStatement):
            value = self._compile_value(statement.expression)
            self._emit(Opcode.PRINT, (value,), span=statement.span)
        elif isinstance(statement, ExpressionStatement):
            value = self._compile_expression(statement.expression)
            if self._type_of(statement.expression) != "void":
                if value is None:
                    raise ValueError("A value-producing expression did not produce a value.")
                self._emit(Opcode.POP, (value,), span=statement.span)
        elif isinstance(statement, FunctionDeclaration):
            raise ValueError("Nested function declarations are not supported.")

    def _compile_if(self, statement: IfStatement) -> None:
        condition = self._compile_value(statement.condition)
        then_id = self._new_block()
        else_id = (
            self._new_block()
            if statement.else_branch is not None
            else None
        )
        join_id = self._new_block()
        false_target = else_id if else_id is not None else join_id
        self._terminate(
            IRBranch(
                condition=condition,
                false_target=false_target,
                true_target=then_id,
                false_arguments=(),
                true_arguments=(),
                location=self._location(statement.condition.span),
            )
        )

        self._set_current(then_id)
        self._compile_statements(statement.then_branch.statements)
        then_falls_through = self._current is not None
        if then_falls_through:
            self._terminate(
                IRJump(join_id, (), False, self._location(statement.then_branch.span))
            )
            self._set_current(None)

        else_falls_through = False
        if else_id is not None:
            self._set_current(else_id)
            if isinstance(statement.else_branch, BlockStatement):
                self._compile_statements(statement.else_branch.statements)
            elif isinstance(statement.else_branch, IfStatement):
                self._compile_if(statement.else_branch)
            else:
                raise RuntimeError("Unexpected else-branch AST node.")
            else_falls_through = self._current is not None
            if else_falls_through:
                span = statement.else_branch.span
                self._terminate(IRJump(join_id, (), False, self._location(span)))
                self._set_current(None)

        join_is_reachable = (
            then_falls_through
            or (else_falls_through if else_id is not None else True)
        )
        if join_is_reachable:
            self._set_current(join_id)
        else:
            # Both arms terminate. Keep no dead merge block in the IR.
            self._blocks.pop(join_id, None)
            self._block_order.remove(join_id)
            self._set_current(None)

    def _compile_while(self, statement: WhileStatement) -> None:
        condition_id = self._new_block()
        body_id = self._new_block()
        exit_id = self._new_block()
        self._terminate(
            IRJump(condition_id, (), False, self._location(statement.span))
        )

        self._set_current(condition_id)
        condition = self._compile_value(statement.condition)
        self._terminate(
            IRBranch(
                condition=condition,
                false_target=exit_id,
                true_target=body_id,
                false_arguments=(),
                true_arguments=(),
                location=self._location(statement.condition.span),
            )
        )

        self._set_current(body_id)
        self._loop_stack.append((exit_id, condition_id, self._task_scope_depth))
        try:
            self._compile_statements(statement.body.statements)
        finally:
            self._loop_stack.pop()
        if self._current is not None:
            self._terminate(
                IRJump(condition_id, (), False, self._location(statement.body.span))
            )
        self._set_current(exit_id)

    def _compile_for(self, statement: ForStatement) -> None:
        if statement.initializer is not None:
            self._compile_statement(statement.initializer)
        if self._current is None:
            return

        condition_id = self._new_block()
        body_id = self._new_block()
        increment_id = self._new_block()
        exit_id = self._new_block()
        self._terminate(IRJump(condition_id, (), False, self._location(statement.span)))

        self._set_current(condition_id)
        if statement.condition is None:
            self._terminate(IRJump(body_id, (), False, self._location(statement.span)))
        else:
            condition = self._compile_value(statement.condition)
            self._terminate(IRBranch(
                condition=condition,
                false_target=exit_id,
                true_target=body_id,
                false_arguments=(),
                true_arguments=(),
                location=self._location(statement.condition.span),
            ))

        self._set_current(body_id)
        self._loop_stack.append((exit_id, increment_id, self._task_scope_depth))
        try:
            self._compile_statements(statement.body.statements)
        finally:
            self._loop_stack.pop()
        if self._current is not None:
            self._terminate(IRJump(increment_id, (), False, self._location(statement.body.span)))

        self._set_current(increment_id)
        if statement.increment is not None:
            self._compile_statement(statement.increment)
        if self._current is not None:
            self._terminate(IRJump(condition_id, (), False, self._location(statement.span)))
        self._set_current(exit_id)

    def _compile_value(self, expression: Expression) -> int:
        value = self._compile_expression(expression)
        if value is None:
            raise ValueError(f"Expression '{type(expression).__name__}' has no value.")
        return value

    def _compile_short_circuit(self, expression: BinaryExpression) -> int:
        """Lower and/or to conditional CFG edges and a typed join value."""
        left = self._compile_value(expression.left)
        is_and = expression.operator.token_type is TokenType.AND
        right_id = self._new_block()
        short_id = self._new_block()
        join_id = self._new_block(("bool",))
        join_value = self._blocks[join_id].parameters[0].value_id

        self._terminate(IRBranch(
            condition=left,
            false_target=short_id if is_and else right_id,
            true_target=right_id if is_and else short_id,
            false_arguments=(),
            true_arguments=(),
            location=self._location(expression.span),
        ))

        self._set_current(short_id)
        short_value = self._emit(
            Opcode.CONSTANT,
            output_type="bool",
            operand=self._constant_index(False if is_and else True),
            span=expression.span,
        )
        if short_value is None:
            raise RuntimeError("Short-circuit constant did not produce a value.")
        self._terminate(IRJump(join_id, (short_value,), False, self._location(expression.span)))

        self._set_current(right_id)
        right_value = self._compile_value(expression.right)
        if self._current is not None:
            self._terminate(IRJump(join_id, (right_value,), False, self._location(expression.right.span)))

        self._set_current(join_id)
        return join_value

    def _compile_try_expression(self, expression: TryExpression) -> int:
        """Lower Result<T, E>? into a success edge and an early Err return."""
        if (
            expression.result_type_name is None
            or expression.output_result_type_name is None
            or expression.success_type_name is None
            or expression.error_type_name is None
        ):
            raise ValueError("Try expression is missing specialized Result metadata.")

        result = self._compile_value(expression.expression)
        is_ok = self._emit(
            Opcode.ENUM_IS,
            (result,),
            output_type="bool",
            operand=f"{expression.result_type_name}|Ok",
            span=expression.span,
        )
        if is_ok is None:
            raise RuntimeError("Result propagation tag check did not produce a boolean.")

        success_block = self._new_block()
        error_block = self._new_block()
        join_block = self._new_block((expression.success_type_name,))
        join_value = self._blocks[join_block].parameters[0].value_id
        self._terminate(IRBranch(
            condition=is_ok,
            false_target=error_block,
            true_target=success_block,
            false_arguments=(),
            true_arguments=(),
            location=self._location(expression.span),
        ))

        self._set_current(error_block)
        error_value = self._emit(
            Opcode.ENUM_GET,
            (result,),
            output_type=expression.error_type_name,
            operand=f"{expression.result_type_name}|Err|0|{expression.error_type_name}",
            span=expression.span,
        )
        if error_value is None:
            raise RuntimeError("Result propagation could not extract the Err payload.")
        propagated = self._emit(
            Opcode.ENUM_NEW_PAYLOAD,
            (error_value,),
            output_type=expression.output_result_type_name,
            operand=f"{expression.output_result_type_name}|Err|{expression.error_type_name}",
            span=expression.span,
        )
        if propagated is None:
            raise RuntimeError("Result propagation could not construct the enclosing Err value.")
        self._terminate(IRReturn(propagated, self._location(expression.span)))
        self._set_current(None)

        self._set_current(success_block)
        success_value = self._emit(
            Opcode.ENUM_GET,
            (result,),
            output_type=expression.success_type_name,
            operand=f"{expression.result_type_name}|Ok|0|{expression.success_type_name}",
            span=expression.span,
        )
        if success_value is None:
            raise RuntimeError("Result propagation could not extract the Ok payload.")
        self._terminate(IRJump(
            join_block,
            (success_value,),
            False,
            self._location(expression.span),
        ))
        self._set_current(join_block)
        return join_value

    def _compile_match_expression(self, expression: MatchExpression) -> int:
        if self._semantic is None:
            raise RuntimeError("ASTToIR has no active semantic result.")
        subject_type = self._type_of(expression.subject)
        subject = self._compile_value(expression.subject)
        join_id = self._new_block((self._type_of(expression),))
        join_value = self._blocks[join_id].parameters[0].value_id
        if self._current is None:
            raise RuntimeError("Match subject did not leave an active block.")

        for index, arm in enumerate(expression.arms):
            is_last = index == len(expression.arms) - 1
            # A failed pattern or guard proceeds to the next arm. Semantic
            # exhaustiveness guarantees that a valid source has a final
            # unguarded fallback for every still-possible enum value.
            needs_fallback = arm.guard is not None or (
                not arm.wildcard and not is_last
            )
            next_test = self._new_block() if needs_fallback else None
            body_id = self._new_block()

            if arm.wildcard or (is_last and arm.guard is None):
                self._terminate(
                    IRJump(body_id, (), False, self._location(arm.span))
                )
                self._set_current(body_id)
            else:
                variant = self._semantic.match_variant_bindings.get(id(arm))
                if variant is None:
                    raise ValueError("Missing semantic enum-variant match binding.")
                if next_test is None:
                    raise RuntimeError("A non-final enum pattern needs a fallback block.")
                test = self._emit(
                    Opcode.ENUM_IS,
                    (subject,),
                    output_type="bool",
                    operand=f"{subject_type}|{variant.name}",
                    span=arm.span,
                )
                if test is None:
                    raise RuntimeError("ENUM_IS did not produce a boolean value.")
                self._terminate(IRBranch(
                    condition=test,
                    false_target=next_test,
                    true_target=body_id,
                    false_arguments=(),
                    true_arguments=(),
                    location=self._location(arm.span),
                ))
                self._set_current(body_id)

            variant = self._semantic.match_variant_bindings.get(id(arm))
            if variant is not None:
                symbols = self._semantic.pattern_bindings.get(id(arm), ())
                enum_name = subject_type
                for payload_index, (token, symbol) in enumerate(zip(arm.bindings, symbols)):
                    payload_type = variant.payload_types[payload_index].name
                    payload_value = self._emit(
                        Opcode.ENUM_GET,
                        (subject,),
                        output_type=payload_type,
                        operand=f"{enum_name}|{variant.name}|{payload_index}|{payload_type}",
                        span=SourceSpan.from_token(token),
                    )
                    if payload_value is None:
                        raise RuntimeError("ENUM_GET did not produce a payload value.")
                    self._store(symbol, payload_value, SourceSpan.from_token(token))

            if arm.guard is not None:
                if next_test is None:
                    raise RuntimeError("A guarded pattern requires a fallback block.")
                guard_value = self._compile_value(arm.guard)
                guarded_body = self._new_block()
                self._terminate(IRBranch(
                    condition=guard_value,
                    false_target=next_test,
                    true_target=guarded_body,
                    false_arguments=(),
                    true_arguments=(),
                    location=self._location(arm.guard.span),
                ))
                self._set_current(guarded_body)

            arm_value = self._compile_value(arm.body)
            if self._current is not None:
                self._terminate(
                    IRJump(join_id, (arm_value,), False, self._location(arm.body.span))
                )
                self._set_current(None)

            if next_test is not None:
                self._set_current(next_test)

        self._set_current(join_id)
        return join_value

    def _compile_expression(self, expression: Expression) -> int | None:
        result_type = self._type_of(expression)

        if isinstance(expression, LiteralExpression):
            result = self._emit(
                Opcode.CONSTANT,
                output_type=result_type,
                operand=self._constant_index(expression.value),
                span=expression.span,
            )
        elif isinstance(expression, VariableExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            referenced_function = self._semantic.function_reference_bindings.get(id(expression))
            if referenced_function is not None:
                result_type = self._function_value_type(
                    self._semantic.type_of(expression),
                    referenced_function.name,
                )
                result = self._emit(
                    Opcode.MAKE_CLOSURE,
                    output_type=result_type,
                    operand=referenced_function.name,
                    span=expression.span,
                )
            else:
                result = self._load(self._variable_symbol(expression), expression.span)
        elif isinstance(expression, LambdaExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            function = self._semantic.lambda_function_bindings.get(id(expression))
            sources = self._semantic.lambda_capture_sources.get(id(expression), ())
            if function is None:
                raise ValueError("Missing lambda function metadata.")
            result_type = self._function_value_type(
                self._semantic.type_of(expression),
                function.name,
            )
            captures = tuple(self._load(item, expression.span) for item in sources)
            result = self._emit(
                Opcode.MAKE_CLOSURE,
                captures,
                output_type=result_type,
                operand=function.name,
                span=expression.span,
            )
        elif isinstance(expression, GroupingExpression):
            return self._compile_expression(expression.expression)
        elif isinstance(expression, ArrayLiteralExpression):
            values = tuple(
                self._compile_value(item)
                for item in expression.elements
            )
            opcode = _ARRAY_CONSTRUCTORS.get(result_type, Opcode.ARRAY_NEW_TYPED)
            operand = (
                len(values)
                if opcode is not Opcode.ARRAY_NEW_TYPED
                else result_type[:-2] + "|" + str(len(values))
            )
            result = self._emit(
                opcode,
                values,
                output_type=result_type,
                operand=operand,
                span=expression.span,
            )
        elif isinstance(expression, IndexExpression):
            array = self._compile_value(expression.array)
            index = self._compile_value(expression.index)
            result = self._emit(
                Opcode.ARRAY_GET,
                (array, index),
                output_type=result_type,
                span=expression.span,
            )
        elif isinstance(expression, MemberExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            enum_variant = self._semantic.enum_variant_bindings.get(id(expression))
            if enum_variant is not None:
                result = self._emit(
                    Opcode.ENUM_NEW,
                    output_type=result_type,
                    operand=(enum_variant[0] + "|" + ",".join(item.name for item in self._semantic.enum_declarations[enum_variant[0]].variants) + "|" + enum_variant[1]),
                    span=expression.span,
                )
            else:
                object_value = self._compile_value(expression.object)
                result = self._emit(
                    Opcode.FIELD_GET,
                    (object_value,),
                    output_type=result_type,
                    operand=expression.name,
                    span=expression.span,
                )
        elif isinstance(expression, UnaryExpression):
            operand = self._compile_value(expression.operand)
            opcode = (
                Opcode.NEGATE
                if expression.operator.token_type is TokenType.MINUS
                else Opcode.NOT
            )
            result = self._emit(
                opcode,
                (operand,),
                output_type=result_type,
                span=expression.span,
            )
        elif isinstance(expression, BinaryExpression):
            if expression.operator.token_type in (TokenType.AND, TokenType.OR):
                result = self._compile_short_circuit(expression)
            else:
                left = self._compile_value(expression.left)
                right = self._compile_value(expression.right)
                opcode = _BINARY_OPCODES.get(expression.operator.token_type)
                if opcode is None:
                    raise ValueError(
                        f"Unsupported binary operator '{expression.operator.lexeme}'."
                    )
                result = self._emit(
                    opcode,
                    (left, right),
                    output_type=result_type,
                    span=expression.span,
                )
        elif isinstance(expression, EnumConstructorExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            binding = self._semantic.enum_constructor_bindings.get(id(expression))
            if binding is None:
                raise ValueError("Missing semantic binding for enum constructor.")
            declaration, variant = binding
            payload_types = ",".join(item.name for item in variant.payload_types)
            inputs = tuple(self._compile_value(item) for item in expression.arguments)
            result = self._emit(
                Opcode.ENUM_NEW_PAYLOAD,
                inputs,
                output_type=result_type,
                operand=f"{declaration.name}|{variant.name}|{payload_types}",
                span=expression.span,
            )
        elif isinstance(expression, MatchExpression):
            result = self._compile_match_expression(expression)
        elif isinstance(expression, TryExpression):
            result = self._compile_try_expression(expression)
        elif isinstance(expression, SpawnExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            actor = self._semantic.actor_spawn_bindings.get(id(expression.call))
            if actor is not None:
                result = self._emit(Opcode.ACTOR_NEW, output_type=result_type, operand=actor.name, span=expression.span)
            else:
                symbol = self._semantic.function_bindings.get(id(expression.call))
                if symbol is None or not symbol.is_task:
                    raise ValueError("spawn target is neither a task function nor an actor.")
                arguments = tuple(self._compile_value(item) for item in expression.call.arguments)
                result = self._emit(Opcode.TASK_SPAWN, arguments, output_type=result_type, operand=symbol.name, span=expression.span)
        elif isinstance(expression, (ActorAskExpression, ActorSendExpression)):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            method = self._semantic.actor_method_bindings.get(id(expression.call))
            if method is None:
                raise ValueError("Actor message call has no semantic binding.")
            receiver = self._compile_value(expression.call.receiver)
            arguments = tuple(self._compile_value(item) for item in expression.call.arguments)
            operand = method.actor_name + "|" + method.name + "|" + str(len(arguments))
            result = self._emit(Opcode.ACTOR_ASK if isinstance(expression, ActorAskExpression) else Opcode.ACTOR_SEND, (receiver, *arguments), output_type=result_type if isinstance(expression, ActorAskExpression) else None, operand=operand, span=expression.span)
        elif isinstance(expression, AwaitExpression):
            handle = self._compile_value(expression.task)
            result = self._emit(
                Opcode.TASK_AWAIT,
                (handle,),
                output_type=None if result_type == "void" else result_type,
                operand=result_type,
                span=expression.span,
            )
        elif isinstance(expression, FunctionCallExpression):
            if self._semantic is None:
                raise RuntimeError("ASTToIR has no active semantic result.")
            struct_declaration = self._semantic.constructor_bindings.get(id(expression))
            if struct_declaration is not None:
                result = self._emit(
                    Opcode.STRUCT_NEW,
                    output_type=result_type,
                    operand=(
                        struct_declaration.name
                        + "|"
                        + ",".join(
                            field.name + ":" + field.type_annotation.name
                            for field in struct_declaration.fields
                        )
                    ),
                    span=expression.span,
                )
                if result is None:
                    raise ValueError("Struct construction did not produce a value.")
                for field, argument in zip(struct_declaration.fields, expression.arguments):
                    duplicate = self._emit(
                        Opcode.DUP,
                        (result,),
                        output_type=result_type,
                        span=expression.span,
                    )
                    value = self._compile_value(argument)
                    self._emit(
                        Opcode.FIELD_SET,
                        (duplicate, value),
                        operand=field.name,
                        span=argument.span,
                    )
            else:
                indirect_symbol = self._semantic.indirect_call_bindings.get(id(expression))
                if indirect_symbol is not None:
                    closure = self._load(indirect_symbol, SourceSpan.from_token(expression.callee_token))
                    arguments = tuple(self._compile_value(item) for item in expression.arguments)
                    callable_type = indirect_symbol.rifai_type
                    if isinstance(callable_type, FunctionType):
                        indirect_effects = self._effect_analysis.effects_for_indirect_call(
                            expression
                        )
                        callable_signature = replace(
                            callable_type,
                            effects=indirect_effects,
                        ).value
                    else:
                        callable_signature = type_name(callable_type)
                    result = self._emit(
                        Opcode.CALL_INDIRECT,
                        (closure, *arguments),
                        output_type=None if result_type == "void" else result_type,
                        operand=callable_signature,
                        span=expression.span,
                    )
                    if result is None and result_type != "void":
                        raise ValueError("Indirect call failed to produce its declared result.")
                    return result
                arguments = tuple(
                    self._compile_value(item)
                    for item in expression.arguments
                )
                if expression.callee == "len":
                    result = self._emit(
                        Opcode.LENGTH,
                        arguments,
                        output_type=result_type,
                        span=expression.span,
                    )
                elif expression.callee == "push":
                    result = self._emit(
                        Opcode.ARRAY_PUSH,
                        arguments,
                        span=expression.span,
                    )
                elif expression.callee == "pop":
                    result = self._emit(
                        Opcode.ARRAY_POP,
                        arguments,
                        output_type=result_type,
                        span=expression.span,
                    )
                else:
                    symbol: FunctionSymbol | None = self._semantic.function_for(expression)
                    result = self._emit(
                        Opcode.CALL,
                        arguments,
                        output_type=None if result_type == "void" else result_type,
                        operand=symbol.name if symbol is not None else expression.callee,
                        span=expression.span,
                    )
        else:
            raise ValueError(
                f"Unsupported expression node '{type(expression).__name__}'."
            )

        if result is None and result_type != "void":
            raise ValueError(
                f"Expression '{type(expression).__name__}' did not produce a value."
            )
        return result
