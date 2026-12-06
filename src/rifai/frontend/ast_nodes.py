"""Abstract Syntax Tree (AST) node definitions and formatter for Rifa'i."""

from __future__ import annotations

from dataclasses import dataclass

from rifai.frontend.tokens import Token


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Source location span covering one or more tokens."""

    line: int
    column: int
    start_offset: int
    end_offset: int

    @classmethod
    def from_token(cls, token: Token) -> SourceSpan:
        """Create a span from a single token."""
        return cls(
            line=token.line,
            column=token.column,
            start_offset=token.start_offset,
            end_offset=token.end_offset,
        )

    @classmethod
    def between(cls, start: Token | SourceSpan, end: Token | SourceSpan) -> SourceSpan:
        """Create a span covering from `start` through `end`."""
        return cls(
            line=start.line,
            column=start.column,
            start_offset=start.start_offset,
            end_offset=end.end_offset,
        )


class ASTNode:
    """Base marker class for all Rifa'i AST nodes."""


class Statement(ASTNode):
    """Base marker class for all Rifa'i statement and declaration nodes."""


class Expression(ASTNode):
    """Base marker class for all Rifa'i expression nodes."""


@dataclass(frozen=True, slots=True)
class TypeAnnotation(ASTNode):
    """Explicit type annotation in variable declarations, parameters, and returns."""

    name: str
    token: Token
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Parameter(ASTNode):
    """Typed parameter in a function declaration."""

    name: str
    name_token: Token
    type_annotation: TypeAnnotation
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Program(ASTNode):
    """Root AST node representing an entire Rifa'i translation unit."""

    declarations: tuple[Statement, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ImportDeclaration(Statement):
    """A relative source-module import, optionally bound to a local module alias."""

    path: str
    path_token: Token
    span: SourceSpan
    alias: str | None = None


@dataclass(frozen=True, slots=True)
class StructField(ASTNode):
    """One named, statically typed field in a struct declaration."""

    name: str
    name_token: Token
    type_annotation: TypeAnnotation
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class StructDeclaration(Statement):
    """Nominal record type with an ordered field schema."""

    name: str
    name_token: Token
    fields: tuple[StructField, ...]
    span: SourceSpan
    type_parameters: tuple[Token, ...] = ()
    type_parameter_bounds: tuple[tuple[str, ...], ...] = ()
    visibility: str = "public"


@dataclass(frozen=True, slots=True)
class EnumVariant(ASTNode):
    """One enum case and the ordered types carried by its payload."""

    name: str
    name_token: Token
    payload_types: tuple[TypeAnnotation, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class EnumDeclaration(Statement):
    """Nominal algebraic data type with unit or typed payload variants."""

    name: str
    name_token: Token
    variants: tuple[EnumVariant, ...]
    span: SourceSpan
    type_parameters: tuple[Token, ...] = ()
    type_parameter_bounds: tuple[tuple[str, ...], ...] = ()
    visibility: str = "public"



@dataclass(frozen=True, slots=True)
class TraitMethodSignature(ASTNode):
    """A required or default method declared by a trait."""

    name: str
    name_token: Token
    params: tuple[Parameter, ...]
    return_type: TypeAnnotation
    span: SourceSpan
    body: BlockStatement | None = None
    effect_annotation: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class TraitDeclaration(Statement):
    """A compile-time trait with required/default methods and associated types."""

    name: str
    name_token: Token
    span: SourceSpan
    methods: tuple[TraitMethodSignature, ...] = ()
    associated_types: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TraitImplementation(Statement):
    """Explicit conformance including method and associated-type definitions."""

    trait_name: str
    trait_token: Token
    type_annotation: TypeAnnotation
    span: SourceSpan
    methods: tuple[FunctionDeclaration, ...] = ()
    associated_types: tuple[tuple[str, TypeAnnotation], ...] = ()


@dataclass(frozen=True, slots=True)
class ActorStateField(ASTNode):
    """One actor-owned state field with a source-level default expression."""

    name: str
    name_token: Token
    type_annotation: TypeAnnotation
    initializer: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ActorMethodDeclaration(ASTNode):
    """Public actor message contract and its generated private VM function."""

    name: str
    name_token: Token
    actor_name: str
    function_name: str
    params: tuple[Parameter, ...]
    return_type: TypeAnnotation
    span: SourceSpan
    effect_annotation: tuple[str, ...] | None = None
    function: FunctionDeclaration | None = None


@dataclass(frozen=True, slots=True)
class ActorDeclaration(Statement):
    """Isolated actor type, its private state layout, and public message handlers."""

    name: str
    name_token: Token
    fields: tuple[ActorStateField, ...]
    methods: tuple[ActorMethodDeclaration, ...]
    span: SourceSpan
    state_type_name: str | None = None
    visibility: str = "public"


@dataclass(frozen=True, slots=True)
class BlockStatement(Statement):
    """Lexically scoped sequence of statements enclosed in braces."""

    statements: tuple[Statement, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TaskScopeStatement(Statement):
    """A lexical lifetime boundary that owns every spawned child task."""

    body: BlockStatement
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class FunctionDeclaration(Statement):
    """Top-level function declaration."""

    name: str
    name_token: Token
    params: tuple[Parameter, ...]
    return_type: TypeAnnotation
    body: BlockStatement
    span: SourceSpan
    type_parameters: tuple[Token, ...] = ()
    type_parameter_bounds: tuple[tuple[str, ...], ...] = ()
    effect_annotation: tuple[str, ...] | None = None
    visibility: str = "public"
    is_task: bool = False


@dataclass(frozen=True, slots=True)
class VariableDeclaration(Statement):
    """Typed variable declaration with mandatory initializer."""

    name: str
    name_token: Token
    type_annotation: TypeAnnotation | None
    initializer: Expression
    span: SourceSpan
    visibility: str = "public"


@dataclass(frozen=True, slots=True)
class AssignmentStatement(Statement):
    """Variable reassignment statement."""

    name: str
    name_token: Token
    value: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IndexAssignmentStatement(Statement):
    """Assignment to one element of a typed array."""

    array: Expression
    index: Expression
    value: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class MemberAssignmentStatement(Statement):
    """Mutation of one field on a nominal struct value."""

    object: Expression
    name: str
    name_token: Token
    value: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IfStatement(Statement):
    """Conditional branch statement with optional else branch."""

    condition: Expression
    then_branch: BlockStatement
    else_branch: BlockStatement | IfStatement | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class WhileStatement(Statement):
    """While loop statement."""

    condition: Expression
    body: BlockStatement
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ForStatement(Statement):
    """C-style for loop with optional initializer, condition, and update clause."""

    initializer: Statement | None
    condition: Expression | None
    increment: Statement | None
    body: BlockStatement
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ForInStatement(Statement):
    """Source-level iteration over an array or a statically dispatched Iterator."""

    name: str
    name_token: Token
    iterable: Expression
    body: BlockStatement
    span: SourceSpan
    temporary_name: str
    index_name: str


@dataclass(frozen=True, slots=True)
class BreakStatement(Statement):
    """Exit the innermost enclosing loop."""

    keyword: Token
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ContinueStatement(Statement):
    """Continue at the update/condition point of the innermost loop."""

    keyword: Token
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class CancelStatement(Statement):
    """Request cancellation of a task owned by the current structured scope."""

    keyword: Token
    task: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ReturnStatement(Statement):
    """Return statement with optional return expression."""

    keyword: Token
    value: Expression | None
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PrintStatement(Statement):
    """Built-in print statement."""

    keyword: Token
    expression: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ExpressionStatement(Statement):
    """Standalone expression evaluated as a statement."""

    expression: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class LiteralExpression(Expression):
    """Literal constant expression (int, float, string, or bool)."""

    value: int | float | str | bool
    token: Token
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class VariableExpression(Expression):
    """Identifier reference expression."""

    name: str
    token: Token
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class UnaryExpression(Expression):
    """Prefix unary expression (`-` or `not`)."""

    operator: Token
    operand: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class TryExpression(Expression):
    """Propagate a typed Result error and unwrap its successful payload."""

    expression: Expression
    span: SourceSpan
    result_type_name: str | None = None
    output_result_type_name: str | None = None
    success_type_name: str | None = None
    error_type_name: str | None = None


@dataclass(frozen=True, slots=True)
class SpawnExpression(Expression):
    """Create a child task from a call to a task function."""

    call: FunctionCallExpression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ActorAskExpression(Expression):
    """Synchronously request a reply from one actor message handler."""

    call: MethodCallExpression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ActorSendExpression(Expression):
    """Enqueue a one-way actor message without waiting for a reply."""

    call: MethodCallExpression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class AwaitExpression(Expression):
    """Join a task handle and obtain its declared result."""

    task: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class BinaryExpression(Expression):
    """Infix binary expression."""

    left: Expression
    operator: Token
    right: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class GroupingExpression(Expression):
    """Parenthesized expression `(expr)`."""

    expression: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class FunctionCallExpression(Expression):
    """Function invocation expression, optionally with explicit type arguments."""

    callee: str
    callee_token: Token
    arguments: tuple[Expression, ...]
    span: SourceSpan
    type_arguments: tuple[TypeAnnotation, ...] = ()


@dataclass(frozen=True, slots=True)
class MethodCallExpression(Expression):
    """A receiver method call resolved to a statically selected trait implementation."""

    receiver: Expression
    name: str
    name_token: Token
    arguments: tuple[Expression, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class LambdaExpression(Expression):
    """Lexically scoped function expression with typed parameters and a block body."""

    params: tuple[Parameter, ...]
    return_type: TypeAnnotation
    body: BlockStatement
    span: SourceSpan
    effect_annotation: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class TypeApplicationExpression(Expression):
    """A generic nominal type in expression position, before member selection."""

    name: str
    name_token: Token
    type_arguments: tuple[TypeAnnotation, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class EnumConstructorExpression(Expression):
    """Construction of a payload-bearing enum case."""

    enum_name: str
    enum_token: Token
    variant_name: str
    variant_token: Token
    arguments: tuple[Expression, ...]
    span: SourceSpan
    type_arguments: tuple[TypeAnnotation, ...] = ()


@dataclass(frozen=True, slots=True)
class MatchArm(ASTNode):
    """A single exhaustive enum pattern and its result expression."""

    enum_name: str | None
    enum_token: Token | None
    variant_name: str | None
    variant_token: Token | None
    bindings: tuple[Token, ...]
    wildcard: bool
    body: Expression
    span: SourceSpan
    type_arguments: tuple[TypeAnnotation, ...] = ()
    guard: Expression | None = None


@dataclass(frozen=True, slots=True)
class MatchExpression(Expression):
    """Exhaustive expression-level match over a nominal enum value."""

    subject: Expression
    arms: tuple[MatchArm, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class ArrayLiteralExpression(Expression):
    """Homogeneous typed array literal."""

    elements: tuple[Expression, ...]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class IndexExpression(Expression):
    """Array element lookup."""

    array: Expression
    index: Expression
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class MemberExpression(Expression):
    """Struct field lookup or enum variant qualification."""

    object: Expression
    name: str
    name_token: Token
    span: SourceSpan


def _node_label(node: ASTNode) -> str:
    if isinstance(node, Program):
        return "Program"
    if isinstance(node, ImportDeclaration):
        return f"Import {node.path}" + (f" as {node.alias}" if node.alias else "")
    if isinstance(node, TraitDeclaration):
        return f"TraitDeclaration {node.name} ({len(node.methods)} method(s), {len(node.associated_types)} associated type(s))"
    if isinstance(node, TraitMethodSignature):
        return f"TraitMethod {node.name}"
    if isinstance(node, TraitImplementation):
        return f"TraitImplementation {node.trait_name} for {node.type_annotation.name} ({len(node.methods)} method(s), {len(node.associated_types)} associated type(s))"
    if isinstance(node, StructDeclaration):
        generic = "<" + ", ".join(item.lexeme for item in node.type_parameters) + ">" if node.type_parameters else ""
        return f"StructDeclaration {node.name}{generic}"
    if isinstance(node, StructField):
        return f"StructField {node.name}: {node.type_annotation.name}"
    if isinstance(node, EnumDeclaration):
        generic = "<" + ", ".join(item.lexeme for item in node.type_parameters) + ">" if node.type_parameters else ""
        return f"EnumDeclaration {node.name}{generic}"
    if isinstance(node, EnumVariant):
        payload = ", ".join(item.name for item in node.payload_types)
        return f"EnumVariant {node.name}({payload})"
    if isinstance(node, FunctionDeclaration):
        params = ", ".join(f"{p.name}: {p.type_annotation.name}" for p in node.params)
        generic = "<" + ", ".join(item.lexeme for item in node.type_parameters) + ">" if node.type_parameters else ""
        return f"FunctionDeclaration {node.name}{generic}({params}) -> {node.return_type.name}"
    if isinstance(node, Parameter):
        return f"Parameter {node.name}: {node.type_annotation.name}"
    if isinstance(node, VariableDeclaration):
        return f"VariableDeclaration {node.name}: {node.type_annotation.name if node.type_annotation else 'inferred'}"
    if isinstance(node, AssignmentStatement):
        return f"AssignmentStatement {node.name} ="
    if isinstance(node, IndexAssignmentStatement):
        return "IndexAssignmentStatement"
    if isinstance(node, MemberAssignmentStatement):
        return f"MemberAssignmentStatement .{node.name}"
    if isinstance(node, ArrayLiteralExpression):
        return f"ArrayLiteral[{len(node.elements)}]"
    if isinstance(node, IndexExpression):
        return "IndexExpression"
    if isinstance(node, MemberExpression):
        return f"MemberExpression .{node.name}"
    if isinstance(node, BlockStatement):
        return "BlockStatement"
    if isinstance(node, TaskScopeStatement):
        return "TaskScopeStatement"
    if isinstance(node, CancelStatement):
        return "CancelStatement"
    if isinstance(node, SpawnExpression):
        return "SpawnExpression"
    if isinstance(node, AwaitExpression):
        return "AwaitExpression"
    if isinstance(node, IfStatement):
        return "IfStatement"
    if isinstance(node, WhileStatement):
        return "WhileStatement"
    if isinstance(node, ForStatement):
        return "ForStatement"
    if isinstance(node, ForInStatement):
        return f"ForInStatement {node.name}"
    if isinstance(node, BreakStatement):
        return "BreakStatement"
    if isinstance(node, ContinueStatement):
        return "ContinueStatement"
    if isinstance(node, ReturnStatement):
        return "ReturnStatement"
    if isinstance(node, PrintStatement):
        return "PrintStatement"
    if isinstance(node, ExpressionStatement):
        return "ExpressionStatement"
    if isinstance(node, LiteralExpression):
        return f"Literal({node.value!r})"
    if isinstance(node, VariableExpression):
        return f"Variable({node.name})"
    if isinstance(node, UnaryExpression):
        return f"UnaryExpression({node.operator.lexeme})"
    if isinstance(node, TryExpression):
        return "TryExpression (?)"
    if isinstance(node, BinaryExpression):
        return f"BinaryExpression({node.operator.lexeme})"
    if isinstance(node, GroupingExpression):
        return "GroupingExpression"
    if isinstance(node, MethodCallExpression):
        return f"MethodCall .{node.name}"
    if isinstance(node, FunctionCallExpression):
        generic = "<" + ", ".join(item.name for item in node.type_arguments) + ">" if node.type_arguments else ""
        return f"FunctionCall({node.callee}{generic})"
    if isinstance(node, LambdaExpression):
        params = ", ".join(f"{item.name}: {item.type_annotation.name}" for item in node.params)
        return f"LambdaExpression({params}) -> {node.return_type.name}"
    if isinstance(node, TypeApplicationExpression):
        return f"TypeApplication({node.name}<{', '.join(item.name for item in node.type_arguments)}>)"
    if isinstance(node, EnumConstructorExpression):
        generic = "<" + ", ".join(item.name for item in node.type_arguments) + ">" if node.type_arguments else ""
        return f"EnumConstructor {node.enum_name}{generic}.{node.variant_name}"
    if isinstance(node, MatchExpression):
        return f"MatchExpression[{len(node.arms)} arms]"
    if isinstance(node, MatchArm):
        pattern = "_" if node.wildcard else f"{node.enum_name}.{node.variant_name}"
        return f"MatchArm {pattern}" + (" if guard" if node.guard is not None else "")
    return type(node).__name__


def _node_children(node: ASTNode) -> list[tuple[str | None, ASTNode]]:
    if isinstance(node, Program):
        return [(None, decl) for decl in node.declarations]
    if isinstance(node, TraitDeclaration):
        return [(f"method[{i}]", item) for i, item in enumerate(node.methods)]
    if isinstance(node, TraitMethodSignature):
        children: list[tuple[str | None, ASTNode]] = [
            (f"parameter[{i}]", item) for i, item in enumerate(node.params)
        ]
        children.append(("return_type", node.return_type))
        if node.body is not None:
            children.append(("default_body", node.body))
        return children
    if isinstance(node, TraitImplementation):
        return [
            ("target_type", node.type_annotation),
            *[(f"associated[{name}]", item) for name, item in node.associated_types],
            *[(f"method[{i}]", item) for i, item in enumerate(node.methods)],
        ]
    if isinstance(node, StructDeclaration):
        return [(None, item) for item in node.fields]
    if isinstance(node, EnumDeclaration):
        return [(None, item) for item in node.variants]
    if isinstance(node, MemberAssignmentStatement):
        return [("object", node.object), ("value", node.value)]
    if isinstance(node, MemberExpression):
        return [("object", node.object)]
    if isinstance(node, TryExpression):
        return [("result", node.expression)]
    if isinstance(node, MethodCallExpression):
        return [("receiver", node.receiver), *[(f"arg[{i}]", item) for i, item in enumerate(node.arguments)]]
    if isinstance(node, FunctionDeclaration):
        return [("body", node.body)]
    if isinstance(node, VariableDeclaration):
        return [("initializer", node.initializer)]
    if isinstance(node, AssignmentStatement):
        return [("value", node.value)]
    if isinstance(node, IndexAssignmentStatement):
        return [("array", node.array), ("index", node.index), ("value", node.value)]
    if isinstance(node, ArrayLiteralExpression):
        return [(f"element[{i}]", item) for i, item in enumerate(node.elements)]
    if isinstance(node, IndexExpression):
        return [("array", node.array), ("index", node.index)]
    if isinstance(node, BlockStatement):
        return [(None, stmt) for stmt in node.statements]
    if isinstance(node, IfStatement):
        children: list[tuple[str | None, ASTNode]] = [
            ("condition", node.condition),
            ("then", node.then_branch),
        ]
        if node.else_branch is not None:
            children.append(("else", node.else_branch))
        return children
    if isinstance(node, WhileStatement):
        return [("condition", node.condition), ("body", node.body)]
    if isinstance(node, ForStatement):
        children: list[tuple[str | None, ASTNode]] = []
        if node.initializer is not None:
            children.append(("initializer", node.initializer))
        if node.condition is not None:
            children.append(("condition", node.condition))
        if node.increment is not None:
            children.append(("increment", node.increment))
        children.append(("body", node.body))
        return children
    if isinstance(node, ForInStatement):
        return [("iterable", node.iterable), ("body", node.body)]
    if isinstance(node, (BreakStatement, ContinueStatement)):
        return []
    if isinstance(node, ReturnStatement):
        return [("value", node.value)] if node.value is not None else []
    if isinstance(node, PrintStatement):
        return [("expression", node.expression)]
    if isinstance(node, ExpressionStatement):
        return [(None, node.expression)]
    if isinstance(node, UnaryExpression):
        return [(None, node.operand)]
    if isinstance(node, BinaryExpression):
        return [(None, node.left), (None, node.right)]
    if isinstance(node, GroupingExpression):
        return [(None, node.expression)]
    if isinstance(node, FunctionCallExpression):
        return [(f"type_arg[{i}]", arg) for i, arg in enumerate(node.type_arguments)] + [(f"arg[{i}]", arg) for i, arg in enumerate(node.arguments)]
    if isinstance(node, LambdaExpression):
        return [(f"parameter[{i}]", item) for i, item in enumerate(node.params)] + [("body", node.body)]
    if isinstance(node, TypeApplicationExpression):
        return [(f"type_arg[{i}]", arg) for i, arg in enumerate(node.type_arguments)]
    if isinstance(node, EnumConstructorExpression):
        return [(f"type_arg[{i}]", arg) for i, arg in enumerate(node.type_arguments)] + [(f"payload[{i}]", arg) for i, arg in enumerate(node.arguments)]
    if isinstance(node, MatchExpression):
        return [("subject", node.subject), *[(None, arm) for arm in node.arms]]
    if isinstance(node, MatchArm):
        children = [(f"type_arg[{i}]", arg) for i, arg in enumerate(node.type_arguments)]
        if node.guard is not None:
            children.append(("guard", node.guard))
        children.append(("body", node.body))
        return children
    return []


def format_ast(node: ASTNode) -> str:
    """Return a human-readable tree representation of an AST node."""
    lines: list[str] = [_node_label(node)]

    def _walk(current: ASTNode, prefix: str) -> None:
        children = _node_children(current)
        for index, (edge_label, child) in enumerate(children):
            is_last = index == len(children) - 1
            connector = "└── " if is_last else "├── "
            child_prefix = prefix + ("    " if is_last else "│   ")
            label_text = f"{edge_label}: {_node_label(child)}" if edge_label else _node_label(child)
            lines.append(f"{prefix}{connector}{label_text}")
            _walk(child, child_prefix)

    _walk(node, "")
    return "\n".join(lines)
