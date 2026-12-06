"""Semantic analyzer and static type checker for the Rifa'i language."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.stdlib import BUILTIN_FUNCTIONS
from rifai.frontend.ast_nodes import (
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
    MethodCallExpression,
    ActorMethodDeclaration,
    Expression,
    ExpressionStatement,
    FunctionCallExpression,
    FunctionDeclaration,
    LambdaExpression,
    GroupingExpression,
    IndexAssignmentStatement,
    IndexExpression,
    MemberAssignmentStatement,
    MemberExpression,
    ImportDeclaration,
    StructDeclaration,
    StructField,
    EnumDeclaration,
    EnumVariant,
    EnumConstructorExpression,
    MatchArm,
    MatchExpression,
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
from rifai.frontend.symbol_table import FunctionSymbol, SymbolTable, VariableSymbol
from rifai.frontend.tokens import TokenType
from rifai.frontend.types import (
    ArrayType,
    FunctionType,
    TaskType,
    ActorType,
    RifaiType,
    StaticType,
    UserDefinedType,
    array_element_type,
    array_type_for,
    is_array_type,
    is_error_type,
    is_numeric,
    is_value_type,
    type_from_name,
)

_RELATIONAL_OPS: Final[frozenset[TokenType]] = frozenset(
    {
        TokenType.LESS,
        TokenType.LESS_EQUAL,
        TokenType.GREATER,
        TokenType.GREATER_EQUAL,
    }
)

_BUILTIN_FUNCTIONS: Final[frozenset[str]] = frozenset(BUILTIN_FUNCTIONS)

_EQUALITY_OPS: Final[frozenset[TokenType]] = frozenset(
    {
        TokenType.EQUAL_EQUAL,
        TokenType.BANG_EQUAL,
    }
)


@dataclass(frozen=True, slots=True)
class SemanticResult:
    """Validated semantic model produced by the Rifa'i SemanticAnalyzer."""

    diagnostics: tuple[Diagnostic, ...]
    expression_types: dict[int, StaticType]
    variable_bindings: dict[int, VariableSymbol]
    function_bindings: dict[int, FunctionSymbol]
    global_symbols: dict[str, VariableSymbol | FunctionSymbol]
    struct_declarations: dict[str, StructDeclaration]
    enum_declarations: dict[str, EnumDeclaration]
    constructor_bindings: dict[int, StructDeclaration]
    member_bindings: dict[int, StructField]
    enum_variant_bindings: dict[int, tuple[str, str]]
    enum_constructor_bindings: dict[int, tuple[EnumDeclaration, EnumVariant]]
    match_variant_bindings: dict[int, EnumVariant]
    pattern_bindings: dict[int, tuple[VariableSymbol, ...]]
    function_reference_bindings: dict[int, FunctionSymbol]
    indirect_call_bindings: dict[int, VariableSymbol]
    lambda_function_bindings: dict[int, FunctionSymbol]
    lambda_captures: dict[int, tuple[VariableSymbol, ...]]
    lambda_capture_sources: dict[int, tuple[VariableSymbol, ...]]
    actor_spawn_bindings: dict[int, ActorDeclaration]
    actor_method_bindings: dict[int, ActorMethodDeclaration]
    actor_message_call_owners: dict[int, str | None]
    actor_declarations: dict[str, ActorDeclaration]
    effect_analysis: object | None = None

    @property
    def is_valid(self) -> bool:
        """Return True when semantic analysis completed with zero diagnostics."""
        return len(self.diagnostics) == 0

    def type_of(self, expression: Expression) -> StaticType | None:
        """Return the inferred RifaiType for an AST expression node."""
        return self.expression_types.get(id(expression))

    def variable_for(
        self,
        node: VariableDeclaration | AssignmentStatement | VariableExpression,
    ) -> VariableSymbol | None:
        """Return the resolved VariableSymbol for a declaration, assignment, or reference."""
        return self.variable_bindings.get(id(node))

    def function_for(
        self, node: FunctionDeclaration | FunctionCallExpression
    ) -> FunctionSymbol | None:
        """Return the resolved FunctionSymbol for a declaration or call."""
        return self.function_bindings.get(id(node))


@dataclass(slots=True)
class _LambdaContext:
    """Lexical capture state for one lambda currently being analyzed."""

    scope: object
    captures: list[VariableSymbol]
    sources: list[VariableSymbol]
    aliases: dict[int, VariableSymbol]


class SemanticAnalyzer:
    """Performs scope resolution, static type checking, and return-path validation."""

    def __init__(self) -> None:
        self._symbol_table = SymbolTable()
        self._diagnostics: list[Diagnostic] = []
        self._expression_types: dict[int, StaticType] = {}
        self._variable_bindings: dict[int, VariableSymbol] = {}
        self._function_bindings: dict[int, FunctionSymbol] = {}
        self._current_function: FunctionSymbol | None = None
        self._struct_declarations: dict[str, StructDeclaration] = {}
        self._enum_declarations: dict[str, EnumDeclaration] = {}
        self._actor_declarations: dict[str, ActorDeclaration] = {}
        self._actor_spawn_bindings: dict[int, ActorDeclaration] = {}
        self._actor_method_bindings: dict[int, ActorMethodDeclaration] = {}
        self._actor_message_call_owners: dict[int, str | None] = {}
        self._nominal_types: dict[str, UserDefinedType] = {}
        self._constructor_bindings: dict[int, StructDeclaration] = {}
        self._member_bindings: dict[int, StructField] = {}
        self._enum_variant_bindings: dict[int, tuple[str, str]] = {}
        self._enum_constructor_bindings: dict[int, tuple[EnumDeclaration, EnumVariant]] = {}
        self._match_variant_bindings: dict[int, EnumVariant] = {}
        self._pattern_bindings: dict[int, tuple[VariableSymbol, ...]] = {}
        self._function_reference_bindings: dict[int, FunctionSymbol] = {}
        self._indirect_call_bindings: dict[int, VariableSymbol] = {}
        self._lambda_function_bindings: dict[int, FunctionSymbol] = {}
        self._lambda_captures: dict[int, tuple[VariableSymbol, ...]] = {}
        self._lambda_capture_sources: dict[int, tuple[VariableSymbol, ...]] = {}
        self._lambda_contexts: list[_LambdaContext] = []
        self._captured_symbol_ids: set[int] = set()
        self._lambda_serial = 0
        self._lambda_generated_names: set[str] = set()
        self._loop_depth = 0
        self._task_scope_depth = 0
        self._allow_task_call = False

    def analyze(self, program: Program) -> SemanticResult:
        """Analyze a parsed Rifa'i Program AST and return a SemanticResult."""
        self._symbol_table = SymbolTable()
        self._diagnostics = []
        self._expression_types = {}
        self._variable_bindings = {}
        self._function_bindings = {}
        self._current_function = None
        self._struct_declarations = {}
        self._enum_declarations = {}
        self._actor_declarations = {}
        self._actor_spawn_bindings = {}
        self._actor_method_bindings = {}
        self._actor_message_call_owners = {}
        self._nominal_types = {}
        self._constructor_bindings = {}
        self._member_bindings = {}
        self._enum_variant_bindings = {}
        self._enum_constructor_bindings = {}
        self._match_variant_bindings = {}
        self._pattern_bindings = {}
        self._function_reference_bindings = {}
        self._indirect_call_bindings = {}
        self._lambda_function_bindings = {}
        self._lambda_captures = {}
        self._lambda_capture_sources = {}
        self._lambda_contexts = []
        self._captured_symbol_ids = set()
        self._lambda_serial = 0
        self._lambda_generated_names = set()
        self._loop_depth = 0
        self._task_scope_depth = 0
        self._allow_task_call = False

        self._collect_type_declarations(program)
        for struct in self._struct_declarations.values():
            for field in struct.fields:
                field_type = self._resolve_type(field.type_annotation.name)
                if field_type is None or field_type is RifaiType.VOID or self._contains_task_type(field_type):
                    self._error(field.type_annotation.span,
                                f"Unknown or invalid field type '{field.type_annotation.name}'.")
        for enum in self._enum_declarations.values():
            for variant in enum.variants:
                for payload_type in variant.payload_types:
                    resolved = self._resolve_type(payload_type.name)
                    if resolved is None or resolved is RifaiType.VOID or self._contains_task_type(resolved):
                        self._error(payload_type.span,
                                    f"Unknown or invalid payload type '{payload_type.name}'.")
        self._collect_function_signatures(program)

        for decl in program.declarations:
            if isinstance(decl, FunctionDeclaration):
                self._analyze_function_declaration(decl)
            elif isinstance(decl, (StructDeclaration, EnumDeclaration, ImportDeclaration)):
                continue
            else:
                self._analyze_statement(decl)

        return SemanticResult(
            diagnostics=tuple(self._diagnostics),
            expression_types=dict(self._expression_types),
            variable_bindings=dict(self._variable_bindings),
            function_bindings=dict(self._function_bindings),
            global_symbols=self._symbol_table.global_scope.symbols,
            struct_declarations=dict(self._struct_declarations),
            enum_declarations=dict(self._enum_declarations),
            constructor_bindings=dict(self._constructor_bindings),
            member_bindings=dict(self._member_bindings),
            enum_variant_bindings=dict(self._enum_variant_bindings),
            enum_constructor_bindings=dict(self._enum_constructor_bindings),
            match_variant_bindings=dict(self._match_variant_bindings),
            pattern_bindings=dict(self._pattern_bindings),
            function_reference_bindings=dict(self._function_reference_bindings),
            indirect_call_bindings=dict(self._indirect_call_bindings),
            lambda_function_bindings=dict(self._lambda_function_bindings),
            lambda_captures=dict(self._lambda_captures),
            lambda_capture_sources=dict(self._lambda_capture_sources),
            actor_spawn_bindings=dict(self._actor_spawn_bindings),
            actor_method_bindings=dict(self._actor_method_bindings),
            actor_message_call_owners=dict(self._actor_message_call_owners),
            actor_declarations=dict(self._actor_declarations),
        )

    @staticmethod
    def _types_compatible(actual: StaticType, expected: StaticType) -> bool:
        """Check callable value compatibility without losing inferred effect rows."""
        if actual == expected:
            return True
        if isinstance(actual, FunctionType) and isinstance(expected, FunctionType):
            if (
                actual.parameter_types != expected.parameter_types
                or actual.return_type != expected.return_type
            ):
                return False
            # An omitted row is an inferred/unknown row. Its concrete effects
            # are checked after generic specialization by EffectAnalyzer.
            if expected.effects is None or actual.effects is None:
                return True
            return set(actual.effects).issubset(expected.effects)
        return False

    def _error(self, span: SourceSpan, message: str) -> None:
        self._diagnostics.append(
            Diagnostic(
                phase=DiagnosticPhase.SEMANTIC,
                message=message,
                line=span.line,
                column=span.column,
                start_offset=span.start_offset,
                end_offset=span.end_offset,
            )
        )

    def _collect_type_declarations(self, program: Program) -> None:
        """Register all nominal types before resolving any function signatures."""
        for declaration in program.declarations:
            if isinstance(declaration, ActorDeclaration):
                name = declaration.name
                if name in self._actor_declarations or name in self._nominal_types or type_from_name(name) is not None or name in _BUILTIN_FUNCTIONS:
                    self._error(SourceSpan.from_token(declaration.name_token), f"Duplicate or reserved actor name '{name}'.")
                    continue
                self._actor_declarations[name] = declaration
            elif isinstance(declaration, StructDeclaration):
                name = declaration.name
                if name in self._nominal_types or type_from_name(name) is not None or name in _BUILTIN_FUNCTIONS:
                    self._error(SourceSpan.from_token(declaration.name_token),
                                f"Duplicate or reserved type name '{name}'.")
                    continue
                if not declaration.fields:
                    self._error(declaration.span, f"Struct '{name}' must declare at least one field.")
                    continue
                seen: set[str] = set()
                for item in declaration.fields:
                    if item.name in seen:
                        self._error(SourceSpan.from_token(item.name_token),
                                    f"Duplicate field '{item.name}' in struct '{name}'.")
                    seen.add(item.name)
                self._struct_declarations[name] = declaration
                self._nominal_types[name] = UserDefinedType(name, "struct")
            elif isinstance(declaration, EnumDeclaration):
                name = declaration.name
                if name in self._nominal_types or type_from_name(name) is not None or name in _BUILTIN_FUNCTIONS:
                    self._error(SourceSpan.from_token(declaration.name_token),
                                f"Duplicate or reserved type name '{name}'.")
                    continue
                seen_variants: set[str] = set()
                for variant in declaration.variants:
                    if variant.name in seen_variants:
                        self._error(SourceSpan.from_token(variant.name_token),
                                    f"Duplicate variant '{variant.name}' in enum '{name}'.")
                    seen_variants.add(variant.name)
                if not declaration.variants:
                    self._error(declaration.span, f"Enum '{name}' must declare at least one variant.")
                self._enum_declarations[name] = declaration
                self._nominal_types[name] = UserDefinedType(name, "enum")

    @staticmethod
    def _contains_task_type(value: StaticType | None) -> bool:
        if isinstance(value, TaskType):
            return True
        if isinstance(value, ArrayType):
            return SemanticAnalyzer._contains_task_type(value.element_type)
        if isinstance(value, FunctionType):
            return any(SemanticAnalyzer._contains_task_type(item) for item in value.parameter_types) or SemanticAnalyzer._contains_task_type(value.return_type)
        return False

    def _resolve_type(self, name: str) -> StaticType | None:
        resolved = type_from_name(name)
        if resolved is not None:
            # Built-in parsing handles nested primitive function signatures.
            if not isinstance(resolved, FunctionType):
                return resolved
            result = self._resolve_function_type(name)
            return None if result is not None and self._contains_task_type(result) else result
        if name.startswith("Actor<") and name.endswith(">"):
            actor_name = name[6:-1]
            return ActorType(actor_name) if actor_name in self._actor_declarations else None
        if name.startswith("fn("):
            return self._resolve_function_type(name)
        if name.endswith("[]"):
            element = self._resolve_type(name[:-2])
            if element is not None and element is not RifaiType.VOID and not is_error_type(element):
                return ArrayType(element)
        return self._nominal_types.get(name)

    @staticmethod
    def _split_type_list(value: str) -> tuple[str, ...] | None:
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

    def _resolve_function_type(self, name: str) -> FunctionType | None:
        if not name.startswith("fn("):
            return None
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
        raw_parameters = self._split_type_list(name[3:close])
        if raw_parameters is None:
            return None
        parameters = tuple(self._resolve_type(item) for item in raw_parameters)
        return_name = name[close + 3:]
        effects: tuple[str, ...] | None = None
        marker = return_name.find("!{")
        if marker >= 0:
            if not return_name.endswith("}") or return_name.find("!{", marker + 2) >= 0:
                return None
            raw_effects = return_name[marker + 2:-1]
            effects = tuple(raw_effects.split(",")) if raw_effects else ()
            allowed_effects = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
            if effects != tuple(sorted(set(effects))) or set(effects) - allowed_effects:
                return None
            return_name = return_name[:marker]
        result = self._resolve_type(return_name)
        if result is None or any(
            item is None or item is RifaiType.VOID or is_error_type(item)
            for item in parameters
        ):
            return None
        return FunctionType(
            tuple(item for item in parameters if item is not None), result, effects
        )

    # --- Pass 1: Function signature collection -------------------------------

    def _collect_function_signatures(self, program: Program) -> None:
        for decl in program.declarations:
            if not isinstance(decl, FunctionDeclaration):
                continue

            return_type = self._resolve_type(decl.return_type.name)
            if return_type is None:
                self._error(
                    decl.return_type.span,
                    f"Unknown return type '{decl.return_type.name}'.",
                )
                return_type = RifaiType.ERROR
            elif self._contains_task_type(return_type):
                self._error(decl.return_type.span, "Functions cannot return Task<T> handles; return the task result instead.")
                return_type = RifaiType.ERROR

            params: list[VariableSymbol] = []
            seen_params: set[str] = set()
            for param in decl.params:
                if param.name in _BUILTIN_FUNCTIONS:
                    self._error(
                        SourceSpan.from_token(param.name_token),
                        f"'{param.name}' is a reserved standard-library function name.",
                    )
                param_type = self._resolve_type(param.type_annotation.name)
                if param_type is None:
                    self._error(
                        param.type_annotation.span,
                        f"Unknown parameter type '{param.type_annotation.name}'.",
                    )
                    param_type = RifaiType.ERROR
                elif self._contains_task_type(param_type):
                    self._error(param.type_annotation.span, "Task handles cannot cross function boundaries as parameters.")
                    param_type = RifaiType.ERROR
                elif param_type is RifaiType.VOID:
                    self._error(
                        param.type_annotation.span,
                        f"Parameter '{param.name}' cannot have type 'void'.",
                    )
                    param_type = RifaiType.ERROR

                if param.name in seen_params:
                    self._error(
                        SourceSpan.from_token(param.name_token),
                        f"Duplicate parameter name '{param.name}' in function '{decl.name}'.",
                    )
                else:
                    seen_params.add(param.name)

                params.append(
                    VariableSymbol(
                        name=param.name,
                        rifai_type=param_type,
                        declaration_span=param.span,
                        is_parameter=True,
                        is_global=False,
                        scope_depth=1,
                    )
                )

            if decl.name in self._nominal_types:
                self._error(SourceSpan.from_token(decl.name_token),
                            f"Function name '{decl.name}' conflicts with a declared type.")
                continue

            if decl.name in _BUILTIN_FUNCTIONS:
                self._error(
                    SourceSpan.from_token(decl.name_token),
                    f"'{decl.name}' is a reserved standard-library function name.",
                )
                continue

            func_symbol = FunctionSymbol(
                name=decl.name,
                params=tuple(params),
                return_type=return_type,
                declaration_span=decl.span,
                effects=decl.effect_annotation,
                is_task=decl.is_task,
            )

            if not self._symbol_table.define_function(func_symbol):
                self._error(
                    SourceSpan.from_token(decl.name_token),
                    f"Duplicate declaration of function '{decl.name}'.",
                )
            else:
                self._function_bindings[id(decl)] = func_symbol

    # --- Pass 2: Function bodies & statements --------------------------------

    def _analyze_function_declaration(self, decl: FunctionDeclaration) -> None:
        func_symbol = self._function_bindings.get(id(decl))
        if func_symbol is None:
            # Duplicate function signature already reported in pass 1.
            return

        previous_function = self._current_function
        previous_loop_depth = self._loop_depth
        self._current_function = func_symbol
        self._loop_depth = 0
        self._symbol_table.enter_scope(f"fn:{decl.name}")
        try:
            for param_node, param_sym in zip(decl.params, func_symbol.params):
                if self._symbol_table.resolve_local(param_sym.name) is None:
                    self._symbol_table.define_variable(param_sym)
                    self._variable_bindings[id(param_node)] = param_sym

            for stmt in decl.body.statements:
                self._analyze_statement(stmt)

            if (
                func_symbol.return_type not in (RifaiType.VOID, RifaiType.ERROR)
                and not self._definitely_returns(decl.body)
            ):
                self._error(
                    SourceSpan.from_token(decl.name_token),
                    f"Function '{decl.name}' with return type '{func_symbol.return_type.value}' "
                    "must return a value on all execution paths.",
                )
        finally:
            self._symbol_table.exit_scope()
            self._current_function = previous_function
            self._loop_depth = previous_loop_depth

    def _analyze_statement(self, stmt: Statement) -> None:
        if isinstance(stmt, VariableDeclaration):
            self._analyze_variable_declaration(stmt)
        elif isinstance(stmt, AssignmentStatement):
            self._analyze_assignment(stmt)
        elif isinstance(stmt, IndexAssignmentStatement):
            self._analyze_index_assignment(stmt)
        elif isinstance(stmt, MemberAssignmentStatement):
            self._analyze_member_assignment(stmt)
        elif isinstance(stmt, BlockStatement):
            self._analyze_block(stmt)
        elif isinstance(stmt, TaskScopeStatement):
            self._task_scope_depth += 1
            try:
                self._analyze_block(stmt.body)
            finally:
                self._task_scope_depth -= 1
        elif isinstance(stmt, CancelStatement):
            if self._task_scope_depth == 0:
                self._error(stmt.span, "Task cancellation is only allowed inside a task scope.")
            task_type = self._analyze_expression(stmt.task)
            if not isinstance(task_type, TaskType) and not is_error_type(task_type):
                self._error(stmt.task.span, f"'cancel' expects a Task<T> handle, got '{task_type.value}'.")
        elif isinstance(stmt, IfStatement):
            self._analyze_if(stmt)
        elif isinstance(stmt, WhileStatement):
            self._analyze_while(stmt)
        elif isinstance(stmt, ForStatement):
            self._analyze_for(stmt)
        elif isinstance(stmt, BreakStatement):
            if self._loop_depth == 0:
                self._error(stmt.span, "'break' is only allowed inside a loop.")
        elif isinstance(stmt, ContinueStatement):
            if self._loop_depth == 0:
                self._error(stmt.span, "'continue' is only allowed inside a loop.")
        elif isinstance(stmt, ReturnStatement):
            self._analyze_return(stmt)
        elif isinstance(stmt, PrintStatement):
            self._analyze_print(stmt)
        elif isinstance(stmt, ExpressionStatement):
            self._analyze_expression(stmt.expression)
        elif isinstance(stmt, FunctionDeclaration):
            self._error(stmt.span, "Nested function declarations are not allowed.")

    def _analyze_spawn_expression(self, expression: SpawnExpression) -> StaticType:
        call = expression.call
        actor = self._actor_declarations.get(call.callee)
        if actor is not None:
            if call.arguments:
                self._error(call.span, f"Actor '{actor.name}' currently has no constructor parameters; state uses declared defaults.")
                for argument in call.arguments:
                    self._analyze_expression(argument)
            self._actor_spawn_bindings[id(call)] = actor
            return ActorType(actor.name)
        if self._task_scope_depth == 0:
            self._error(expression.span, "'spawn' is only allowed inside a task scope for task functions.")
        symbol = self._symbol_table.resolve(call.callee)
        if not isinstance(symbol, FunctionSymbol) or not symbol.is_task:
            self._error(call.span, "'spawn' requires a call to a function declared with 'task fn'.")
            for argument in call.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR
        if self._current_function is symbol:
            self._error(call.span, "A task function cannot spawn itself directly; use a distinct child task function.")
        previous = self._allow_task_call
        self._allow_task_call = True
        try:
            self._analyze_call(call)
        finally:
            self._allow_task_call = previous
        return TaskType(symbol.return_type)

    def _analyze_variable_declaration(self, stmt: VariableDeclaration) -> None:
        declared_type = (
            self._resolve_type(stmt.type_annotation.name)
            if stmt.type_annotation is not None
            else None
        )
        if declared_type is not None and self._contains_task_type(declared_type) and not isinstance(declared_type, TaskType):
            self._error(stmt.type_annotation.span if stmt.type_annotation is not None else stmt.span, "Task handles cannot be nested inside arrays or callable types.")
            declared_type = RifaiType.ERROR
        if stmt.type_annotation is not None and declared_type is None:
            self._error(
                stmt.type_annotation.span,
                f"Unknown type '{stmt.type_annotation.name}'.",
            )
            declared_type = RifaiType.ERROR
        elif declared_type is RifaiType.VOID:
            self._error(
                stmt.type_annotation.span,
                f"Variable '{stmt.name}' cannot have type 'void'.",
            )
            declared_type = RifaiType.ERROR

        if stmt.name in self._nominal_types:
            self._error(
                SourceSpan.from_token(stmt.name_token),
                f"Variable name '{stmt.name}' conflicts with a declared type.",
            )

        if stmt.name in _BUILTIN_FUNCTIONS:
            self._error(
                SourceSpan.from_token(stmt.name_token),
                f"'{stmt.name}' is a reserved standard-library function name.",
            )

        init_type = self._analyze_expression(
            stmt.initializer,
            expected_type=declared_type if declared_type is not None and is_array_type(declared_type) else None,
        )
        if declared_type is None:
            declared_type = init_type
        if isinstance(init_type, TaskType) and not isinstance(stmt.initializer, SpawnExpression):
            self._error(
                stmt.initializer.span,
                "Task handles cannot be copied or moved into another variable; initialize them directly from 'spawn'.",
            )
        if isinstance(init_type, TaskType) and self._task_scope_depth == 0:
            self._error(stmt.initializer.span, "Task handles must be stored inside the task scope that owns them.")
        if isinstance(declared_type, TaskType) and self._task_scope_depth == 0:
            self._error(stmt.span, "Task handles cannot be declared outside a task scope.")
        if (
            not is_error_type(declared_type)
            and not is_error_type(init_type)
            and not self._types_compatible(init_type, declared_type)
        ):
            self._error(
                stmt.initializer.span,
                f"Cannot initialize variable '{stmt.name}' of type '{declared_type.value}' "
                f"with value of type '{init_type.value}'.",
            )

        scope = self._symbol_table.current_scope
        var_symbol = VariableSymbol(
            name=stmt.name,
            rifai_type=declared_type,
            declaration_span=stmt.span,
            is_parameter=False,
            is_global=(scope.depth == 0),
            scope_depth=scope.depth,
        )

        if not self._symbol_table.define_variable(var_symbol):
            existing = self._symbol_table.resolve_local(stmt.name)
            if isinstance(existing, FunctionSymbol):
                self._error(
                    SourceSpan.from_token(stmt.name_token),
                    f"Global variable '{stmt.name}' conflicts with existing function '{stmt.name}'.",
                )
            else:
                self._error(
                    SourceSpan.from_token(stmt.name_token),
                    f"Duplicate declaration of variable '{stmt.name}' in the same scope.",
                )
        else:
            self._variable_bindings[id(stmt)] = var_symbol

    def _analyze_assignment(self, stmt: AssignmentStatement) -> None:
        symbol = self._symbol_table.resolve(stmt.name)
        if symbol is None:
            self._error(
                SourceSpan.from_token(stmt.name_token),
                f"Undefined variable '{stmt.name}'.",
            )
            return
        if isinstance(symbol, FunctionSymbol):
            self._error(
                SourceSpan.from_token(stmt.name_token),
                f"Cannot assign to function '{stmt.name}'.",
            )
            return

        symbol = self._capture_if_needed(symbol)
        is_current_capture = bool(
            self._lambda_contexts
            and any(
                id(captured) == id(symbol)
                for captured in self._lambda_contexts[-1].captures
            )
        )
        if is_current_capture:
            self._error(
                SourceSpan.from_token(stmt.name_token),
                f"Captured variable '{stmt.name}' is a value snapshot and cannot be reassigned inside a closure.",
            )
        self._variable_bindings[id(stmt)] = symbol
        value_type = self._analyze_expression(
            stmt.value,
            expected_type=symbol.rifai_type if is_array_type(symbol.rifai_type) else None,
        )
        if self._contains_task_type(symbol.rifai_type) or self._contains_task_type(value_type):
            self._error(stmt.value.span, "Task handles cannot be reassigned or moved into another variable; initialize them directly from 'spawn'.")
            return
        if (
            not is_error_type(symbol.rifai_type)
            and not is_error_type(value_type)
            and not self._types_compatible(value_type, symbol.rifai_type)
        ):
            self._error(
                stmt.value.span,
                f"Cannot assign value of type '{value_type.value}' to variable "
                f"'{stmt.name}' of type '{symbol.rifai_type.value}'.",
            )

    def _analyze_index_assignment(self, stmt: IndexAssignmentStatement) -> None:
        array_type = self._analyze_expression(stmt.array)
        index_type = self._analyze_expression(stmt.index)
        element_type = array_element_type(array_type)
        if element_type is None and not is_error_type(array_type):
            self._error(
                stmt.array.span,
                f"Indexed assignment requires an array, got '{array_type.value}'.",
            )
        if not is_error_type(index_type) and index_type is not RifaiType.INT:
            self._error(
                stmt.index.span,
                f"Array index must have type 'int', got '{index_type.value}'.",
            )
        value_type = self._analyze_expression(
            stmt.value,
            expected_type=element_type,
        )
        if self._contains_task_type(element_type) or self._contains_task_type(value_type):
            self._error(stmt.value.span, "Task handles cannot be stored in arrays.")
        if (
            element_type is not None
            and not is_error_type(value_type)
            and value_type != element_type
        ):
            self._error(
                stmt.value.span,
                f"Array element expects '{element_type.value}', got '{value_type.value}'.",
            )

    def _analyze_member_assignment(self, stmt: MemberAssignmentStatement) -> None:
        member_type = self._member_type(stmt.object, stmt.name, stmt.name_token, id(stmt))
        value_type = self._analyze_expression(stmt.value)
        if self._contains_task_type(member_type) or self._contains_task_type(value_type):
            self._error(stmt.value.span, "Task handles cannot be stored in struct fields.")
        if not is_error_type(member_type) and not is_error_type(value_type) and member_type != value_type:
            self._error(stmt.value.span,
                        f"Field '{stmt.name}' expects '{member_type.value}', got '{value_type.value}'.")

    def _member_type(
        self,
        object_expression: Expression,
        member_name: str,
        member_token,
        binding_key: int,
    ) -> StaticType:
        object_type = self._analyze_expression(object_expression)
        if isinstance(object_type, UserDefinedType) and object_type.kind == "struct":
            declaration = self._struct_declarations.get(object_type.name)
            field = next((item for item in declaration.fields if item.name == member_name), None) if declaration else None
            if field is None:
                self._error(SourceSpan.from_token(member_token),
                            f"Struct '{object_type.name}' has no field '{member_name}'.")
                return RifaiType.ERROR
            self._member_bindings[binding_key] = field
            result = self._resolve_type(field.type_annotation.name)
            return result or RifaiType.ERROR
        self._error(SourceSpan.from_token(member_token),
                    f"Field access requires a struct value, got '{object_type.value}'.")
        return RifaiType.ERROR

    def _analyze_block(self, block: BlockStatement) -> None:
        self._symbol_table.enter_scope("block")
        try:
            for stmt in block.statements:
                self._analyze_statement(stmt)
        finally:
            self._symbol_table.exit_scope()

    def _analyze_if(self, stmt: IfStatement) -> None:
        cond_type = self._analyze_expression(stmt.condition)
        if not is_error_type(cond_type) and cond_type is not RifaiType.BOOL:
            self._error(
                stmt.condition.span,
                f"'if' condition must have type 'bool', got '{cond_type.value}'.",
            )

        self._analyze_block(stmt.then_branch)
        if isinstance(stmt.else_branch, BlockStatement):
            self._analyze_block(stmt.else_branch)
        elif isinstance(stmt.else_branch, IfStatement):
            self._analyze_if(stmt.else_branch)

    def _analyze_while(self, stmt: WhileStatement) -> None:
        cond_type = self._analyze_expression(stmt.condition)
        if not is_error_type(cond_type) and cond_type is not RifaiType.BOOL:
            self._error(
                stmt.condition.span,
                f"'while' condition must have type 'bool', got '{cond_type.value}'.",
            )
        self._loop_depth += 1
        try:
            self._analyze_block(stmt.body)
        finally:
            self._loop_depth -= 1

    def _analyze_for(self, stmt: ForStatement) -> None:
        """Analyze for clauses and body in a dedicated loop scope."""
        self._symbol_table.enter_scope("for")
        try:
            if stmt.initializer is not None:
                self._analyze_statement(stmt.initializer)
            if stmt.condition is not None:
                cond_type = self._analyze_expression(stmt.condition)
                if not is_error_type(cond_type) and cond_type is not RifaiType.BOOL:
                    self._error(
                        stmt.condition.span,
                        f"'for' condition must have type 'bool', got '{cond_type.value}'.",
                    )
            if stmt.increment is not None:
                self._analyze_statement(stmt.increment)
            self._loop_depth += 1
            try:
                self._analyze_block(stmt.body)
            finally:
                self._loop_depth -= 1
        finally:
            self._symbol_table.exit_scope()

    def _analyze_return(self, stmt: ReturnStatement) -> None:
        if self._current_function is None:
            if stmt.value is not None:
                self._analyze_expression(stmt.value)
            self._error(stmt.span, "Return statement is only allowed inside a function.")
            return
        expected = self._current_function.return_type
        actual: StaticType | None = None
        if stmt.value is not None:
            actual = self._analyze_expression(
                stmt.value,
                expected_type=expected if is_array_type(expected) else None,
            )
            if self._contains_task_type(actual):
                self._error(stmt.value.span, "Task handles cannot be returned; await or cancel them inside their owning scope.")
                return
        if expected is RifaiType.VOID:
            if stmt.value is not None:
                self._error(stmt.value.span, f"Void function '{self._current_function.name}' cannot return a value.")
            return
        if stmt.value is None:
            self._error(stmt.span, f"Non-void function '{self._current_function.name}' must return a value of type '{expected.value}'.")
            return
        if actual is not None and not is_error_type(expected) and not is_error_type(actual) and not self._types_compatible(actual, expected):
            self._error(stmt.value.span, f"Return type mismatch in function '{self._current_function.name}': expected '{expected.value}', got '{actual.value}'.")

    def _analyze_print(self, stmt: PrintStatement) -> None:
        expr_type = self._analyze_expression(stmt.expression)
        if expr_type is RifaiType.VOID:
            self._error(
                stmt.expression.span, "Cannot print an expression of type 'void'."
            )
        elif isinstance(expr_type, TaskType):
            self._error(stmt.expression.span, "Task handles are not printable values.")

    # --- Expressions ---------------------------------------------------------

    def _analyze_expression(
        self,
        expr: Expression,
        *,
        expected_type: StaticType | None = None,
    ) -> StaticType:
        result_type: StaticType

        if isinstance(expr, LiteralExpression):
            result_type = self._type_of_literal(expr)
        elif isinstance(expr, VariableExpression):
            result_type = self._analyze_variable_expr(expr)
        elif isinstance(expr, GroupingExpression):
            result_type = self._analyze_expression(
                expr.expression,
                expected_type=expected_type,
            )
        elif isinstance(expr, SpawnExpression):
            result_type = self._analyze_spawn_expression(expr)
        elif isinstance(expr, ActorAskExpression):
            result_type = self._analyze_actor_message(expr.call, expects_reply=True)
        elif isinstance(expr, ActorSendExpression):
            self._analyze_actor_message(expr.call, expects_reply=False)
            result_type = RifaiType.VOID
        elif isinstance(expr, AwaitExpression):
            if self._task_scope_depth == 0:
                self._error(expr.span, "'await' is only allowed inside a task scope.")
            awaited_type = self._analyze_expression(expr.task)
            if isinstance(awaited_type, TaskType):
                result_type = awaited_type.result_type
            else:
                if not is_error_type(awaited_type):
                    self._error(expr.task.span, f"'await' expects a Task<T> handle, got '{awaited_type.value}'.")
                result_type = RifaiType.ERROR
        elif isinstance(expr, ArrayLiteralExpression):
            result_type = self._analyze_array_literal(expr, expected_type)
        elif isinstance(expr, IndexExpression):
            array_type = self._analyze_expression(expr.array)
            index_type = self._analyze_expression(expr.index)
            element_type = array_element_type(array_type)
            if element_type is None and not is_error_type(array_type):
                self._error(
                    expr.array.span,
                    f"Indexing requires an array, got '{array_type.value}'.",
                )
            if not is_error_type(index_type) and index_type is not RifaiType.INT:
                self._error(
                    expr.index.span,
                    f"Array index must have type 'int', got '{index_type.value}'.",
                )
            result_type = element_type or RifaiType.ERROR
        elif isinstance(expr, MemberExpression):
            if (
                isinstance(expr.object, VariableExpression)
                and expr.object.name in self._enum_declarations
            ):
                declaration = self._enum_declarations[expr.object.name]
                variant = next((item for item in declaration.variants if item.name == expr.name), None)
                if variant is None:
                    self._error(SourceSpan.from_token(expr.name_token),
                                f"Enum '{declaration.name}' has no variant '{expr.name}'.")
                    result_type = RifaiType.ERROR
                elif variant.payload_types:
                    self._error(SourceSpan.from_token(expr.name_token),
                                f"Enum variant '{declaration.name}.{expr.name}' requires {len(variant.payload_types)} payload value(s).")
                    result_type = RifaiType.ERROR
                else:
                    self._enum_variant_bindings[id(expr)] = (declaration.name, expr.name)
                    result_type = self._nominal_types[declaration.name]
            else:
                result_type = self._member_type(
                    expr.object, expr.name, expr.name_token, id(expr)
                )
        elif isinstance(expr, EnumConstructorExpression):
            result_type = self._analyze_enum_constructor(expr)
        elif isinstance(expr, MatchExpression):
            result_type = self._analyze_match_expression(expr)
        elif isinstance(expr, TryExpression):
            result_type = self._analyze_try_expression(expr)
        elif isinstance(expr, UnaryExpression):
            result_type = self._analyze_unary(expr)
        elif isinstance(expr, BinaryExpression):
            result_type = self._analyze_binary(expr)
        elif isinstance(expr, FunctionCallExpression):
            result_type = self._analyze_call(expr)
        elif isinstance(expr, LambdaExpression):
            result_type = self._analyze_lambda(expr)
        else:
            result_type = RifaiType.ERROR

        self._expression_types[id(expr)] = result_type
        return result_type


    def _analyze_actor_message(self, call: MethodCallExpression, *, expects_reply: bool) -> StaticType:
        if (
            expects_reply
            and self._current_function is not None
            and self._current_function.name.startswith("__rifai_actor_")
        ):
            self._error(call.span, "Actor handlers cannot synchronously 'ask' another actor; use 'send' to avoid scheduler re-entry.")
        receiver_type = self._analyze_expression(call.receiver)
        if not isinstance(receiver_type, ActorType):
            if not is_error_type(receiver_type):
                self._error(call.receiver.span, f"Actor message receiver must be an Actor<T> reference, got '{receiver_type.value}'.")
            for argument in call.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR

        actor = self._actor_declarations.get(receiver_type.actor_name)
        method = next((item for item in actor.methods if item.name == call.name), None) if actor else None
        if method is None:
            self._error(call.span, f"Actor '{receiver_type.actor_name}' has no message handler '{call.name}'.")
            for argument in call.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR

        if len(call.arguments) != len(method.params):
            self._error(call.span, f"Actor message '{actor.name}.{method.name}' expects {len(method.params)} argument(s), got {len(call.arguments)}.")
        for index, argument in enumerate(call.arguments):
            expected = self._resolve_type(method.params[index].type_annotation.name) if index < len(method.params) else None
            actual = self._analyze_expression(
                argument,
                expected_type=expected if expected is not None and is_array_type(expected) else None,
            )
            if self._contains_task_type(actual):
                self._error(argument.span, "Task handles cannot cross actor message boundaries.")
            if expected is not None and not is_error_type(actual) and not self._types_compatible(actual, expected):
                self._error(argument.span, f"Actor message argument {index + 1} expects '{expected.value}', got '{actual.value}'.")

        response_type = self._resolve_type(method.return_type.name)
        if response_type is None:
            self._error(method.return_type.span, f"Actor message '{actor.name}.{method.name}' has unknown response type '{method.return_type.name}'.")
            return RifaiType.ERROR
        self._actor_method_bindings[id(call)] = method
        self._actor_message_call_owners[id(call)] = (
            self._current_function.name if self._current_function is not None else None
        )
        if expects_reply and response_type is RifaiType.VOID:
            self._error(call.span, f"Actor message '{actor.name}.{method.name}' returns void; use 'send' instead of 'ask'.")
            return RifaiType.ERROR
        return response_type

    def _analyze_enum_constructor(self, expr: EnumConstructorExpression) -> StaticType:
        declaration = self._enum_declarations.get(expr.enum_name)
        if declaration is None:
            self._error(SourceSpan.from_token(expr.enum_token), f"Unknown enum '{expr.enum_name}'.")
            for argument in expr.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR
        variant = next((item for item in declaration.variants if item.name == expr.variant_name), None)
        if variant is None:
            self._error(SourceSpan.from_token(expr.variant_token),
                        f"Enum '{expr.enum_name}' has no variant '{expr.variant_name}'.")
            for argument in expr.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR
        if len(expr.arguments) != len(variant.payload_types):
            self._error(expr.span,
                        f"Enum variant '{expr.enum_name}.{expr.variant_name}' expects {len(variant.payload_types)} payload value(s), got {len(expr.arguments)}.")
        for index, argument in enumerate(expr.arguments):
            expected = (
                self._resolve_type(variant.payload_types[index].name)
                if index < len(variant.payload_types) else None
            )
            actual = self._analyze_expression(
                argument,
                expected_type=expected if expected is not None and is_array_type(expected) else None,
            )
            if expected is not None:
                if not is_error_type(actual) and not self._types_compatible(actual, expected):
                    self._error(argument.span,
                                f"Payload {index + 1} of '{expr.enum_name}.{expr.variant_name}' expects '{expected.value}', got '{actual.value}'.")
        self._enum_constructor_bindings[id(expr)] = (declaration, variant)
        return self._nominal_types[declaration.name]

    def _analyze_match_expression(self, expr: MatchExpression) -> StaticType:
        subject_type = self._analyze_expression(expr.subject)
        if not isinstance(subject_type, UserDefinedType) or subject_type.kind != "enum":
            self._error(
                expr.subject.span,
                f"'match' requires an enum value, got '{subject_type.value}'.",
            )
            for arm in expr.arms:
                if arm.guard is not None:
                    self._analyze_expression(arm.guard)
                self._analyze_expression(arm.body)
            return RifaiType.ERROR

        declaration = self._enum_declarations.get(subject_type.name)
        if declaration is None:
            self._error(expr.subject.span, f"Unknown enum type '{subject_type.name}'.")
            return RifaiType.ERROR

        all_variants = {item.name for item in declaration.variants}
        seen_variants: set[str] = set()
        wildcard_seen = False
        result_type: StaticType | None = None

        for arm in expr.arms:
            if wildcard_seen:
                self._error(arm.span, "An unguarded wildcard match arm must be the final arm.")

            self._symbol_table.enter_scope("match-arm")
            try:
                variant: EnumVariant | None = None
                if arm.wildcard:
                    if arm.bindings:
                        self._error(arm.span, "A wildcard pattern cannot bind enum payload values.")
                    if arm.guard is None:
                        if wildcard_seen:
                            self._error(arm.span, "A match expression can contain only one unguarded wildcard arm.")
                        if seen_variants == all_variants:
                            self._error(arm.span, "Unreachable wildcard match arm; all enum variants are already covered.")
                        wildcard_seen = True
                else:
                    if arm.enum_name != declaration.name:
                        self._error(
                            arm.enum_token and SourceSpan.from_token(arm.enum_token) or arm.span,
                            f"Pattern enum '{arm.enum_name}' does not match subject enum '{declaration.name}'.",
                        )
                    variant = next(
                        (item for item in declaration.variants if item.name == arm.variant_name),
                        None,
                    )
                    if variant is None:
                        self._error(
                            arm.variant_token and SourceSpan.from_token(arm.variant_token) or arm.span,
                            f"Enum '{declaration.name}' has no variant '{arm.variant_name}'.",
                        )
                    else:
                        if variant.name in seen_variants:
                            if arm.guard is None:
                                self._error(
                                    arm.span,
                                    f"Duplicate match arm for '{declaration.name}.{variant.name}'.",
                                )
                            else:
                                self._error(
                                    arm.span,
                                    f"Unreachable match arm for '{declaration.name}.{variant.name}'; "
                                    "an earlier unguarded arm already covers this variant.",
                                )
                        if arm.guard is None:
                            seen_variants.add(variant.name)
                        self._match_variant_bindings[id(arm)] = variant

                        if len(arm.bindings) != len(variant.payload_types):
                            self._error(
                                arm.span,
                                f"Pattern '{declaration.name}.{variant.name}' expects "
                                f"{len(variant.payload_types)} binding(s), got {len(arm.bindings)}.",
                            )
                        symbols: list[VariableSymbol] = []
                        for index, token in enumerate(arm.bindings):
                            if index >= len(variant.payload_types):
                                break
                            payload_type = self._resolve_type(
                                variant.payload_types[index].name
                            ) or RifaiType.ERROR
                            symbol = VariableSymbol(
                                name=token.lexeme,
                                rifai_type=payload_type,
                                declaration_span=SourceSpan.from_token(token),
                                is_parameter=False,
                                is_global=False,
                                scope_depth=self._symbol_table.current_scope.depth,
                            )
                            if not self._symbol_table.define_variable(symbol):
                                self._error(
                                    SourceSpan.from_token(token),
                                    f"Duplicate payload binding '{token.lexeme}' in match arm.",
                                )
                            else:
                                symbols.append(symbol)
                        self._pattern_bindings[id(arm)] = tuple(symbols)

                if arm.guard is not None:
                    guard_type = self._analyze_expression(arm.guard)
                    if not is_error_type(guard_type) and guard_type is not RifaiType.BOOL:
                        self._error(
                            arm.guard.span,
                            f"A match guard must have type 'bool', got '{guard_type.value}'.",
                        )

                body_type = self._analyze_expression(arm.body)
            finally:
                self._symbol_table.exit_scope()

            if body_type is RifaiType.VOID:
                self._error(arm.body.span, "A match arm must produce a non-void value.")
            if result_type is None:
                result_type = body_type
            elif not is_error_type(body_type) and body_type != result_type:
                self._error(
                    arm.body.span,
                    f"Match arm type mismatch: expected '{result_type.value}', got '{body_type.value}'.",
                )

        missing = sorted(all_variants - seen_variants)
        if missing and not wildcard_seen:
            self._error(
                expr.span,
                "Non-exhaustive match; missing variant(s): " + ", ".join(missing) + ".",
            )
        return result_type or RifaiType.ERROR

    def _analyze_array_literal(
        self,
        expr: ArrayLiteralExpression,
        expected_type: StaticType | None,
    ) -> StaticType:
        if not expr.elements:
            if expected_type is not None and is_array_type(expected_type):
                return expected_type
            self._error(
                expr.span,
                "An empty array literal requires an explicit array type annotation.",
            )
            return RifaiType.ERROR

        expected_element = array_element_type(expected_type) if expected_type is not None and is_array_type(expected_type) else None
        element_types = [
            self._analyze_expression(
                item,
                expected_type=expected_element if expected_element is not None and is_array_type(expected_element) else None,
            )
            for item in expr.elements
        ]
        first_type = element_types[0]
        if any(self._contains_task_type(item) for item in element_types):
            self._error(expr.span, "Task handles cannot be stored in arrays.")
            return RifaiType.ERROR
        inferred_array = (
            array_type_for(first_type)
            if not is_error_type(first_type) and first_type is not RifaiType.VOID
            else None
        )
        if inferred_array is None:
            self._error(
                expr.elements[0].span,
                f"Array elements must be values, got '{first_type.value}'.",
            )
            return RifaiType.ERROR

        result_type = expected_type if expected_type is not None and is_array_type(expected_type) else inferred_array
        expected_element = array_element_type(result_type)
        if expected_type is not None and not is_error_type(expected_type) and not is_array_type(expected_type):
            self._error(
                expr.span,
                f"Array literal cannot initialize a value of type '{expected_type.value}'.",
            )
        for item, actual_type in zip(expr.elements, element_types):
            if (
                expected_element is not None
                and not is_error_type(actual_type)
                and actual_type != expected_element
            ):
                self._error(
                    item.span,
                    f"Array elements must all have type '{expected_element.value}', got '{actual_type.value}'.",
                )
        return result_type

    @staticmethod
    def _type_of_literal(expr: LiteralExpression) -> RifaiType:
        if isinstance(expr.value, bool):
            return RifaiType.BOOL
        if isinstance(expr.value, int):
            return RifaiType.INT
        if isinstance(expr.value, float):
            return RifaiType.FLOAT
        if isinstance(expr.value, str):
            return RifaiType.STRING
        return RifaiType.ERROR

    def _capture_in_context(
        self,
        context: _LambdaContext,
        symbol: VariableSymbol,
    ) -> VariableSymbol:
        """Make one lexical context own a hidden slot for an outer symbol."""
        if symbol.is_global or symbol.scope_depth >= context.scope.depth:
            return symbol
        source_id = id(symbol)
        alias = context.aliases.get(source_id)
        if alias is None:
            alias = VariableSymbol(
                name=symbol.name,
                rifai_type=symbol.rifai_type,
                declaration_span=symbol.declaration_span,
                is_parameter=True,
                is_global=False,
                scope_depth=context.scope.depth,
            )
            if not context.scope.define(alias):
                # A source variable may already have been shadowed by an alias
                # with the same spelling. Resolve that alias rather than
                # silently binding a different source value.
                existing = context.scope.resolve_local(symbol.name)
                if not isinstance(existing, VariableSymbol) or existing.rifai_type != symbol.rifai_type:
                    raise RuntimeError(
                        f"Could not create closure capture for '{symbol.name}'."
                    )
                alias = existing
            context.aliases[source_id] = alias
            if alias not in context.captures:
                context.captures.append(alias)
                context.sources.append(symbol)
            self._captured_symbol_ids.add(id(alias))
        return alias

    def _capture_if_needed(self, symbol: VariableSymbol) -> VariableSymbol:
        """Forward an outer symbol through every intervening closure environment."""
        if not self._lambda_contexts or symbol.is_global:
            return symbol
        if self._contains_task_type(symbol.rifai_type):
            self._error(symbol.declaration_span, "Task handles cannot be captured by closures.")
            return symbol
        captured = symbol
        for context in self._lambda_contexts:
            captured = self._capture_in_context(context, captured)
        return captured

    def _analyze_variable_expr(self, expr: VariableExpression) -> StaticType:
        symbol = self._symbol_table.resolve(expr.name)
        if symbol is None:
            self._error(expr.span, f"Undefined variable '{expr.name}'.")
            return RifaiType.ERROR
        if isinstance(symbol, FunctionSymbol):
            if symbol.is_task:
                self._error(expr.span, f"Task function '{expr.name}' can only be started with 'spawn'.")
                return RifaiType.ERROR
            self._function_reference_bindings[id(expr)] = symbol
            return FunctionType(
                tuple(item.rifai_type for item in symbol.params),
                symbol.return_type,
                symbol.effects,
            )

        symbol = self._capture_if_needed(symbol)
        self._variable_bindings[id(expr)] = symbol
        return symbol.rifai_type

    def _analyze_lambda(self, expression: LambdaExpression) -> StaticType:
        parameter_types: list[StaticType] = []
        parameters: list[VariableSymbol] = []
        for parameter in expression.params:
            resolved = self._resolve_type(parameter.type_annotation.name)
            if resolved is None or resolved is RifaiType.VOID or is_error_type(resolved) or self._contains_task_type(resolved):
                self._error(
                    parameter.type_annotation.span,
                    f"Invalid lambda parameter type '{parameter.type_annotation.name}'.",
                )
                resolved = RifaiType.ERROR
            parameter_types.append(resolved)
            parameters.append(VariableSymbol(
                name=parameter.name,
                rifai_type=resolved,
                declaration_span=parameter.span,
                is_parameter=True,
                is_global=False,
                scope_depth=self._symbol_table.current_scope.depth + 1,
            ))

        return_type = self._resolve_type(expression.return_type.name)
        if return_type is None or self._contains_task_type(return_type):
            self._error(
                expression.return_type.span,
                f"Unknown lambda return type '{expression.return_type.name}'.",
            )
            return_type = RifaiType.ERROR

        while True:
            lambda_name = (
                f"__rifai_lambda_{expression.span.start_offset}_{self._lambda_serial}"
            )
            self._lambda_serial += 1
            if (
                lambda_name not in self._lambda_generated_names
                and self._symbol_table.global_scope.resolve_local(lambda_name) is None
            ):
                break
        self._lambda_generated_names.add(lambda_name)
        function = FunctionSymbol(
            name=lambda_name,
            params=tuple(parameters),
            return_type=return_type,
            declaration_span=expression.span,
            effects=expression.effect_annotation,
        )
        previous_function = self._current_function
        previous_loop_depth = self._loop_depth
        scope = self._symbol_table.enter_scope(f"lambda:{lambda_name}")
        context = _LambdaContext(scope=scope, captures=[], sources=[], aliases={})
        self._lambda_contexts.append(context)
        self._current_function = function
        self._loop_depth = 0
        try:
            for node, symbol in zip(expression.params, parameters):
                if not self._symbol_table.define_variable(symbol):
                    self._error(node.span, f"Duplicate lambda parameter '{node.name}'.")
                else:
                    self._variable_bindings[id(node)] = symbol
            for statement in expression.body.statements:
                self._analyze_statement(statement)
            if (
                function.return_type not in (RifaiType.VOID, RifaiType.ERROR)
                and not self._definitely_returns(expression.body)
            ):
                self._error(
                    expression.body.span,
                    f"Lambda with return type '{function.return_type.value}' must return a value on all execution paths.",
                )
        finally:
            self._symbol_table.exit_scope()
            self._lambda_contexts.pop()
            self._current_function = previous_function
            self._loop_depth = previous_loop_depth

        self._lambda_function_bindings[id(expression)] = function
        self._lambda_captures[id(expression)] = tuple(context.captures)
        self._lambda_capture_sources[id(expression)] = tuple(context.sources)
        return FunctionType(
            tuple(parameter_types), return_type, expression.effect_annotation
        )

    def _analyze_try_expression(self, expr: TryExpression) -> StaticType:
        """Validate postfix ? and return the Result success payload type."""
        actual_type = self._analyze_expression(expr.expression)
        if (
            expr.result_type_name is None
            or expr.output_result_type_name is None
            or expr.success_type_name is None
            or expr.error_type_name is None
        ):
            self._error(
                expr.span,
                "Postfix '?' could not resolve its Result propagation types.",
            )
            return RifaiType.ERROR

        expected_input = self._resolve_type(expr.result_type_name)
        if expected_input is None or is_error_type(actual_type) or actual_type != expected_input:
            if not is_error_type(actual_type):
                self._error(
                    expr.expression.span,
                    f"Postfix '?' expected '{expr.result_type_name}', got '{actual_type.value}'.",
                )
            return RifaiType.ERROR

        if self._current_function is None:
            self._error(expr.span, "Postfix '?' is only allowed inside a function.")
            return RifaiType.ERROR

        current_return_name = self._current_function.return_type.value
        if current_return_name != expr.output_result_type_name:
            self._error(
                expr.span,
                f"Postfix '?' requires the enclosing function to return '{expr.output_result_type_name}'.",
            )
            return RifaiType.ERROR

        input_enum = self._enum_declarations.get(expr.result_type_name)
        output_enum = self._enum_declarations.get(expr.output_result_type_name)
        if input_enum is None or output_enum is None:
            self._error(expr.span, "Postfix '?' requires concrete Result enum declarations.")
            return RifaiType.ERROR

        def payload_type(enum: EnumDeclaration, variant_name: str) -> str | None:
            variant = next((item for item in enum.variants if item.name == variant_name), None)
            if variant is None or len(variant.payload_types) != 1:
                return None
            return variant.payload_types[0].name

        input_success = payload_type(input_enum, "Ok")
        input_error = payload_type(input_enum, "Err")
        output_success = payload_type(output_enum, "Ok")
        output_error = payload_type(output_enum, "Err")
        if (
            input_success != expr.success_type_name
            or input_error != expr.error_type_name
            or output_success is None
            or output_error != expr.error_type_name
        ):
            self._error(
                expr.span,
                "Postfix '?' requires compatible Result<T, E> enums with one-value Ok and Err variants.",
            )
            return RifaiType.ERROR

        success_type = self._resolve_type(expr.success_type_name)
        if success_type is None or success_type is RifaiType.VOID or is_error_type(success_type):
            self._error(
                expr.span,
                f"Invalid Result success payload type '{expr.success_type_name}'.",
            )
            return RifaiType.ERROR
        return success_type

    def _analyze_unary(self, expr: UnaryExpression) -> RifaiType:
        operand_type = self._analyze_expression(expr.operand)
        if is_error_type(operand_type):
            return RifaiType.ERROR

        op_type = expr.operator.token_type
        if op_type is TokenType.MINUS:
            if is_numeric(operand_type):
                return operand_type
            self._error(
                expr.span,
                f"Unary '-' requires 'int' or 'float', got '{operand_type.value}'.",
            )
            return RifaiType.ERROR

        if op_type is TokenType.NOT:
            if operand_type is RifaiType.BOOL:
                return RifaiType.BOOL
            self._error(
                expr.span,
                f"Unary 'not' requires 'bool', got '{operand_type.value}'.",
            )
            return RifaiType.ERROR

        return RifaiType.ERROR

    def _analyze_binary(self, expr: BinaryExpression) -> RifaiType:
        left = self._analyze_expression(expr.left)
        right = self._analyze_expression(expr.right)
        if is_error_type(left) or is_error_type(right):
            return RifaiType.ERROR

        op = expr.operator.token_type

        if op is TokenType.PLUS:
            if left is right and left in (
                RifaiType.INT,
                RifaiType.FLOAT,
                RifaiType.STRING,
            ):
                return left
            self._error(
                expr.span,
                f"Operator '+' is not supported for '{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op in (TokenType.MINUS, TokenType.STAR):
            if left is right and is_numeric(left):
                return left
            self._error(
                expr.span,
                f"Operator '{expr.operator.lexeme}' is not supported for "
                f"'{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op is TokenType.SLASH:
            if left is right and is_numeric(left):
                return RifaiType.FLOAT
            self._error(
                expr.span,
                f"Operator '/' is not supported for '{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op is TokenType.MODULO:
            if left is RifaiType.INT and right is RifaiType.INT:
                return RifaiType.INT
            self._error(
                expr.span,
                f"Operator '%' requires 'int' operands, got '{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op in _RELATIONAL_OPS:
            if left is right and is_numeric(left):
                return RifaiType.BOOL
            self._error(
                expr.span,
                f"Comparison '{expr.operator.lexeme}' requires matching numeric operands, "
                f"got '{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op in _EQUALITY_OPS:
            if left is right and is_value_type(left):
                return RifaiType.BOOL
            self._error(
                expr.span,
                f"Equality '{expr.operator.lexeme}' is not supported for "
                f"'{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        if op in (TokenType.AND, TokenType.OR):
            if left is RifaiType.BOOL and right is RifaiType.BOOL:
                return RifaiType.BOOL
            self._error(
                expr.span,
                f"Logical operator '{expr.operator.lexeme}' requires 'bool' operands, "
                f"got '{left.value}' and '{right.value}'.",
            )
            return RifaiType.ERROR

        return RifaiType.ERROR

    def _analyze_call(self, expr: FunctionCallExpression) -> StaticType:
        struct = self._struct_declarations.get(expr.callee)
        if struct is not None:
            if len(expr.arguments) != len(struct.fields):
                self._error(
                    expr.span,
                    f"Struct '{expr.callee}' expects {len(struct.fields)} field value(s), got {len(expr.arguments)}.",
                )
            for index, argument in enumerate(expr.arguments):
                expected = (
                    self._resolve_type(struct.fields[index].type_annotation.name)
                    if index < len(struct.fields) else None
                )
                actual = self._analyze_expression(
                    argument,
                    expected_type=expected if expected is not None and is_array_type(expected) else None,
                )
                if expected is not None:
                    if not is_error_type(actual) and not self._types_compatible(actual, expected):
                        self._error(
                            argument.span,
                            f"Field '{struct.fields[index].name}' expects '{expected.value}', got '{actual.value}'.",
                        )
            self._constructor_bindings[id(expr)] = struct
            return self._nominal_types[struct.name]

        if expr.callee in {
            "abs", "min", "max", "sqrt", "round", "to_int", "to_float",
            "to_string", "contains", "starts_with", "ends_with", "substring",
            "read_text", "write_text", "file_exists",
        }:
            return self._analyze_standard_library_call(expr)
        if expr.callee == "len":
            argument_types = [
                self._analyze_expression(arg) for arg in expr.arguments
            ]
            if len(expr.arguments) != 1:
                self._error(expr.span, "'len' expects exactly one argument.")
                return RifaiType.ERROR
            argument_type = argument_types[0]
            if argument_type is RifaiType.STRING or is_array_type(argument_type):
                return RifaiType.INT
            if not is_error_type(argument_type):
                self._error(
                    expr.arguments[0].span,
                    f"'len' expects a string or array, got '{argument_type.value}'.",
                )
            return RifaiType.ERROR

        if expr.callee == "push":
            argument_types = [
                self._analyze_expression(arg) for arg in expr.arguments
            ]
            if len(expr.arguments) != 2:
                self._error(expr.span, "'push' expects an array and one element value.")
                return RifaiType.ERROR
            element_type = array_element_type(argument_types[0])
            if element_type is None:
                if not is_error_type(argument_types[0]):
                    self._error(
                        expr.arguments[0].span,
                        f"'push' expects an array as its first argument, got '{argument_types[0].value}'.",
                    )
                return RifaiType.ERROR
            if (
                not is_error_type(argument_types[1])
                and argument_types[1] != element_type
            ):
                self._error(
                    expr.arguments[1].span,
                    f"'push' expects an element of type '{element_type.value}', got '{argument_types[1].value}'.",
                )
            return RifaiType.VOID

        if expr.callee == "pop":
            argument_types = [
                self._analyze_expression(arg) for arg in expr.arguments
            ]
            if len(expr.arguments) != 1:
                self._error(expr.span, "'pop' expects exactly one array argument.")
                return RifaiType.ERROR
            element_type = array_element_type(argument_types[0])
            if element_type is None:
                if not is_error_type(argument_types[0]):
                    self._error(
                        expr.arguments[0].span,
                        f"'pop' expects an array, got '{argument_types[0].value}'.",
                    )
                return RifaiType.ERROR
            return element_type

        symbol = self._symbol_table.resolve(expr.callee)
        if symbol is None:
            self._error(
                SourceSpan.from_token(expr.callee_token),
                f"Undefined function '{expr.callee}'.",
            )
            for argument in expr.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR

        if isinstance(symbol, VariableSymbol):
            signature = symbol.rifai_type
            if not isinstance(signature, FunctionType):
                self._error(
                    SourceSpan.from_token(expr.callee_token),
                    f"'{expr.callee}' is a variable and cannot be called as a function.",
                )
                for argument in expr.arguments:
                    self._analyze_expression(argument)
                return RifaiType.ERROR
            symbol = self._capture_if_needed(symbol)
            self._indirect_call_bindings[id(expr)] = symbol
            if len(expr.arguments) != len(signature.parameter_types):
                self._error(
                    expr.span,
                    f"Callable '{expr.callee}' expects {len(signature.parameter_types)} argument(s), "
                    f"got {len(expr.arguments)}.",
                )
            for index, argument in enumerate(expr.arguments):
                expected = signature.parameter_types[index] if index < len(signature.parameter_types) else None
                actual = self._analyze_expression(
                    argument,
                    expected_type=expected if expected is not None and is_array_type(expected) else None,
                )
                if self._contains_task_type(actual):
                    self._error(argument.span, "Task handles cannot be passed to callable values.")
                if expected is not None and not is_error_type(actual) and not self._types_compatible(actual, expected):
                    self._error(
                        argument.span,
                        f"Argument {index + 1} of callable '{expr.callee}' expects "
                        f"'{expected.value}', got '{actual.value}'.",
                    )
            return signature.return_type

        if not isinstance(symbol, FunctionSymbol):
            self._error(
                SourceSpan.from_token(expr.callee_token),
                f"'{expr.callee}' cannot be called as a function.",
            )
            for argument in expr.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR

        if symbol.is_task and not self._allow_task_call:
            self._error(expr.span, f"Task function '{expr.callee}' must be invoked through 'spawn'.")
            for argument in expr.arguments:
                self._analyze_expression(argument)
            return RifaiType.ERROR

        self._function_bindings[id(expr)] = symbol
        if len(expr.arguments) != len(symbol.params):
            self._error(
                expr.span,
                f"Function '{expr.callee}' expects {len(symbol.params)} argument(s), "
                f"got {len(expr.arguments)}.",
            )

        for index, arg_node in enumerate(expr.arguments):
            expected = (
                symbol.params[index].rifai_type
                if index < len(symbol.params)
                else None
            )
            arg_type = self._analyze_expression(
                arg_node,
                expected_type=expected if is_array_type(expected) else None,
            )
            if self._contains_task_type(arg_type):
                self._error(arg_node.span, "Task handles cannot be passed as function arguments; tasks own their local state.")
            if (
                expected is not None
                and not is_error_type(arg_type)
                and not is_error_type(expected)
                and not self._types_compatible(arg_type, expected)
            ):
                self._error(
                    arg_node.span,
                    f"Argument {index + 1} of function '{expr.callee}' "
                    f"expects '{expected.value}', got '{arg_type.value}'.",
                )
        return symbol.return_type

    def _analyze_standard_library_call(self, expr: FunctionCallExpression) -> StaticType:
        name = expr.callee
        arguments = [self._analyze_expression(item) for item in expr.arguments]

        def arity(expected: int) -> bool:
            if len(arguments) != expected:
                self._error(expr.span, f"'{name}' expects {expected} argument(s), got {len(arguments)}.")
                return False
            return True

        def require(index: int, accepted: tuple[StaticType, ...], description: str) -> bool:
            if index >= len(arguments) or is_error_type(arguments[index]):
                return False
            if arguments[index] not in accepted:
                self._error(
                    expr.arguments[index].span,
                    f"'{name}' expects {description}, got '{arguments[index].value}'.",
                )
                return False
            return True

        numeric = (RifaiType.INT, RifaiType.FLOAT)
        if name == "abs":
            if not arity(1):
                return RifaiType.ERROR
            return arguments[0] if require(0, numeric, "an int or float") else RifaiType.ERROR
        if name in ("min", "max"):
            if not arity(2):
                return RifaiType.ERROR
            ok = require(0, numeric, "matching numeric values") and require(1, numeric, "matching numeric values")
            if ok and arguments[0] != arguments[1]:
                self._error(expr.span, f"'{name}' arguments must have the same numeric type.")
                ok = False
            return arguments[0] if ok else RifaiType.ERROR
        if name == "sqrt":
            if not arity(1):
                return RifaiType.ERROR
            return RifaiType.FLOAT if require(0, numeric, "an int or float") else RifaiType.ERROR
        if name == "round":
            if not arity(1):
                return RifaiType.ERROR
            return RifaiType.INT if require(0, numeric, "an int or float") else RifaiType.ERROR
        if name == "to_int":
            if not arity(1):
                return RifaiType.ERROR
            return RifaiType.INT if require(0, numeric, "an int or float") else RifaiType.ERROR
        if name == "to_float":
            if not arity(1):
                return RifaiType.ERROR
            return RifaiType.FLOAT if require(0, numeric, "an int or float") else RifaiType.ERROR
        if name == "to_string":
            if not arity(1):
                return RifaiType.ERROR
            if arguments[0] is RifaiType.VOID:
                self._error(expr.arguments[0].span, "'to_string' cannot convert void.")
                return RifaiType.ERROR
            return RifaiType.STRING
        if name in ("contains", "starts_with", "ends_with"):
            if not arity(2):
                return RifaiType.ERROR
            ok = require(0, (RifaiType.STRING,), "a string") and require(1, (RifaiType.STRING,), "a string")
            return RifaiType.BOOL if ok else RifaiType.ERROR
        if name == "substring":
            if not arity(3):
                return RifaiType.ERROR
            ok = (
                require(0, (RifaiType.STRING,), "a string")
                and require(1, (RifaiType.INT,), "an integer start index")
                and require(2, (RifaiType.INT,), "an integer end index")
            )
            return RifaiType.STRING if ok else RifaiType.ERROR
        if name in ("read_text", "file_exists"):
            if not arity(1):
                return RifaiType.ERROR
            if not require(0, (RifaiType.STRING,), "a relative path string"):
                return RifaiType.ERROR
            return RifaiType.STRING if name == "read_text" else RifaiType.BOOL
        if name == "write_text":
            if not arity(2):
                return RifaiType.ERROR
            ok = require(0, (RifaiType.STRING,), "a relative path string")
            ok = require(1, (RifaiType.STRING,), "text content") and ok
            return RifaiType.BOOL if ok else RifaiType.ERROR
        return RifaiType.ERROR

    # --- Control-flow return analysis ----------------------------------------

    def _definitely_returns(self, stmt: Statement) -> bool:
        if isinstance(stmt, ReturnStatement):
            return True
        if isinstance(stmt, BlockStatement):
            return any(self._definitely_returns(inner) for inner in stmt.statements)
        if isinstance(stmt, IfStatement):
            if stmt.else_branch is None:
                return False
            return self._definitely_returns(
                stmt.then_branch
            ) and self._definitely_returns(stmt.else_branch)
        return False
