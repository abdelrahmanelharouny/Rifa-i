"""Recursive Descent Parser for the Rifa'i programming language."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import wraps
from typing import Final

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.frontend.ast_nodes import (
    ArrayLiteralExpression,
    AssignmentStatement,
    BinaryExpression,
    BlockStatement,
    TaskScopeStatement,
    CancelStatement,
    ActorDeclaration,
    ActorStateField,
    ActorMethodDeclaration,
    ActorAskExpression,
    ActorSendExpression,
    SpawnExpression,
    AwaitExpression,
    Expression,
    ExpressionStatement,
    FunctionCallExpression,
    FunctionDeclaration,
    MethodCallExpression,
    TraitMethodSignature,
    LambdaExpression,
    TypeApplicationExpression,
    GroupingExpression,
    IndexAssignmentStatement,
    IndexExpression,
    MemberExpression,
    MemberAssignmentStatement,
    ImportDeclaration,
    StructDeclaration,
    TraitDeclaration,
    TraitImplementation,
    StructField,
    EnumDeclaration,
    EnumVariant,
    EnumConstructorExpression,
    MatchArm,
    MatchExpression,
    IfStatement,
    LiteralExpression,
    Parameter,
    PrintStatement,
    Program,
    ReturnStatement,
    SourceSpan,
    Statement,
    TypeAnnotation,
    UnaryExpression,
    TryExpression,
    VariableDeclaration,
    VariableExpression,
    WhileStatement,
    ForStatement,
    ForInStatement,
    BreakStatement,
    ContinueStatement,
)
from rifai.frontend.tokens import Token, TokenType

_TYPE_TOKENS: Final[frozenset[TokenType]] = frozenset(
    {
        TokenType.TYPE_INT,
        TokenType.TYPE_FLOAT,
        TokenType.TYPE_BOOL,
        TokenType.TYPE_STRING,
        TokenType.TYPE_VOID,
    }
)

MAX_PARSE_NESTING = 48


def _bounded_nesting(method):
    """Convert pathological recursive-descent nesting into a parser diagnostic."""
    @wraps(method)
    def guarded(self, *args, **kwargs):
        if self._nesting_depth >= MAX_PARSE_NESTING:
            raise self._error(
                self._peek(),
                f"Maximum parser nesting depth ({MAX_PARSE_NESTING}) exceeded.",
            )
        self._nesting_depth += 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._nesting_depth -= 1
    return guarded


_SYNC_STARTERS: Final[frozenset[TokenType]] = frozenset(
    {
        TokenType.FN,
        TokenType.TASK,
        TokenType.SCOPE,
        TokenType.CANCEL,
        TokenType.TRAIT,
        TokenType.IMPL,
        TokenType.LET,
        TokenType.IF,
        TokenType.WHILE,
        TokenType.FOR,
        TokenType.BREAK,
        TokenType.CONTINUE,
        TokenType.RETURN,
        TokenType.PRINT,
        TokenType.RIGHT_BRACE,
    }
)


class _ParseError(Exception):
    """Internal control-flow exception used for panic-mode recovery."""


@dataclass(frozen=True, slots=True)
class ParseResult:
    """Output produced by the Rifa'i Parser."""

    program: Program
    diagnostics: tuple[Diagnostic, ...]

    @property
    def has_errors(self) -> bool:
        """Return True when one or more syntax errors were recorded."""
        return len(self.diagnostics) > 0


class Parser:
    """Recursive Descent Parser consuming a Rifa'i token stream."""

    def __init__(self, tokens: Sequence[Token]) -> None:
        if not tokens:
            self._tokens: tuple[Token, ...] = (
                Token(TokenType.EOF, "", None, 1, 1, 0, 0),
            )
        else:
            self._tokens = tuple(tokens)
        self._index = 0
        self._nesting_depth = 0
        self._diagnostics: list[Diagnostic] = []
        # Enum declarations are collected from the complete token stream so
        # constructors stay distinguishable from receiver methods even when
        # an enum is declared later in the source file.
        self._enum_names = {
            self._tokens[index + 1].lexeme
            for index, token in enumerate(self._tokens[:-1])
            if token.token_type is TokenType.ENUM
            and self._tokens[index + 1].token_type is TokenType.IDENTIFIER
        }

    def parse(self) -> ParseResult:
        """Parse the token stream into a Program AST and accumulated diagnostics."""
        self._index = 0
        self._nesting_depth = 0
        self._diagnostics = []
        declarations: list[Statement] = []

        while not self._is_at_end():
            decl = self._parse_declaration()
            if decl is not None:
                declarations.append(decl)

        eof_token = self._peek()
        if declarations:
            program_span = SourceSpan.between(
                declarations[0].span, declarations[-1].span
            )
        else:
            program_span = SourceSpan.from_token(eof_token)

        return ParseResult(
            program=Program(declarations=tuple(declarations), span=program_span),
            diagnostics=tuple(self._diagnostics),
        )

    # --- Token navigation & error helpers ------------------------------------

    def _is_at_end(self) -> bool:
        return self._peek().token_type is TokenType.EOF

    def _peek(self, lookahead: int = 0) -> Token:
        pos = self._index + lookahead
        if pos >= len(self._tokens):
            return self._tokens[-1]
        return self._tokens[pos]

    def _previous(self) -> Token:
        return self._tokens[max(0, self._index - 1)]

    def _check(self, token_type: TokenType) -> bool:
        return self._peek().token_type is token_type

    def _advance(self) -> Token:
        token = self._peek()
        if token.token_type is not TokenType.EOF:
            self._index += 1
        return token

    def _match(self, *token_types: TokenType) -> Token | None:
        for token_type in token_types:
            if self._check(token_type):
                return self._advance()
        return None

    def _consume(self, token_type: TokenType, message: str) -> Token:
        if self._check(token_type):
            return self._advance()
        raise self._error(self._peek(), message)

    def _error(self, token: Token, message: str) -> _ParseError:
        self._diagnostics.append(
            Diagnostic(
                phase=DiagnosticPhase.PARSER,
                message=message,
                line=token.line,
                column=token.column,
                start_offset=token.start_offset,
                end_offset=token.end_offset,
            )
        )
        return _ParseError()

    def _synchronize(self) -> None:
        while not self._is_at_end():
            if self._previous().token_type is TokenType.SEMICOLON:
                return
            if self._peek().token_type in _SYNC_STARTERS:
                return
            self._advance()

    # --- Declarations & statements -------------------------------------------

    @_bounded_nesting
    def _parse_declaration(self) -> Statement | None:
        saved_index = self._index
        try:
            if self._check(TokenType.IDENTIFIER) and self._peek().lexeme in {"pub", "public", "private"}:
                modifier = self._advance()
                declaration = self._parse_declaration()
                if declaration is None or not hasattr(declaration, "visibility"):
                    raise self._error(modifier, "Visibility modifiers apply only to top-level functions, types, and variables.")
                visibility = "private" if modifier.lexeme == "private" else "public"
                return replace(declaration, visibility=visibility)
            if self._check(TokenType.TRAIT):
                return self._parse_trait_declaration()
            if self._check(TokenType.IMPL):
                return self._parse_trait_implementation()
            if self._check(TokenType.IMPORT):
                return self._parse_import_declaration()
            if self._check(TokenType.ACTOR):
                return self._parse_actor_declaration()
            if self._check(TokenType.STRUCT):
                return self._parse_struct_declaration()
            if self._check(TokenType.ENUM):
                return self._parse_enum_declaration()
            if self._check(TokenType.TASK):
                task_token = self._advance()
                if not self._check(TokenType.FN):
                    raise self._error(self._peek(), "Expected 'fn' after 'task'.")
                return self._parse_function_declaration(is_task=True, task_token=task_token)
            if self._check(TokenType.FN):
                return self._parse_function_declaration()
            return self._parse_statement()
        except _ParseError:
            self._synchronize()
            # Prevent infinite loop: if recovery didn't advance, force it.
            if self._index == saved_index:
                self._advance()
            return None


    def _parse_trait_declaration(self) -> TraitDeclaration:
        keyword = self._consume(TokenType.TRAIT, "Expected 'trait'.")
        name = self._consume(TokenType.IDENTIFIER, "Expected trait name.")
        self._consume(TokenType.LEFT_BRACE, "Expected '{' after trait name.")
        methods: list[TraitMethodSignature] = []
        associated_types: list[str] = []
        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            if self._check(TokenType.IDENTIFIER) and self._peek().lexeme == "type":
                self._advance()
                associated = self._consume(TokenType.IDENTIFIER, "Expected associated type name.")
                if associated.lexeme in associated_types:
                    raise self._error(associated, f"Associated type '{associated.lexeme}' is declared more than once.")
                self._consume(TokenType.SEMICOLON, "Expected ';' after associated type declaration.")
                associated_types.append(associated.lexeme)
                continue
            method = self._consume(TokenType.FN, "Expected a trait method or associated type declaration.")
            method_name = self._consume(TokenType.IDENTIFIER, "Expected trait method name.")
            if self._check(TokenType.LESS):
                raise self._error(self._peek(), "Generic trait methods are not supported in this version.")
            self._consume(TokenType.LEFT_PAREN, "Expected '(' after trait method name.")
            params: list[Parameter] = []
            if not self._check(TokenType.RIGHT_PAREN):
                while True:
                    param_name = self._consume(TokenType.IDENTIFIER, "Expected trait method parameter name.")
                    self._consume(TokenType.COLON, "Expected ':' after trait method parameter name.")
                    param_type = self._parse_type_annotation("Expected trait method parameter type.")
                    params.append(Parameter(
                        name=param_name.lexeme,
                        name_token=param_name,
                        type_annotation=param_type,
                        span=SourceSpan.between(param_name, param_type.span),
                    ))
                    if self._match(TokenType.COMMA) is None:
                        break
            self._consume(TokenType.RIGHT_PAREN, "Expected ')' after trait method parameters.")
            self._consume(TokenType.ARROW, "Expected '->' before trait method return type.")
            return_type = self._parse_type_annotation("Expected trait method return type.")
            effect_annotation = self._parse_effect_set()
            body = self._parse_block() if self._check(TokenType.LEFT_BRACE) else None
            end: Token | SourceSpan
            if body is None:
                end = self._consume(TokenType.SEMICOLON, "Expected ';' after trait method signature.")
            else:
                end = body.span
            methods.append(TraitMethodSignature(
                name=method_name.lexeme,
                name_token=method_name,
                params=tuple(params),
                return_type=return_type,
                span=SourceSpan.between(method, end),
                body=body,
                effect_annotation=effect_annotation,
            ))
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after trait declaration.")
        return TraitDeclaration(
            name=name.lexeme,
            name_token=name,
            span=SourceSpan.between(keyword, close),
            methods=tuple(methods),
            associated_types=tuple(associated_types),
        )

    def _parse_trait_implementation(self) -> TraitImplementation:
        keyword = self._consume(TokenType.IMPL, "Expected 'impl'.")
        trait = self._consume(TokenType.IDENTIFIER, "Expected trait name after 'impl'.")
        trait_name = trait.lexeme
        while self._match(TokenType.DOUBLE_COLON) is not None:
            part = self._consume(TokenType.IDENTIFIER, "Expected trait name after '::'.")
            trait_name += "::" + part.lexeme
        self._consume(TokenType.FOR, "Expected 'for' in trait implementation.")
        concrete_type = self._parse_type_annotation("Expected a concrete type after 'for'.")
        if semi := self._match(TokenType.SEMICOLON):
            return TraitImplementation(
                trait_name=trait_name,
                trait_token=trait,
                type_annotation=concrete_type,
                span=SourceSpan.between(keyword, semi),
            )
        self._consume(TokenType.LEFT_BRACE, "Expected ';' or '{' after trait implementation target.")
        methods: list[FunctionDeclaration] = []
        associated_types: list[tuple[str, TypeAnnotation]] = []
        seen_associated: set[str] = set()
        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            if self._check(TokenType.IDENTIFIER) and self._peek().lexeme == "type":
                self._advance()
                associated = self._consume(TokenType.IDENTIFIER, "Expected associated type name.")
                if associated.lexeme in seen_associated:
                    raise self._error(associated, f"Associated type '{associated.lexeme}' is defined more than once.")
                self._consume(TokenType.ASSIGN, "Expected '=' in associated type definition.")
                value = self._parse_type_annotation("Expected associated type value.")
                self._consume(TokenType.SEMICOLON, "Expected ';' after associated type definition.")
                seen_associated.add(associated.lexeme)
                associated_types.append((associated.lexeme, value))
                continue
            if not self._check(TokenType.FN):
                raise self._error(self._peek(), "Expected a method or associated type definition inside trait implementation.")
            methods.append(self._parse_function_declaration())
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after trait implementation.")
        return TraitImplementation(
            trait_name=trait_name,
            trait_token=trait,
            type_annotation=concrete_type,
            span=SourceSpan.between(keyword, close),
            methods=tuple(methods),
            associated_types=tuple(associated_types),
        )

    def _parse_import_declaration(self) -> ImportDeclaration:
        keyword = self._consume(TokenType.IMPORT, "Expected 'import'.")
        path = self._consume(TokenType.STRING, "Expected a quoted relative module path.")
        alias = None
        if self._check(TokenType.IDENTIFIER) and self._peek().lexeme == "as":
            self._advance()
            alias = self._consume(TokenType.IDENTIFIER, "Expected a module alias after 'as'.").lexeme
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after import.")
        return ImportDeclaration(
            path=str(path.literal),
            path_token=path,
            span=SourceSpan.between(keyword, semi),
            alias=alias,
        )


    def _parse_actor_declaration(self) -> ActorDeclaration:
        """Parse an actor's private state fields and message-handler functions."""
        keyword = self._consume(TokenType.ACTOR, "Expected 'actor'.")
        name = self._consume(TokenType.IDENTIFIER, "Expected actor name.")
        self._consume(TokenType.LEFT_BRACE, "Expected '{' after actor name.")
        fields: list[ActorStateField] = []
        methods: list[ActorMethodDeclaration] = []
        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            if self._check(TokenType.IDENTIFIER) and self._peek().lexeme == "state":
                state_token = self._advance()
                field_name = self._consume(TokenType.IDENTIFIER, "Expected actor state field name.")
                self._consume(TokenType.COLON, "Expected ':' after actor state field name.")
                field_type = self._parse_type_annotation("Expected actor state field type.")
                self._consume(TokenType.ASSIGN, "Actor state fields require an explicit default value.")
                initializer = self._parse_expression()
                end = self._consume(TokenType.SEMICOLON, "Expected ';' after actor state field.")
                fields.append(ActorStateField(
                    name=field_name.lexeme,
                    name_token=field_name,
                    type_annotation=field_type,
                    initializer=initializer,
                    span=SourceSpan.between(state_token, end),
                ))
                continue
            if self._check(TokenType.FN):
                function = self._parse_function_declaration()
                if not function.params or function.params[0].name != "self" or function.params[0].type_annotation.name != "Self":
                    raise self._error(
                        function.name_token,
                        f"Actor method '{function.name}' must start with 'self: Self'.",
                    )
                methods.append(ActorMethodDeclaration(
                    name=function.name,
                    name_token=function.name_token,
                    actor_name=name.lexeme,
                    function_name="",
                    params=function.params[1:],
                    return_type=function.return_type,
                    span=function.span,
                    effect_annotation=function.effect_annotation,
                    function=function,
                ))
                continue
            raise self._error(
                self._peek(),
                "Expected 'state' field or 'fn' message handler inside actor declaration.",
            )
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after actor declaration.")
        return ActorDeclaration(
            name=name.lexeme,
            name_token=name,
            fields=tuple(fields),
            methods=tuple(methods),
            span=SourceSpan.between(keyword, close),
        )

    def _parse_struct_declaration(self) -> StructDeclaration:
        keyword = self._consume(TokenType.STRUCT, "Expected 'struct'.")
        name = self._consume(TokenType.IDENTIFIER, "Expected struct name.")
        type_parameters, type_parameter_bounds = self._parse_generic_parameters()
        self._consume(TokenType.LEFT_BRACE, "Expected '{' after struct name.")
        fields: list[StructField] = []
        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            field_name = self._consume(TokenType.IDENTIFIER, "Expected struct field name.")
            self._consume(TokenType.COLON, "Expected ':' after struct field name.")
            field_type = self._parse_type_annotation("Expected struct field type.")
            end: Token | SourceSpan = field_type.span
            if self._match(TokenType.COMMA, TokenType.SEMICOLON) is not None:
                end = self._previous()
            elif not self._check(TokenType.RIGHT_BRACE):
                raise self._error(self._peek(), "Expected ',' or ';' after struct field.")
            fields.append(StructField(
                name=field_name.lexeme,
                name_token=field_name,
                type_annotation=field_type,
                span=SourceSpan.between(field_name, end),
            ))
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after struct fields.")
        return StructDeclaration(
            name=name.lexeme,
            name_token=name,
            fields=tuple(fields),
            span=SourceSpan.between(keyword, close),
            type_parameters=type_parameters,
            type_parameter_bounds=type_parameter_bounds,
        )

    def _parse_enum_declaration(self) -> EnumDeclaration:
        keyword = self._consume(TokenType.ENUM, "Expected 'enum'.")
        name = self._consume(TokenType.IDENTIFIER, "Expected enum name.")
        type_parameters, type_parameter_bounds = self._parse_generic_parameters()
        self._consume(TokenType.LEFT_BRACE, "Expected '{' after enum name.")
        variants: list[EnumVariant] = []
        if not self._check(TokenType.RIGHT_BRACE):
            while True:
                variant_token = self._consume(TokenType.IDENTIFIER, "Expected enum variant name.")
                payload: list[TypeAnnotation] = []
                end: Token | SourceSpan = variant_token
                if self._match(TokenType.LEFT_PAREN) is not None:
                    if not self._check(TokenType.RIGHT_PAREN):
                        while True:
                            payload.append(self._parse_type_annotation("Expected enum payload type."))
                            if self._match(TokenType.COMMA) is None:
                                break
                    end = self._consume(TokenType.RIGHT_PAREN, "Expected ')' after enum payload types.")
                variants.append(EnumVariant(
                    name=variant_token.lexeme,
                    name_token=variant_token,
                    payload_types=tuple(payload),
                    span=SourceSpan.between(variant_token, end),
                ))
                if self._match(TokenType.COMMA) is None:
                    break
                if self._check(TokenType.RIGHT_BRACE):
                    break
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after enum variants.")
        return EnumDeclaration(
            name=name.lexeme,
            name_token=name,
            variants=tuple(variants),
            span=SourceSpan.between(keyword, close),
            type_parameters=type_parameters,
            type_parameter_bounds=type_parameter_bounds,
        )

    def _parse_effect_set(self) -> tuple[str, ...] | None:
        """Parse an optional closed effect row: !{FileRead,FileWrite}."""
        if self._match(TokenType.BANG) is None:
            return None
        self._consume(TokenType.LEFT_BRACE, "Expected '{' after '!' in effect annotation.")
        allowed = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        effects: list[str] = []
        if not self._check(TokenType.RIGHT_BRACE):
            while True:
                token = self._consume(
                    TokenType.IDENTIFIER,
                    "Expected an effect name inside the effect annotation.",
                )
                if token.lexeme not in allowed:
                    raise self._error(
                        token,
                        f"Unknown effect '{token.lexeme}'. Supported effects are: "
                        + ", ".join(sorted(allowed)) + ".",
                    )
                if token.lexeme in effects:
                    raise self._error(token, f"Duplicate effect '{token.lexeme}'.")
                effects.append(token.lexeme)
                if self._match(TokenType.COMMA) is None:
                    break
        self._consume(TokenType.RIGHT_BRACE, "Expected '}' after effect annotation.")
        return tuple(sorted(effects))

    def _parse_function_declaration(
        self, *, is_task: bool = False, task_token: Token | None = None
    ) -> FunctionDeclaration:
        fn_token = self._consume(TokenType.FN, "Expected 'fn' keyword.")
        name_token = self._consume(TokenType.IDENTIFIER, "Expected function name.")
        type_parameters, type_parameter_bounds = self._parse_generic_parameters()
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after function name.")

        params: list[Parameter] = []
        if not self._check(TokenType.RIGHT_PAREN):
            while True:
                param_name = self._consume(
                    TokenType.IDENTIFIER, "Expected parameter name."
                )
                self._consume(TokenType.COLON, "Expected ':' after parameter name.")
                param_type = self._parse_type_annotation("Expected parameter type.")
                params.append(
                    Parameter(
                        name=param_name.lexeme,
                        name_token=param_name,
                        type_annotation=param_type,
                        span=SourceSpan.between(param_name, param_type.span),
                    )
                )
                if self._match(TokenType.COMMA) is None:
                    break

        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after parameters.")
        self._consume(TokenType.ARROW, "Expected '->' before function return type.")
        return_type = self._parse_type_annotation("Expected function return type.")
        effect_annotation = self._parse_effect_set()
        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before function body.")
        body = self._parse_block()

        return FunctionDeclaration(
            name=name_token.lexeme,
            name_token=name_token,
            params=tuple(params),
            return_type=return_type,
            body=body,
            span=SourceSpan.between(task_token or fn_token, body.span),
            type_parameters=type_parameters,
            type_parameter_bounds=type_parameter_bounds,
            effect_annotation=effect_annotation,
            is_task=is_task,
        )

    def _parse_generic_parameters(self) -> tuple[tuple[Token, ...], tuple[tuple[str, ...], ...]]:
        if self._match(TokenType.LESS) is None:
            return (), ()
        names: list[Token] = []
        bounds: list[tuple[str, ...]] = []
        while True:
            name = self._consume(TokenType.IDENTIFIER, "Expected generic type parameter name.")
            names.append(name)
            parameter_bounds: list[str] = []
            if self._match(TokenType.COLON) is not None:
                def parse_constraint(message: str) -> str:
                    first = self._consume(TokenType.IDENTIFIER, message)
                    name = first.lexeme
                    while self._match(TokenType.DOUBLE_COLON) is not None:
                        part = self._consume(TokenType.IDENTIFIER, "Expected constraint name after '::'.")
                        name += "::" + part.lexeme
                    return name
                parameter_bounds.append(parse_constraint("Expected type constraint name."))
                while self._match(TokenType.PLUS) is not None:
                    parameter_bounds.append(parse_constraint("Expected type constraint after '+'."))

            bounds.append(tuple(parameter_bounds))
            if self._match(TokenType.COMMA) is None:
                break
        self._consume(TokenType.GREATER, "Expected '>' after generic type parameters.")
        return tuple(names), tuple(bounds)

    def _looks_like_type_application_suffix(self) -> bool:
        if not self._check(TokenType.LESS):
            return False
        depth = 0
        for index in range(self._index, len(self._tokens)):
            token_type = self._tokens[index].token_type
            if token_type is TokenType.LESS:
                depth += 1
            elif token_type is TokenType.GREATER:
                depth -= 1
                if depth == 0:
                    next_index = index + 1
                    return next_index < len(self._tokens) and self._tokens[next_index].token_type in {
                        TokenType.LEFT_PAREN, TokenType.DOT
                    }
        return False

    def _parse_type_arguments(self) -> tuple[TypeAnnotation, ...]:
        self._consume(TokenType.LESS, "Expected '<' before type arguments.")
        arguments: list[TypeAnnotation] = []
        while True:
            arguments.append(self._parse_type_annotation("Expected type argument."))
            if self._match(TokenType.COMMA) is None:
                break
        self._consume(TokenType.GREATER, "Expected '>' after type arguments.")
        return tuple(arguments)

    @_bounded_nesting
    def _parse_type_annotation(self, message: str) -> TypeAnnotation:
        token = self._peek()
        if token.token_type is TokenType.FN:
            self._advance()
            self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'fn' in function type.")
            parameters: list[TypeAnnotation] = []
            if not self._check(TokenType.RIGHT_PAREN):
                while True:
                    parameters.append(self._parse_type_annotation("Expected function parameter type."))
                    if self._match(TokenType.COMMA) is None:
                        break
            self._consume(TokenType.RIGHT_PAREN, "Expected ')' after function parameter types.")
            self._consume(TokenType.ARROW, "Expected '->' in function type.")
            result = self._parse_type_annotation("Expected function return type.")
            effects = self._parse_effect_set()
            name = "fn(" + ",".join(item.name for item in parameters) + ")->" + result.name
            if effects is not None:
                name += "!{" + ",".join(effects) + "}"
            end: Token | SourceSpan = result.span
            while self._match(TokenType.LEFT_BRACKET) is not None:
                close = self._consume(TokenType.RIGHT_BRACKET, "Expected ']' after array type brackets.")
                name += "[]"
                end = close
            return TypeAnnotation(name=name, token=token, span=SourceSpan.between(token, end))
        if token.token_type not in _TYPE_TOKENS and token.token_type is not TokenType.IDENTIFIER:
            raise self._error(token, message)
        self._advance()
        name = token.lexeme
        end: Token | SourceSpan = token
        if token.token_type is TokenType.IDENTIFIER and self._match(TokenType.DOUBLE_COLON) is not None:
            qualified_part = self._consume(TokenType.IDENTIFIER, "Expected type name after '::'.")
            name += "::" + qualified_part.lexeme
            end = qualified_part
        if self._match(TokenType.LESS) is not None:
            arguments: list[TypeAnnotation] = []
            while True:
                arguments.append(self._parse_type_annotation("Expected generic type argument."))
                if self._match(TokenType.COMMA) is None:
                    break
            close = self._consume(TokenType.GREATER, "Expected '>' after generic type arguments.")
            name += "<" + ",".join(item.name for item in arguments) + ">"
            end = close
        while self._match(TokenType.LEFT_BRACKET) is not None:
            close = self._consume(TokenType.RIGHT_BRACKET, "Expected ']' after array type brackets.")
            name += "[]"
            end = close
        return TypeAnnotation(name=name, token=token, span=SourceSpan.between(token, end))

    def _parse_statement(self) -> Statement:
        if self._check(TokenType.FN):
            raise self._error(
                self._peek(), "Nested function declarations are not allowed."
            )
        if self._check(TokenType.SCOPE):
            return self._parse_task_scope_statement()
        if self._check(TokenType.CANCEL):
            return self._parse_cancel_statement()
        if self._check(TokenType.LET):
            return self._parse_variable_declaration()
        if self._check(TokenType.IF):
            return self._parse_if_statement()
        if self._check(TokenType.WHILE):
            return self._parse_while_statement()
        if self._check(TokenType.FOR):
            return self._parse_for_statement()
        if self._check(TokenType.BREAK):
            return self._parse_break_statement()
        if self._check(TokenType.CONTINUE):
            return self._parse_continue_statement()
        if self._check(TokenType.RETURN):
            return self._parse_return_statement()
        if self._check(TokenType.PRINT):
            return self._parse_print_statement()
        if self._check(TokenType.LEFT_BRACE):
            return self._parse_block()
        if (
            self._check(TokenType.IDENTIFIER)
            and self._peek(1).token_type is TokenType.ASSIGN
        ):
            return self._parse_assignment_statement()
        if self._check(TokenType.IDENTIFIER):
            return self._parse_index_or_expression_statement()
        return self._parse_expression_statement()

    def _parse_task_scope_statement(self) -> TaskScopeStatement:
        keyword = self._consume(TokenType.SCOPE, "Expected 'scope'.")
        body = self._parse_block()
        return TaskScopeStatement(body=body, span=SourceSpan.between(keyword, body.span))

    def _parse_cancel_statement(self) -> CancelStatement:
        keyword = self._consume(TokenType.CANCEL, "Expected 'cancel'.")
        task = self._parse_expression()
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after task cancellation.")
        return CancelStatement(keyword=keyword, task=task, span=SourceSpan.between(keyword, semi))

    def _parse_variable_declaration(self) -> VariableDeclaration:
        let_token = self._consume(TokenType.LET, "Expected 'let'.")
        name_token = self._consume(TokenType.IDENTIFIER, "Expected variable name.")
        type_ann = None
        if self._match(TokenType.COLON) is not None:
            type_ann = self._parse_type_annotation("Expected variable type annotation.")
        self._consume(TokenType.ASSIGN, "Expected '=' after variable name or type.")
        initializer = self._parse_expression()
        semi = self._consume(
            TokenType.SEMICOLON, "Expected ';' after variable declaration."
        )
        return VariableDeclaration(
            name=name_token.lexeme,
            name_token=name_token,
            type_annotation=type_ann,
            initializer=initializer,
            span=SourceSpan.between(let_token, semi),
        )

    def _parse_assignment_statement(self) -> AssignmentStatement:
        name_token = self._consume(TokenType.IDENTIFIER, "Expected variable name.")
        self._consume(TokenType.ASSIGN, "Expected '=' in assignment.")
        value = self._parse_expression()
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after assignment.")
        return AssignmentStatement(
            name=name_token.lexeme,
            name_token=name_token,
            value=value,
            span=SourceSpan.between(name_token, semi),
        )

    def _parse_index_or_expression_statement(self) -> Statement:
        expression = self._parse_expression()
        if self._match(TokenType.ASSIGN) is not None:
            value = self._parse_expression()
            semi = self._consume(TokenType.SEMICOLON, "Expected ';' after assignment.")
            if isinstance(expression, IndexExpression):
                return IndexAssignmentStatement(
                    array=expression.array,
                    index=expression.index,
                    value=value,
                    span=SourceSpan.between(expression.span, semi),
                )
            if isinstance(expression, MemberExpression):
                return MemberAssignmentStatement(
                    object=expression.object,
                    name=expression.name,
                    name_token=expression.name_token,
                    value=value,
                    span=SourceSpan.between(expression.span, semi),
                )
            raise self._error(self._previous(), "Only array elements and struct fields can be assigned through postfix access.")
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after expression.")
        return ExpressionStatement(
            expression=expression,
            span=SourceSpan.between(expression.span, semi),
        )

    @_bounded_nesting
    def _parse_block(self) -> BlockStatement:
        open_brace = self._consume(TokenType.LEFT_BRACE, "Expected '{'.")
        statements: list[Statement] = []

        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            saved_index = self._index
            try:
                statements.append(self._parse_statement())
            except _ParseError:
                self._synchronize()
                # Prevent infinite loop: if recovery didn't advance, force it.
                if self._index == saved_index:
                    self._advance()

        close_brace = self._consume(
            TokenType.RIGHT_BRACE, "Expected '}' after block."
        )
        return BlockStatement(
            statements=tuple(statements),
            span=SourceSpan.between(open_brace, close_brace),
        )

    def _parse_if_statement(self) -> IfStatement:
        if_token = self._consume(TokenType.IF, "Expected 'if'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'if'.")
        condition = self._parse_expression()
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after if condition.")

        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before if body.")
        then_branch = self._parse_block()

        else_branch: BlockStatement | IfStatement | None = None
        if self._match(TokenType.ELSE) is not None:
            if self._check(TokenType.IF):
                else_branch = self._parse_if_statement()
            elif self._check(TokenType.LEFT_BRACE):
                else_branch = self._parse_block()
            else:
                raise self._error(self._peek(), "Expected '{' or 'if' after 'else'.")

        end_span = else_branch.span if else_branch is not None else then_branch.span
        return IfStatement(
            condition=condition,
            then_branch=then_branch,
            else_branch=else_branch,
            span=SourceSpan.between(if_token, end_span),
        )

    def _parse_while_statement(self) -> WhileStatement:
        while_token = self._consume(TokenType.WHILE, "Expected 'while'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'while'.")
        condition = self._parse_expression()
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after while condition.")
        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before while body.")
        body = self._parse_block()
        return WhileStatement(
            condition=condition,
            body=body,
            span=SourceSpan.between(while_token, body.span),
        )

    def _parse_for_statement(self) -> ForStatement:
        keyword = self._consume(TokenType.FOR, "Expected 'for'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'for'.")

        if self._check(TokenType.IDENTIFIER) and self._peek(1).token_type is TokenType.IN:
            return self._parse_for_each_statement(keyword)

        initializer: Statement | None = None
        if self._check(TokenType.SEMICOLON):
            self._advance()
        elif self._check(TokenType.LET):
            initializer = self._parse_variable_declaration()
        else:
            initializer = self._parse_for_clause(consume_semicolon=True)

        condition: Expression | None = None
        if not self._check(TokenType.SEMICOLON):
            condition = self._parse_expression()
        self._consume(TokenType.SEMICOLON, "Expected ';' after for-loop condition.")

        increment = (
            None
            if self._check(TokenType.RIGHT_PAREN)
            else self._parse_for_clause(consume_semicolon=False)
        )
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after for-loop clauses.")
        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before for-loop body.")
        body = self._parse_block()
        return ForStatement(
            initializer=initializer,
            condition=condition,
            increment=increment,
            body=body,
            span=SourceSpan.between(keyword, body.span),
        )


    def _parse_for_each_statement(self, keyword: Token) -> ForInStatement:
        """Parse a source-level for-in statement for later type-directed lowering."""
        binding = self._consume(TokenType.IDENTIFIER, "Expected iterator binding name.")
        self._consume(TokenType.IN, "Expected 'in' after iterator binding.")
        iterable = self._parse_expression()
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after iterator expression.")
        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before iterator body.")
        body = self._parse_block()

        occupied = {
            token.lexeme
            for token in self._tokens
            if token.token_type is TokenType.IDENTIFIER
        }
        suffix = keyword.start_offset
        temporary_name = f"__rifai_iterator_{suffix}"
        index_name = f"__rifai_index_{suffix}"
        while temporary_name in occupied or index_name in occupied:
            suffix += 1
            temporary_name = f"__rifai_iterator_{suffix}"
            index_name = f"__rifai_index_{suffix}"

        return ForInStatement(
            name=binding.lexeme,
            name_token=binding,
            iterable=iterable,
            body=body,
            span=SourceSpan.between(keyword, body.span),
            temporary_name=temporary_name,
            index_name=index_name,
        )

    def _parse_for_clause(self, *, consume_semicolon: bool) -> Statement:
        target = self._parse_expression()
        value: Expression | None = None
        if self._match(TokenType.ASSIGN) is not None:
            value = self._parse_expression()

        end: Token | SourceSpan = value.span if value is not None else target.span
        if consume_semicolon:
            end = self._consume(
                TokenType.SEMICOLON,
                "Expected ';' after for-loop initializer.",
            )
        span = SourceSpan.between(target.span, end)

        if value is None:
            return ExpressionStatement(expression=target, span=span)
        if isinstance(target, VariableExpression):
            return AssignmentStatement(
                name=target.name,
                name_token=target.token,
                value=value,
                span=span,
            )
        if isinstance(target, IndexExpression):
            return IndexAssignmentStatement(
                array=target.array,
                index=target.index,
                value=value,
                span=span,
            )
        if isinstance(target, MemberExpression):
            return MemberAssignmentStatement(
                object=target.object,
                name=target.name,
                name_token=target.name_token,
                value=value,
                span=span,
            )
        raise self._error(
            self._previous(),
            "For-loop assignments must target a variable, array element, or struct field.",
        )

    def _parse_break_statement(self) -> BreakStatement:
        keyword = self._consume(TokenType.BREAK, "Expected 'break'.")
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after 'break'.")
        return BreakStatement(keyword=keyword, span=SourceSpan.between(keyword, semi))

    def _parse_continue_statement(self) -> ContinueStatement:
        keyword = self._consume(TokenType.CONTINUE, "Expected 'continue'.")
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after 'continue'.")
        return ContinueStatement(keyword=keyword, span=SourceSpan.between(keyword, semi))

    def _parse_return_statement(self) -> ReturnStatement:
        keyword = self._consume(TokenType.RETURN, "Expected 'return'.")
        value: Expression | None = None
        if not self._check(TokenType.SEMICOLON):
            value = self._parse_expression()
        semi = self._consume(
            TokenType.SEMICOLON, "Expected ';' after return statement."
        )
        return ReturnStatement(
            keyword=keyword,
            value=value,
            span=SourceSpan.between(keyword, semi),
        )

    def _parse_print_statement(self) -> PrintStatement:
        keyword = self._consume(TokenType.PRINT, "Expected 'print'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'print'.")
        expression = self._parse_expression()
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after print argument.")
        semi = self._consume(
            TokenType.SEMICOLON, "Expected ';' after print statement."
        )
        return PrintStatement(
            keyword=keyword,
            expression=expression,
            span=SourceSpan.between(keyword, semi),
        )

    def _parse_expression_statement(self) -> ExpressionStatement:
        expr = self._parse_expression()
        semi = self._consume(TokenType.SEMICOLON, "Expected ';' after expression.")
        return ExpressionStatement(
            expression=expr,
            span=SourceSpan.between(expr.span, semi),
        )

    # --- Expressions (precedence climbing via layered recursive descent) -----

    @_bounded_nesting
    def _parse_expression(self) -> Expression:
        return self._parse_or()

    def _parse_or(self) -> Expression:
        expr = self._parse_and()
        while (op := self._match(TokenType.OR)) is not None:
            right = self._parse_and()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    def _parse_and(self) -> Expression:
        expr = self._parse_equality()
        while (op := self._match(TokenType.AND)) is not None:
            right = self._parse_equality()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    def _parse_equality(self) -> Expression:
        expr = self._parse_comparison()
        while (op := self._match(TokenType.EQUAL_EQUAL, TokenType.BANG_EQUAL)) is not None:
            right = self._parse_comparison()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    def _parse_comparison(self) -> Expression:
        expr = self._parse_term()
        while (
            op := self._match(
                TokenType.LESS,
                TokenType.LESS_EQUAL,
                TokenType.GREATER,
                TokenType.GREATER_EQUAL,
            )
        ) is not None:
            right = self._parse_term()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    def _parse_term(self) -> Expression:
        expr = self._parse_factor()
        while (op := self._match(TokenType.PLUS, TokenType.MINUS)) is not None:
            right = self._parse_factor()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    def _parse_factor(self) -> Expression:
        expr = self._parse_unary()
        while (
            op := self._match(TokenType.STAR, TokenType.SLASH, TokenType.MODULO)
        ) is not None:
            right = self._parse_unary()
            expr = BinaryExpression(
                left=expr,
                operator=op,
                right=right,
                span=SourceSpan.between(expr.span, right.span),
            )
        return expr

    @_bounded_nesting
    def _parse_unary(self) -> Expression:
        if (keyword := self._match(TokenType.ASK)) is not None:
            call = self._parse_unary()
            if not isinstance(call, MethodCallExpression):
                raise self._error(keyword, "The operand of 'ask' must be an actor message call.")
            return ActorAskExpression(call=call, span=SourceSpan.between(keyword, call.span))
        if (keyword := self._match(TokenType.SEND)) is not None:
            call = self._parse_unary()
            if not isinstance(call, MethodCallExpression):
                raise self._error(keyword, "The operand of 'send' must be an actor message call.")
            return ActorSendExpression(call=call, span=SourceSpan.between(keyword, call.span))
        if (keyword := self._match(TokenType.AWAIT)) is not None:
            task = self._parse_unary()
            return AwaitExpression(task=task, span=SourceSpan.between(keyword, task.span))
        if (keyword := self._match(TokenType.SPAWN)) is not None:
            call = self._parse_unary()
            if not isinstance(call, FunctionCallExpression):
                raise self._error(keyword, "The operand of 'spawn' must be a call to a task function.")
            return SpawnExpression(call=call, span=SourceSpan.between(keyword, call.span))
        if (op := self._match(TokenType.MINUS, TokenType.NOT)) is not None:
            operand = self._parse_unary()
            return UnaryExpression(
                operator=op,
                operand=operand,
                span=SourceSpan.between(op, operand.span),
            )
        return self._parse_primary()

    def _parse_primary(self) -> Expression:
        expression: Expression
        if self._check(TokenType.FN):
            expression = self._parse_lambda_expression()
        elif self._check(TokenType.MATCH):
            expression = self._parse_match_expression()
        elif (
            token := self._match(
                TokenType.INTEGER,
                TokenType.FLOAT,
                TokenType.STRING,
                TokenType.TRUE,
                TokenType.FALSE,
            )
        ) is not None:
            assert token.literal is not None
            expression = LiteralExpression(
                value=token.literal,
                token=token,
                span=SourceSpan.from_token(token),
            )
        elif (ident := self._match(TokenType.IDENTIFIER)) is not None:
            qualified_name = ident.lexeme
            end_token = ident
            while self._match(TokenType.DOUBLE_COLON) is not None:
                end_token = self._consume(TokenType.IDENTIFIER, "Expected identifier after '::'.")
                qualified_name += "::" + end_token.lexeme
            expression = VariableExpression(
                name=qualified_name,
                token=ident,
                span=SourceSpan.between(ident, end_token),
            )
        elif (open_paren := self._match(TokenType.LEFT_PAREN)) is not None:
            inner = self._parse_expression()
            close_paren = self._consume(
                TokenType.RIGHT_PAREN, "Expected ')' after expression."
            )
            expression = GroupingExpression(
                expression=inner,
                span=SourceSpan.between(open_paren, close_paren),
            )
        elif (open_bracket := self._match(TokenType.LEFT_BRACKET)) is not None:
            elements: list[Expression] = []
            if not self._check(TokenType.RIGHT_BRACKET):
                while True:
                    elements.append(self._parse_expression())
                    if self._match(TokenType.COMMA) is None:
                        break
            close_bracket = self._consume(
                TokenType.RIGHT_BRACKET, "Expected ']' after array literal."
            )
            expression = ArrayLiteralExpression(
                elements=tuple(elements),
                span=SourceSpan.between(open_bracket, close_bracket),
            )
        else:
            current = self._peek()
            if current.token_type is TokenType.EOF:
                raise self._error(current, "Unexpected end of file; expected expression.")
            raise self._error(current, f"Expected expression, got '{current.lexeme}'.")

        while True:
            if isinstance(expression, VariableExpression) and self._looks_like_type_application_suffix():
                type_arguments = self._parse_type_arguments()
                if self._check(TokenType.LEFT_PAREN):
                    self._advance()
                    arguments, close = self._parse_call_arguments()
                    expression = FunctionCallExpression(
                        callee=expression.name,
                        callee_token=expression.token,
                        arguments=arguments,
                        span=SourceSpan.between(expression.span, close),
                        type_arguments=type_arguments,
                    )
                    continue
                expression = TypeApplicationExpression(
                    name=expression.name,
                    name_token=expression.token,
                    type_arguments=type_arguments,
                    span=SourceSpan.between(expression.span, type_arguments[-1].span),
                )
                continue
            if self._match(TokenType.LEFT_PAREN) is not None:
                arguments, close = self._parse_call_arguments()
                if isinstance(expression, VariableExpression):
                    expression = FunctionCallExpression(
                        callee=expression.name,
                        callee_token=expression.token,
                        arguments=arguments,
                        span=SourceSpan.between(expression.span, close),
                    )
                elif isinstance(expression, MemberExpression):
                    if isinstance(expression.object, TypeApplicationExpression):
                        enum_object = expression.object
                        expression = EnumConstructorExpression(
                            enum_name=enum_object.name,
                            enum_token=enum_object.name_token,
                            variant_name=expression.name,
                            variant_token=expression.name_token,
                            arguments=arguments,
                            span=SourceSpan.between(expression.span, close),
                            type_arguments=enum_object.type_arguments,
                        )
                    elif (
                        isinstance(expression.object, VariableExpression)
                        and expression.object.name in self._enum_names
                    ):
                        enum_object = expression.object
                        expression = EnumConstructorExpression(
                            enum_name=enum_object.name,
                            enum_token=enum_object.token,
                            variant_name=expression.name,
                            variant_token=expression.name_token,
                            arguments=arguments,
                            span=SourceSpan.between(expression.span, close),
                        )
                    else:
                        expression = MethodCallExpression(
                            receiver=expression.object,
                            name=expression.name,
                            name_token=expression.name_token,
                            arguments=arguments,
                            span=SourceSpan.between(expression.span, close),
                        )
                else:
                    raise self._error(self._previous(), "Only functions, methods, and enum variants can be called.")
                continue
            if self._match(TokenType.LEFT_BRACKET) is not None:
                index = self._parse_expression()
                close_bracket = self._consume(
                    TokenType.RIGHT_BRACKET, "Expected ']' after array index."
                )
                expression = IndexExpression(
                    array=expression,
                    index=index,
                    span=SourceSpan.between(expression.span, close_bracket),
                )
                continue
            if self._match(TokenType.DOT) is not None:
                member = self._consume(TokenType.IDENTIFIER, "Expected member name after '.'.")
                expression = MemberExpression(
                    object=expression,
                    name=member.lexeme,
                    name_token=member,
                    span=SourceSpan.between(expression.span, member),
                )
                continue
            if (question := self._match(TokenType.QUESTION)) is not None:
                expression = TryExpression(
                    expression=expression,
                    span=SourceSpan.between(expression.span, question),
                )
                continue
            break
        return expression

    def _parse_call_arguments(self) -> tuple[tuple[Expression, ...], Token]:
        arguments: list[Expression] = []
        if not self._check(TokenType.RIGHT_PAREN):
            while True:
                arguments.append(self._parse_expression())
                if self._match(TokenType.COMMA) is None:
                    break
        close = self._consume(TokenType.RIGHT_PAREN, "Expected ')' after arguments.")
        return tuple(arguments), close

    def _parse_lambda_expression(self) -> LambdaExpression:
        keyword = self._consume(TokenType.FN, "Expected 'fn'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'fn'.")
        params: list[Parameter] = []
        if not self._check(TokenType.RIGHT_PAREN):
            while True:
                name = self._consume(TokenType.IDENTIFIER, "Expected lambda parameter name.")
                self._consume(TokenType.COLON, "Expected ':' after lambda parameter name.")
                annotation = self._parse_type_annotation("Expected lambda parameter type.")
                params.append(Parameter(
                    name=name.lexeme,
                    name_token=name,
                    type_annotation=annotation,
                    span=SourceSpan.between(name, annotation.span),
                ))
                if self._match(TokenType.COMMA) is None:
                    break
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after lambda parameters.")
        self._consume(TokenType.ARROW, "Expected '->' before lambda return type.")
        return_type = self._parse_type_annotation("Expected lambda return type.")
        effect_annotation = self._parse_effect_set()
        if not self._check(TokenType.LEFT_BRACE):
            raise self._error(self._peek(), "Expected '{' before lambda body.")
        body = self._parse_block()
        return LambdaExpression(
            params=tuple(params),
            return_type=return_type,
            body=body,
            span=SourceSpan.between(keyword, body.span),
            effect_annotation=effect_annotation,
        )

    def _parse_match_expression(self) -> MatchExpression:
        keyword = self._consume(TokenType.MATCH, "Expected 'match'.")
        self._consume(TokenType.LEFT_PAREN, "Expected '(' after 'match'.")
        subject = self._parse_expression()
        self._consume(TokenType.RIGHT_PAREN, "Expected ')' after match subject.")
        self._consume(TokenType.LEFT_BRACE, "Expected '{' before match arms.")
        arms: list[MatchArm] = []
        while not self._check(TokenType.RIGHT_BRACE) and not self._is_at_end():
            start = self._peek()
            enum_name: str | None = None
            enum_token: Token | None = None
            variant_name: str | None = None
            variant_token: Token | None = None
            bindings: list[Token] = []
            wildcard = False
            type_arguments: tuple[TypeAnnotation, ...] = ()
            if self._check(TokenType.IDENTIFIER) and self._peek().lexeme == "_":
                self._advance()
                wildcard = True
            else:
                enum_token = self._consume(TokenType.IDENTIFIER, "Expected enum pattern or '_'.")
                enum_name = enum_token.lexeme
                if self._match(TokenType.DOUBLE_COLON) is not None:
                    qualified_part = self._consume(TokenType.IDENTIFIER, "Expected enum name after '::'.")
                    enum_name += "::" + qualified_part.lexeme
                if self._looks_like_type_application_suffix():
                    type_arguments = self._parse_type_arguments()
                self._consume(TokenType.DOT, "Expected '.' in enum variant pattern.")
                variant_token = self._consume(TokenType.IDENTIFIER, "Expected enum variant name.")
                variant_name = variant_token.lexeme
                if self._match(TokenType.LEFT_PAREN) is not None:
                    if not self._check(TokenType.RIGHT_PAREN):
                        while True:
                            bindings.append(self._consume(TokenType.IDENTIFIER, "Expected payload binding name."))
                            if self._match(TokenType.COMMA) is None:
                                break
                    self._consume(TokenType.RIGHT_PAREN, "Expected ')' after enum pattern bindings.")
            guard = None
            if self._match(TokenType.IF) is not None:
                guard = self._parse_expression()
            self._consume(TokenType.FAT_ARROW, "Expected '=>' after match pattern and optional guard.")
            body = self._parse_expression()
            arms.append(MatchArm(
                enum_name=enum_name,
                enum_token=enum_token,
                variant_name=variant_name,
                variant_token=variant_token,
                bindings=tuple(bindings),
                wildcard=wildcard,
                body=body,
                span=SourceSpan.between(start, body.span),
                type_arguments=type_arguments,
                guard=guard,
            ))
            if self._match(TokenType.COMMA) is None:
                break
        close = self._consume(TokenType.RIGHT_BRACE, "Expected '}' after match arms.")
        if not arms:
            raise self._error(close, "A match expression must contain at least one arm.")
        return MatchExpression(subject=subject, arms=tuple(arms), span=SourceSpan.between(keyword, close))

    def _finish_function_call(self, callee: Token) -> FunctionCallExpression:
        arguments, close = self._parse_call_arguments()
        return FunctionCallExpression(
            callee=callee.lexeme,
            callee_token=callee,
            arguments=arguments,
            span=SourceSpan.between(callee, close),
        )
