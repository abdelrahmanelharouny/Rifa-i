"""Compile-time inference and monomorphization for generic Rifa'i functions."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from hashlib import sha256
import re

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.frontend.ast_nodes import (
    ArrayLiteralExpression, AssignmentStatement, BinaryExpression, BlockStatement,
    BreakStatement, ContinueStatement, EnumConstructorExpression, EnumDeclaration,
    Expression, ExpressionStatement, ForStatement, FunctionCallExpression,
    FunctionDeclaration, LambdaExpression, GroupingExpression, IfStatement, ForInStatement, IndexAssignmentStatement,
    IndexExpression, LiteralExpression, MatchExpression, MemberAssignmentStatement,
    MemberExpression, MethodCallExpression, TryExpression, PrintStatement, Program, ReturnStatement, SourceSpan,
    Statement, StructDeclaration, TraitMethodSignature, TypeAnnotation, TypeApplicationExpression, UnaryExpression,
    VariableDeclaration, VariableExpression, WhileStatement, TraitDeclaration,
    TraitImplementation,
    ActorDeclaration, ActorMethodDeclaration, ActorAskExpression, ActorSendExpression,
    ActorStateField, StructField, SpawnExpression,
)
from rifai.frontend.tokens import Token, TokenType
from rifai.frontend.types import type_from_name
from rifai.stdlib import BUILTIN_FUNCTIONS

_INTERNAL_PREFIX = "__rifai_generic_"
_TRAIT_PREFIX = "__rifai_trait_"


@dataclass(frozen=True, slots=True)
class GenericSpecializationResult:
    program: Program
    diagnostics: tuple[Diagnostic, ...]

    @property
    def is_valid(self) -> bool:
        return not self.diagnostics


class GenericSpecializer:
    """Infer type arguments and expand generic functions into ordinary functions.

    Type variables are inferred from function arguments. The existing semantic
    analyzer, typed IR, bytecode verifier, and VM therefore operate only on
    concrete, statically typed function instances.
    """

    def __init__(self) -> None:
        self._diagnostics: list[Diagnostic] = []
        self._functions: dict[str, FunctionDeclaration] = {}
        self._generic_functions: dict[str, FunctionDeclaration] = {}
        self._generic_structs: dict[str, StructDeclaration] = {}
        self._generic_enums: dict[str, EnumDeclaration] = {}
        self._function_returns: dict[str, str] = {}
        self._structs: dict[str, StructDeclaration] = {}
        self._enums: dict[str, EnumDeclaration] = {}
        self._nominal_names: set[str] = set()
        self._specializations: dict[tuple[str, tuple[str, ...]], FunctionDeclaration] = {}
        self._specialization_positions: dict[tuple[str, tuple[str, ...]], int] = {}
        self._specialization_list: list[FunctionDeclaration] = []
        self._specialized_returns: dict[str, str] = {}
        self._reserved_names: set[str] = set()
        self._specialized_type_cache: dict[tuple[str, tuple[str, ...]], str] = {}
        self._specialized_type_positions: dict[tuple[str, tuple[str, ...]], int] = {}
        self._specialized_type_list: list[Statement] = []
        self._specialized_type_names: set[str] = set()
        self._type_descriptors: dict[str, tuple[str, tuple[str, ...], str]] = {}
        self._enum_type_names: set[str] = set()
        self._custom_traits: set[str] = set()
        self._trait_implementations: set[tuple[str, str]] = set()
        self._trait_declarations: dict[str, TraitDeclaration] = {}
        self._method_dispatch: dict[tuple[str, str], str | None] = {}
        self._method_return_types: dict[tuple[str, str], str] = {}
        self._associated_type_bindings: dict[tuple[str, str], dict[str, str]] = {}
        self._trait_method_functions: list[FunctionDeclaration] = []
        self._actors: dict[str, ActorDeclaration] = {}
        self._actor_state_structs: list[StructDeclaration] = []
        self._actor_method_functions: list[FunctionDeclaration] = []
        self._current_return_type: str | None = None

    def specialize(self, program: Program) -> GenericSpecializationResult:
        self.__init__()
        for declaration in program.declarations:
            if isinstance(declaration, FunctionDeclaration):
                if declaration.name in self._functions:
                    previous = self._functions[declaration.name]
                    if declaration.type_parameters or previous.type_parameters:
                        self._error(SourceSpan.from_token(declaration.name_token),
                                    f"Generic function '{declaration.name}' cannot be overloaded.")
                else:
                    self._functions[declaration.name] = declaration
                self._function_returns[declaration.name] = declaration.return_type.name
            elif isinstance(declaration, StructDeclaration):
                self._structs[declaration.name] = declaration
                self._nominal_names.add(declaration.name)
                if declaration.type_parameters:
                    self._generic_structs[declaration.name] = declaration
            elif isinstance(declaration, EnumDeclaration):
                self._enums[declaration.name] = declaration
                self._nominal_names.add(declaration.name)
                self._enum_type_names.add(declaration.name)
                if declaration.type_parameters:
                    self._generic_enums[declaration.name] = declaration
            elif isinstance(declaration, ActorDeclaration):
                if declaration.name in self._actors:
                    self._error(SourceSpan.from_token(declaration.name_token), f"Duplicate actor declaration '{declaration.name}'.")
                self._actors[declaration.name] = declaration
            elif isinstance(declaration, TraitDeclaration):
                if declaration.name in self._custom_traits:
                    self._error(SourceSpan.from_token(declaration.name_token),
                                f"Duplicate trait declaration '{declaration.name}'.")
                self._custom_traits.add(declaration.name)
                self._trait_declarations[declaration.name] = declaration

        self._reserved_names = set(self._functions) | self._nominal_names | self._custom_traits | set(self._actors)
        for trait_name, trait_declaration in self._trait_declarations.items():
            if (
                trait_name in self._functions
                or trait_name in self._nominal_names
                or trait_name == "Sendable"
                or trait_name.startswith(_TRAIT_PREFIX)
                or type_from_name(trait_name) is not None
            ):
                self._error(SourceSpan.from_token(trait_declaration.name_token),
                            f"Trait name '{trait_name}' conflicts with a reserved declaration or built-in constraint.")
            self._validate_trait_declaration(trait_declaration)
        self._register_trait_implementations(program)
        # Actor message contracts depend on the complete Sendable registry.
        # Register every explicit impl before validating message boundaries.
        self._prepare_actors()
        self._reserved_names.update(function.name for function in self._actor_method_functions)

        for declaration in program.declarations:
            if isinstance(declaration, FunctionDeclaration) and declaration.type_parameters:
                self._generic_functions[declaration.name] = declaration
                self._validate_generic_declaration(declaration)
            elif isinstance(declaration, (StructDeclaration, EnumDeclaration)) and declaration.type_parameters:
                self._validate_generic_type_declaration(declaration)

        if self._diagnostics:
            return GenericSpecializationResult(program, tuple(self._diagnostics))

        # Resolve non-generic return types before rewriting bodies so postfix ?
        # works with forward-declared functions returning Result values.
        for declaration in program.declarations:
            if isinstance(declaration, FunctionDeclaration) and not declaration.type_parameters:
                self._function_returns[declaration.name] = self._specialize_type_name(
                    declaration.return_type.name,
                    declaration.return_type.span,
                    {},
                )

        globals_: dict[str, str] = {}
        rewritten: list[Statement] = []
        for declaration in program.declarations:
            if isinstance(declaration, FunctionDeclaration):
                if declaration.type_parameters:
                    continue
                rewritten.append(self._rewrite_function(declaration))
            elif isinstance(declaration, StructDeclaration):
                if declaration.type_parameters:
                    continue
                rewritten.append(self._rewrite_struct_declaration(declaration, {}))
            elif isinstance(declaration, EnumDeclaration):
                if declaration.type_parameters:
                    continue
                rewritten.append(self._rewrite_enum_declaration(declaration, {}))
            elif isinstance(declaration, (TraitDeclaration, TraitImplementation)):
                continue
            elif isinstance(declaration, ActorDeclaration):
                rewritten.append(self._specialize_actor_metadata(declaration))
            else:
                rewritten.append(self._rewrite_statement(declaration, globals_, {}))

        rewritten.extend(self._rewrite_function(method) for method in self._actor_method_functions)
        rewritten.extend(self._rewrite_function(method) for method in self._trait_method_functions)
        rewritten.extend(self._actor_state_structs)

        if self._diagnostics:
            return GenericSpecializationResult(program, tuple(self._diagnostics))
        expanded = replace(
            program,
            declarations=tuple([
                *rewritten,
                *self._specialized_type_list,
                *self._specialization_list,
            ]),
        )
        return GenericSpecializationResult(expanded, ())


    def _prepare_actors(self) -> None:
        """Create private state structs and ordinary VM functions for actor handlers."""
        for actor in self._actors.values():
            if actor.name in self._functions or actor.name in self._nominal_names or actor.name in self._custom_traits:
                self._error(SourceSpan.from_token(actor.name_token), f"Actor name '{actor.name}' conflicts with another declaration.")
                continue
            if not actor.fields:
                self._error(actor.span, f"Actor '{actor.name}' must declare at least one state field.")
            state_type = f"__rifai_actor_state_{actor.name}"
            names: set[str] = set()
            struct_fields: list[StructField] = []
            for field in actor.fields:
                if field.name in names:
                    self._error(SourceSpan.from_token(field.name_token), f"Duplicate actor state field '{field.name}'.")
                    continue
                names.add(field.name)
                if not self._actor_default_matches(field.initializer, field.type_annotation.name):
                    self._error(field.initializer.span, f"Actor state field '{field.name}' requires a matching primitive or primitive-array literal default.")
                if field.type_annotation.name not in {"int", "float", "bool", "string", "int[]", "float[]", "bool[]", "string[]"}:
                    self._error(field.type_annotation.span, f"Actor state field '{field.name}' must use a primitive or primitive-array type in this version.")
                struct_fields.append(StructField(field.name, field.name_token, field.type_annotation, field.span))
                ok, reason = self._sendable_type_details(field.type_annotation.name)
                if not ok:
                    self._error(field.type_annotation.span, f"Actor state field '{field.name}' is not Sendable: {reason}.")
            state_struct = StructDeclaration(
                name=state_type,
                name_token=replace(actor.name_token, lexeme=state_type),
                fields=tuple(struct_fields),
                span=actor.span,
                visibility="private",
            )
            self._actor_state_structs.append(state_struct)
            self._structs[state_type] = state_struct
            self._nominal_names.add(state_type)

            seen_methods: set[str] = set()
            metadata: list[ActorMethodDeclaration] = []
            for method in actor.methods:
                if method.name in seen_methods:
                    self._error(SourceSpan.from_token(method.name_token), f"Actor '{actor.name}' declares message '{method.name}' more than once.")
                    continue
                seen_methods.add(method.name)
                original = method.function
                if original is None:
                    self._error(method.span, f"Actor method '{method.name}' has no function body.")
                    continue
                if original.type_parameters or original.is_task:
                    self._error(original.span, "Actor message handlers cannot be generic or task functions.")
                    continue
                if not original.params or original.params[0].name != "self" or original.params[0].type_annotation.name != "Self":
                    self._error(original.span, f"Actor method '{method.name}' must start with 'self: Self'.")
                    continue
                function_name = f"__rifai_actor_{actor.name}_{method.name}"
                params = list(original.params)
                params[0] = replace(params[0], type_annotation=replace(params[0].type_annotation, name=state_type))
                function = replace(
                    original,
                    name=function_name,
                    name_token=replace(original.name_token, lexeme=function_name),
                    params=tuple(params),
                    visibility="private",
                )
                self._actor_method_functions.append(function)
                self._functions[function_name] = function
                self._function_returns[function_name] = function.return_type.name
                for parameter in function.params[1:]:
                    ok, reason = self._sendable_type_details(parameter.type_annotation.name)
                    if not ok:
                        self._error(parameter.type_annotation.span, f"Actor message parameter '{parameter.name}' is not Sendable: {reason}.")
                if function.return_type.name != "void":
                    ok, reason = self._sendable_type_details(function.return_type.name)
                    if not ok:
                        self._error(function.return_type.span, f"Actor message response is not Sendable: {reason}.")
                metadata.append(ActorMethodDeclaration(
                    name=method.name,
                    name_token=method.name_token,
                    actor_name=actor.name,
                    function_name=function_name,
                    params=tuple(function.params[1:]),
                    return_type=function.return_type,
                    span=function.span,
                    effect_annotation=function.effect_annotation,
                    function=None,
                ))
            self._actors[actor.name] = replace(actor, methods=tuple(metadata), state_type_name=state_type)

    @staticmethod
    def _actor_default_matches(expression: Expression, type_name: str) -> bool:
        primitive = {
            "int": int, "float": float, "bool": bool, "string": str,
        }
        if isinstance(expression, LiteralExpression):
            return type_name in primitive and type(expression.value) is primitive[type_name]
        if isinstance(expression, ArrayLiteralExpression) and type_name.endswith("[]"):
            element = type_name[:-2]
            expected = primitive.get(element)
            return expected is not None and all(
                isinstance(item, LiteralExpression) and type(item.value) is expected
                for item in expression.elements
            )
        return False

    def _specialize_actor_metadata(self, actor: ActorDeclaration) -> ActorDeclaration:
        return self._actors.get(actor.name, actor)

    def _result_type_arguments(self, type_name: str | None) -> tuple[str, str] | None:
        """Return (T, E) for the imported generic Result<T, E> enum instance."""
        if not type_name:
            return None
        descriptor = self._type_descriptors.get(type_name)
        if descriptor is None:
            return None
        owner, arguments, kind = descriptor
        # ModuleResolver gives imported declarations stable internal names such
        # as __m_<digest>__Result, so compare the exported symbol suffix rather
        # than the pre-flattening spelling.
        exported_name = owner.rsplit("__", 1)[-1]
        if exported_name != "Result" or kind != "enum" or len(arguments) != 2:
            return None
        template = self._generic_enums.get(owner)
        if template is None or len(template.type_parameters) != 2:
            return None
        payloads = {
            variant.name: tuple(item.name for item in variant.payload_types)
            for variant in template.variants
        }
        if len(payloads.get("Ok", ())) != 1 or len(payloads.get("Err", ())) != 1:
            return None
        return arguments[0], arguments[1]

    def _canonical_type_name(self, type_name: str) -> str:
        base, arguments, rank = self._parse_type_shape(type_name)
        if rank:
            element_name = base + (("<" + ",".join(arguments) + ">") if arguments else "")
            return self._canonical_type_name(element_name) + "[]" * rank
        descriptor = self._type_descriptors.get(type_name)
        if descriptor is None:
            return type_name
        owner, concrete_arguments, _kind = descriptor
        return owner + "<" + ",".join(concrete_arguments) + ">"

    def _replace_self_types(
        self,
        value: object,
        concrete_type: str,
        associated_types: dict[str, str] | None = None,
    ) -> object:
        """Substitute Self and Self::Associated references in a trait implementation."""
        if isinstance(value, TypeAnnotation):
            associated = associated_types or {}
            specialized = re.sub(
                r"(?<![A-Za-z0-9_])Self::([A-Za-z_][A-Za-z0-9_]*)",
                lambda match: associated.get(match.group(1), match.group(0)),
                value.name,
            )
            specialized = re.sub(
                r"(?<![A-Za-z0-9_])Self(?![A-Za-z0-9_])",
                lambda _match: concrete_type,
                specialized,
            )
            return replace(value, name=specialized)
        if isinstance(value, tuple):
            return tuple(self._replace_self_types(item, concrete_type, associated_types) for item in value)
        if isinstance(value, list):
            return [self._replace_self_types(item, concrete_type, associated_types) for item in value]
        if is_dataclass(value) and not isinstance(value, Token):
            return replace(
                value,
                **{
                    item.name: self._replace_self_types(getattr(value, item.name), concrete_type, associated_types)
                    for item in fields(value)
                },
            )
        return value

    def _validate_trait_declaration(self, trait: TraitDeclaration) -> None:
        """Validate method contracts and associated-type references."""
        associated = set(trait.associated_types)
        if len(associated) != len(trait.associated_types):
            self._error(SourceSpan.from_token(trait.name_token),
                        f"Trait '{trait.name}' declares an associated type more than once.")
        seen: set[str] = set()
        for method in trait.methods:
            annotations = [item.type_annotation for item in method.params]
            annotations.append(method.return_type)
            for annotation in annotations:
                for referenced in re.findall(
                    r"(?<![A-Za-z0-9_])Self::([A-Za-z_][A-Za-z0-9_]*)",
                    annotation.name,
                ):
                    if referenced not in associated:
                        self._error(
                            annotation.span,
                            f"Trait '{trait.name}' references undeclared associated type 'Self::{referenced}'.",
                        )
            if method.name in seen:
                self._error(
                    method.span,
                    f"Trait '{trait.name}' declares method '{method.name}' more than once.",
                )
            seen.add(method.name)
            if (
                not method.params
                or method.params[0].name != "self"
                or method.params[0].type_annotation.name != "Self"
            ):
                self._error(
                    method.span,
                    f"Trait method '{method.name}' must declare its first parameter as 'self: Self'.",
                )
            for parameter in method.params[1:]:
                type_name = parameter.type_annotation.name
                if re.search(r"(?<![A-Za-z0-9_])Self(?![A-Za-z0-9_])", type_name):
                    continue
                if type_name == "void" or not self._is_known_concrete_type(type_name):
                    self._error(
                        parameter.type_annotation.span,
                        f"Trait method '{method.name}' has unknown or invalid parameter type '{type_name}'.",
                    )
            return_name = method.return_type.name
            if (
                return_name != "void"
                and not re.search(r"(?<![A-Za-z0-9_])Self(?![A-Za-z0-9_])", return_name)
                and not self._is_known_concrete_type(return_name)
            ):
                self._error(
                    method.return_type.span,
                    f"Trait method '{method.name}' has unknown return type '{return_name}'.",
                )

    def _register_trait_implementations(self, program: Program) -> None:
        """Validate impl blocks and lower each trait method to a typed static function."""
        for declaration in program.declarations:
            if not isinstance(declaration, TraitImplementation):
                continue
            trait_name = declaration.trait_name
            concrete_type = declaration.type_annotation.name
            trait = self._trait_declarations.get(trait_name)
            if trait_name == "Sendable":
                if not self._is_known_concrete_type(concrete_type) or concrete_type == "void":
                    self._error(
                        declaration.type_annotation.span,
                        f"Sendable implementation target '{concrete_type}' is not a known concrete value type.",
                    )
                    continue
                if declaration.methods or declaration.associated_types:
                    self._error(
                        declaration.span,
                        "Sendable is a built-in marker capability and cannot define methods or associated types.",
                    )
                    continue
                implementation_key = ("Sendable", self._canonical_type_name(concrete_type))
                if implementation_key in self._trait_implementations:
                    self._error(
                        declaration.span,
                        f"Duplicate implementation of trait 'Sendable' for '{concrete_type}'.",
                    )
                    continue
                self._trait_implementations.add(implementation_key)
                continue
            if trait is None:
                self._error(declaration.span, f"Unknown trait '{trait_name}' in implementation.")
                continue
            if not self._is_known_concrete_type(concrete_type) or concrete_type == "void":
                self._error(
                    declaration.type_annotation.span,
                    f"Trait implementation target '{concrete_type}' is not a known concrete type.",
                )
                continue
            implementation_key = (trait_name, concrete_type)
            if implementation_key in self._trait_implementations:
                self._error(
                    declaration.span,
                    f"Duplicate implementation of trait '{trait_name}' for '{concrete_type}'.",
                )
                continue
            self._trait_implementations.add(implementation_key)

            required_associated = set(trait.associated_types)
            supplied_associated: dict[str, str] = {}
            for associated_name, associated_annotation in declaration.associated_types:
                if associated_name not in required_associated:
                    self._error(
                        associated_annotation.span,
                        f"Trait '{trait_name}' does not declare associated type '{associated_name}'.",
                    )
                    continue
                associated_value = associated_annotation.name
                if associated_value == "void" or not self._is_known_concrete_type(associated_value):
                    self._error(
                        associated_annotation.span,
                        f"Associated type '{associated_name}' for '{concrete_type}' must resolve to a known value type, got '{associated_value}'.",
                    )
                    continue
                supplied_associated[associated_name] = associated_value
            for associated_name in sorted(required_associated - supplied_associated.keys()):
                self._error(
                    declaration.span,
                    f"Trait '{trait_name}' requires associated type '{associated_name}' for '{concrete_type}'.",
                )
            canonical_target = self._canonical_type_name(concrete_type)
            self._associated_type_bindings[(trait_name, concrete_type)] = supplied_associated
            self._associated_type_bindings[(trait_name, canonical_target)] = supplied_associated

            signatures: dict[str, TraitMethodSignature] = {
                signature.name: signature for signature in trait.methods
            }

            implementations: dict[str, FunctionDeclaration] = {}
            for method in declaration.methods:
                if method.name in implementations:
                    self._error(method.span, f"Trait implementation defines method '{method.name}' more than once.")
                    continue
                implementations[method.name] = method
                if method.name not in signatures:
                    self._error(method.span, f"Trait '{trait_name}' does not declare method '{method.name}'.")
                if method.type_parameters:
                    self._error(method.span, "Generic trait implementation methods are not supported in this version.")

            for method_name, signature in signatures.items():
                implementation = implementations.get(method_name)
                if implementation is None and signature.body is None:
                    self._error(
                        declaration.span,
                        f"Trait '{trait_name}' requires method '{method_name}' for type '{concrete_type}'.",
                    )
                    continue

                if implementation is not None:
                    method = self._replace_self_types(
                        implementation, concrete_type, supplied_associated
                    )
                    assert isinstance(method, FunctionDeclaration)
                    expected_params = tuple(
                        self._replace_self_types(
                            item.type_annotation, concrete_type, supplied_associated
                        ).name
                        for item in signature.params
                    )
                    actual_params = tuple(item.type_annotation.name for item in method.params)
                    if len(actual_params) != len(expected_params) or actual_params != expected_params:
                        self._error(
                            method.span,
                            f"Method '{method_name}' for '{concrete_type}' must use parameter types ({', '.join(expected_params)}), got ({', '.join(actual_params)}).",
                        )
                    if not method.params or method.params[0].name != "self" or method.params[0].type_annotation.name != concrete_type:
                        self._error(
                            method.span,
                            f"Implementation method '{method_name}' must declare its first parameter as 'self: {concrete_type}'.",
                        )
                    expected_return = self._replace_self_types(
                        signature.return_type, concrete_type, supplied_associated
                    ).name
                    if (
                        signature.effect_annotation is not None
                        and method.effect_annotation is not None
                        and not set(method.effect_annotation).issubset(signature.effect_annotation)
                    ):
                        self._error(
                            method.span,
                            f"Implementation method '{method_name}' declares effects "
                            f"{{{', '.join(method.effect_annotation)}}} outside trait bound "
                            f"{{{', '.join(signature.effect_annotation)}}}.",
                        )
                    if method.return_type.name != expected_return:
                        self._error(
                            method.return_type.span,
                            f"Method '{method_name}' for '{concrete_type}' must return '{expected_return}', got '{method.return_type.name}'.",
                        )
                    body = method.body
                    params = method.params
                    return_type = method.return_type
                    span = method.span
                else:
                    assert signature.body is not None
                    params = tuple(
                        self._replace_self_types(item, concrete_type, supplied_associated)
                        for item in signature.params
                    )
                    return_type = self._replace_self_types(
                        signature.return_type, concrete_type, supplied_associated
                    )
                    body = self._replace_self_types(
                        deepcopy(signature.body), concrete_type, supplied_associated
                    )
                    span = signature.span

                digest = sha256(
                    (trait_name + "\\0" + concrete_type + "\\0" + method_name).encode("utf-8")
                ).hexdigest()[:12]
                generated_name = f"{_TRAIT_PREFIX}{digest}_{method_name}"
                if generated_name in self._functions or generated_name in self._reserved_names:
                    self._error(span, f"Generated trait method name '{generated_name}' conflicts with a declaration.")
                    continue
                implementation_effects = (
                    implementations[method_name].effect_annotation
                    if method_name in implementations else None
                )
                effective_effects = (
                    implementation_effects
                    if implementation_effects is not None
                    else signature.effect_annotation
                )
                generated = FunctionDeclaration(
                    name=generated_name,
                    name_token=replace(signature.name_token, lexeme=generated_name),
                    params=tuple(params),
                    return_type=return_type,
                    body=body,
                    span=span,
                    effect_annotation=effective_effects,
                )
                self._trait_method_functions.append(generated)
                self._functions[generated_name] = generated
                self._function_returns[generated_name] = return_type.name

                canonical_type = self._canonical_type_name(concrete_type)
                dispatch_key = (canonical_type, method_name)
                if dispatch_key in self._method_dispatch:
                    # Keep the receiver type legal; report ambiguity only if a
                    # source expression actually attempts this unqualified call.
                    self._method_dispatch[dispatch_key] = None
                    self._method_return_types.pop(dispatch_key, None)
                else:
                    self._method_dispatch[dispatch_key] = generated_name
                    self._method_return_types[dispatch_key] = return_type.name

        # Validate Sendable implementations only after every marker impl has
        # been registered, so nested aggregate order does not affect safety.
        for declaration in program.declarations:
            if not isinstance(declaration, TraitImplementation) or declaration.trait_name != "Sendable":
                continue
            concrete_type = declaration.type_annotation.name
            is_sendable, reason = self._sendable_type_details(concrete_type)
            if not is_sendable:
                self._error(
                    declaration.type_annotation.span,
                    f"Type '{concrete_type}' cannot implement Sendable: {reason}.",
                )

        # Validate generic target bounds after every impl has been registered so
        # forward trait implementations are independent of declaration order.
        for declaration in program.declarations:
            if not isinstance(declaration, TraitImplementation):
                continue
            target_base, target_arguments, _target_rank = self._parse_type_shape(
                declaration.type_annotation.name
            )
            if not target_arguments:
                continue
            target_template = self._generic_structs.get(target_base) or self._generic_enums.get(target_base)
            if target_template is not None:
                self._check_type_arguments(
                    target_base,
                    target_template.type_parameters,
                    target_template.type_parameter_bounds,
                    target_arguments,
                    declaration.type_annotation.span,
                )

    def _error(self, span: SourceSpan, message: str) -> None:
        self._diagnostics.append(Diagnostic(
            phase=DiagnosticPhase.SEMANTIC, message=message,
            line=span.line, column=span.column,
            start_offset=span.start_offset, end_offset=span.end_offset,
        ))

    _KNOWN_CONSTRAINTS = frozenset({
        "Numeric", "Integral", "Addable", "Comparable", "Ordered",
        "Equatable", "Display", "Printable", "ArrayElement", "Copy", "Sendable",
    })

    @staticmethod
    def _split_top_level_types(text: str) -> tuple[str, ...]:
        parts: list[str] = []
        depth_angle = 0
        depth_square = 0
        depth_paren = 0
        depth_curly = 0
        start = 0
        for index, character in enumerate(text):
            if character == "<":
                depth_angle += 1
            elif character == ">":
                depth_angle -= 1
            elif character == "[":
                depth_square += 1
            elif character == "]":
                depth_square -= 1
            elif character == "(":
                depth_paren += 1
            elif character == ")":
                depth_paren -= 1
            elif character == "{":
                depth_curly += 1
            elif character == "}":
                depth_curly -= 1
            elif character == "," and depth_angle == depth_square == depth_paren == depth_curly == 0:
                parts.append(text[start:index].strip())
                start = index + 1
        if start < len(text):
            parts.append(text[start:].strip())
        return tuple(item for item in parts if item)

    @classmethod
    def _parse_function_signature(
        cls, name: str
    ) -> tuple[tuple[str, ...], str, tuple[str, ...] | None] | None:
        if not isinstance(name, str) or not name.startswith("fn("):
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
        result = name[close + 3:]
        effects: tuple[str, ...] | None = None
        marker = result.find("!{")
        if marker >= 0:
            if not result.endswith("}") or result.find("!{", marker + 2) >= 0:
                return None
            raw_effects = result[marker + 2:-1]
            effects = tuple(raw_effects.split(",")) if raw_effects else ()
            allowed = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
            if effects != tuple(sorted(set(effects))) or set(effects) - allowed:
                return None
            result = result[:marker]
        return cls._split_top_level_types(name[3:close]), result, effects

    @classmethod
    def _parse_type_shape(cls, name: str) -> tuple[str, tuple[str, ...], int]:
        """Return base name, generic arguments, and trailing array rank."""
        rank = 0
        base = name
        while base.endswith("[]"):
            base = base[:-2]
            rank += 1
        opening = base.find("<")
        if opening < 0 or not base.endswith(">"):
            return base, (), rank
        root = base[:opening]
        arguments_text = base[opening + 1:-1]
        return root, cls._split_top_level_types(arguments_text), rank

    def _validate_type_parameters(
        self,
        owner: str,
        tokens: tuple[Token, ...],
        bounds: tuple[tuple[str, ...], ...],
    ) -> None:
        seen: set[str] = set()
        if bounds and len(bounds) != len(tokens):
            self._error(
                SourceSpan.from_token(tokens[0]) if tokens else SourceSpan(1, 1, 0, 0),
                f"Generic declaration '{owner}' has malformed type-parameter constraints.",
            )
        for index, token in enumerate(tokens):
            if token.lexeme in seen:
                self._error(SourceSpan.from_token(token),
                            f"Duplicate generic type parameter '{token.lexeme}' in '{owner}'.")
            seen.add(token.lexeme)
            if type_from_name(token.lexeme) is not None or token.lexeme in self._nominal_names:
                self._error(SourceSpan.from_token(token),
                            f"Generic type parameter '{token.lexeme}' shadows a declared type.")
            constraints = bounds[index] if index < len(bounds) else ()
            if len(set(constraints)) != len(constraints):
                self._error(SourceSpan.from_token(token),
                            f"Duplicate constraint on type parameter '{token.lexeme}'.")
            for constraint in constraints:
                if constraint not in self._KNOWN_CONSTRAINTS and constraint not in self._custom_traits:
                    self._error(SourceSpan.from_token(token),
                                f"Unknown type constraint '{constraint}' on '{token.lexeme}'.")

    def _validate_generic_type_declaration(
        self, declaration: StructDeclaration | EnumDeclaration
    ) -> None:
        if declaration.name.startswith(_INTERNAL_PREFIX):
            self._error(SourceSpan.from_token(declaration.name_token),
                        f"Type names beginning with '{_INTERNAL_PREFIX}' are reserved.")
        self._validate_type_parameters(
            declaration.name, declaration.type_parameters, declaration.type_parameter_bounds
        )

    def _is_known_concrete_type(self, name: str) -> bool:
        if name.startswith('Actor<') and name.endswith('>'):
            return name[6:-1] in self._actors
        base, arguments, rank = self._parse_type_shape(name)
        if rank:
            return self._is_known_concrete_type(base + (("<" + ",".join(arguments) + ">") if arguments else ""))
        if arguments:
            return base in self._generic_structs or base in self._generic_enums
        return (
            type_from_name(base) is not None
            or base in self._nominal_names
            or base in self._specialized_type_names
        )

    def _substitute_type_name(
        self, type_name: str, substitutions: dict[str, str]
    ) -> str:
        """Substitute generic type variables in nested value type names."""
        function = self._parse_function_signature(type_name)
        if function is not None:
            parameters, result, effects = function
            rewritten = tuple(self._substitute_type_name(item, substitutions) for item in parameters)
            rewritten_result = self._substitute_type_name(result, substitutions)
            suffix = "!{" + ",".join(effects) + "}" if effects is not None else ""
            return "fn(" + ",".join(rewritten) + ")->" + rewritten_result + suffix

        base, arguments, rank = self._parse_type_shape(type_name)
        if base in substitutions and not arguments:
            return substitutions[base] + "[]" * rank
        if arguments:
            nested = tuple(self._substitute_type_name(item, substitutions) for item in arguments)
            return base + "<" + ",".join(nested) + ">" + "[]" * rank
        return base + "[]" * rank

    def _sendable_type_details(
        self,
        type_name: str,
        visiting: set[str] | None = None,
    ) -> tuple[bool, str]:
        """Prove that a concrete aggregate is explicitly opted into safe copying."""
        if type_name in {"int", "float", "bool", "string"}:
            return True, "primitive values are transferable by value"
        if type_name.startswith('Actor<') and type_name.endswith('>'):
            return (type_name[6:-1] in self._actors, "actor references are local-system capabilities")

        if not isinstance(type_name, str) or not type_name or type_name == "void":
            return False, "void and unresolved types are not transferable"
        if type_name.startswith("fn("):
            return False, "function and closure values cannot cross actor boundaries"

        base, arguments, rank = self._parse_type_shape(type_name)
        if rank:
            element = base + (("<" + ",".join(arguments) + ">") if arguments else "") + "[]" * (rank - 1)
            return self._sendable_type_details(element, visiting)

        canonical = self._canonical_type_name(type_name)
        if visiting is None:
            visiting = set()
        if canonical in visiting:
            return False, "recursive aggregate layouts are rejected by the transfer policy"

        if ("Sendable", type_name) not in self._trait_implementations and (
            "Sendable", canonical
        ) not in self._trait_implementations:
            return False, "aggregate types require an explicit 'impl Sendable for Type;' declaration"

        descriptor = self._type_descriptors.get(type_name)
        if descriptor is not None:
            owner, concrete_arguments, kind = descriptor
            template = self._structs.get(owner) or self._enums.get(owner)
        elif arguments:
            template = self._generic_structs.get(base) or self._generic_enums.get(base)
            concrete_arguments = arguments
            kind = "struct" if base in self._generic_structs else "enum" if base in self._generic_enums else ""
        else:
            template = self._structs.get(base) or self._enums.get(base)
            concrete_arguments = ()
            kind = "struct" if base in self._structs else "enum" if base in self._enums else ""

        if template is None:
            return False, "only declared structs and enums can opt into aggregate transfer"
        parameters = getattr(template, "type_parameters", ())
        if len(parameters) != len(concrete_arguments):
            return False, "generic aggregate type arguments are incomplete"

        substitutions = {
            token.lexeme: argument
            for token, argument in zip(parameters, concrete_arguments)
        }
        visiting.add(canonical)
        try:
            if kind == "struct":
                for field in template.fields:
                    field_type = self._substitute_type_name(field.type_annotation.name, substitutions)
                    valid, reason = self._sendable_type_details(field_type, visiting)
                    if not valid:
                        return False, (
                            f"field '{field.name}' has non-Sendable type '{field_type}' ({reason})"
                        )
            elif kind == "enum":
                for variant in template.variants:
                    for payload in variant.payload_types:
                        payload_type = self._substitute_type_name(payload.name, substitutions)
                        valid, reason = self._sendable_type_details(payload_type, visiting)
                        if not valid:
                            return False, (
                                f"variant '{variant.name}' contains non-Sendable type "
                                f"'{payload_type}' ({reason})"
                            )
            else:
                return False, "unsupported aggregate kind"
        finally:
            visiting.remove(canonical)
        return True, "all nested fields are transferable"

    def _satisfies_constraint(self, type_name: str, constraint: str) -> bool:
        """Evaluate a built-in static capability against one concrete type."""
        if constraint == "Sendable":
            return self._sendable_type_details(type_name)[0]
        if constraint in self._custom_traits:
            canonical_type = self._canonical_type_name(type_name)
            return (
                (constraint, type_name) in self._trait_implementations
                or (constraint, canonical_type) in self._trait_implementations
            )
        base, arguments, rank = self._parse_type_shape(type_name)
        if rank:
            if constraint in {"Display", "Printable", "ArrayElement"}:
                return True
            return False
        is_enum = base in self._enum_type_names or (
            base in self._type_descriptors and self._type_descriptors[base][2] == "enum"
        )
        is_struct = base in self._structs or (
            base in self._type_descriptors and self._type_descriptors[base][2] == "struct"
        )
        if constraint == "Numeric":
            return type_name in {"int", "float"}
        if constraint == "Integral":
            return type_name == "int"
        if constraint == "Addable":
            return type_name in {"int", "float", "string"}
        if constraint in {"Comparable", "Ordered"}:
            return type_name in {"int", "float"}
        if constraint == "Equatable":
            return type_name in {"int", "float", "bool", "string"} or is_enum
        if constraint in {"Display", "Printable"}:
            return type_name != "void" and self._is_known_concrete_type(type_name)
        if constraint == "ArrayElement":
            return type_name != "void" and self._is_known_concrete_type(type_name)
        if constraint == "Copy":
            return type_name in {"int", "float", "bool", "string"} or is_enum
        return False

    def _check_type_arguments(
        self,
        owner: str,
        tokens: tuple[Token, ...],
        bounds: tuple[tuple[str, ...], ...],
        arguments: tuple[str, ...],
        span: SourceSpan,
    ) -> bool:
        valid = True
        if len(arguments) != len(tokens):
            self._error(
                span,
                f"Generic type '{owner}' expects {len(tokens)} type argument(s), got {len(arguments)}.",
            )
            return False
        for index, argument in enumerate(arguments):
            if not self._is_known_concrete_type(argument) or argument == "void":
                self._error(span,
                            f"'{argument}' is not a valid concrete type argument for '{owner}'.")
                valid = False
                continue
            constraints = bounds[index] if index < len(bounds) else ()
            for constraint in constraints:
                if not self._satisfies_constraint(argument, constraint):
                    self._error(
                        span,
                        f"Type '{argument}' does not satisfy constraint '{constraint}' "
                        f"for parameter '{tokens[index].lexeme}' in '{owner}'.",
                    )
                    valid = False
        return valid

    def _specialize_type_name(
        self,
        name: str,
        span: SourceSpan,
        substitutions: dict[str, str],
    ) -> str:
        """Resolve type variables and create concrete nominal generic instances."""
        function_signature = self._parse_function_signature(name)
        if function_signature is not None:
            parameters, return_type, effects = function_signature
            specialized_parameters = tuple(
                self._specialize_type_name(item, span, substitutions)
                for item in parameters
            )
            specialized_return = self._specialize_type_name(
                return_type, span, substitutions
            )
            suffix = "!{" + ",".join(effects) + "}" if effects is not None else ""
            return "fn(" + ",".join(specialized_parameters) + ")->" + specialized_return + suffix
        base, arguments, rank = self._parse_type_shape(name)
        if not base:
            return name
        if base == "Actor" and len(arguments) == 1:
            actor_name = self._specialize_type_name(arguments[0], span, substitutions)
            if actor_name in self._actors:
                return f"Actor<{actor_name}>" + "[]" * rank
            self._error(span, f"Unknown actor type '{actor_name}'.")
            return name
        if base in substitutions and not arguments:
            return substitutions[base] + "[]" * rank

        if arguments:
            concrete_arguments = tuple(
                self._specialize_type_name(item, span, substitutions)
                for item in arguments
            )
            if base in self._generic_structs or base in self._generic_enums:
                specialized = self._instantiate_generic_nominal(base, concrete_arguments, span)
                return (specialized or base) + "[]" * rank
            self._error(span, f"Type '{base}' is not a generic type and cannot accept type arguments.")
            return name

        if base in self._generic_structs or base in self._generic_enums:
            self._error(span,
                        f"Generic type '{base}' requires {len((self._generic_structs.get(base) or self._generic_enums[base]).type_parameters)} explicit type argument(s).")
            return name
        return base + "[]" * rank

    def _specialize_annotation(
        self,
        annotation: TypeAnnotation | None,
        substitutions: dict[str, str],
    ) -> TypeAnnotation | None:
        if annotation is None:
            return None
        specialized = self._specialize_type_name(annotation.name, annotation.span, substitutions)
        return replace(annotation, name=specialized) if specialized != annotation.name else annotation

    def _instantiate_generic_nominal(
        self,
        owner: str,
        arguments: tuple[str, ...],
        span: SourceSpan,
    ) -> str | None:
        template: StructDeclaration | EnumDeclaration | None = (
            self._generic_structs.get(owner) or self._generic_enums.get(owner)
        )
        if template is None:
            return None
        if not self._check_type_arguments(
            owner,
            template.type_parameters,
            template.type_parameter_bounds,
            arguments,
            span,
        ):
            return None
        key = (owner, arguments)
        cached = self._specialized_type_cache.get(key)
        if cached is not None:
            return cached

        digest = sha256("\0".join((owner, *arguments)).encode("utf-8")).hexdigest()[:10]
        generated_name = f"{_INTERNAL_PREFIX}type_{owner}_{digest}"
        if generated_name in self._reserved_names:
            self._error(span, f"Generated type name '{generated_name}' conflicts with a user declaration.")
            return None

        self._specialized_type_cache[key] = generated_name
        self._specialized_type_positions[key] = len(self._specialized_type_list)
        substitutions = {
            token.lexeme: argument
            for token, argument in zip(template.type_parameters, arguments)
        }
        self._type_descriptors[generated_name] = (
            owner, arguments, "struct" if isinstance(template, StructDeclaration) else "enum"
        )
        self._specialized_type_names.add(generated_name)

        generated_token = replace(template.name_token, lexeme=generated_name)
        if isinstance(template, StructDeclaration):
            placeholder: Statement = replace(
                template,
                name=generated_name,
                name_token=generated_token,
                fields=(),
                type_parameters=(),
                type_parameter_bounds=(),
            )
        else:
            placeholder = replace(
                template,
                name=generated_name,
                name_token=generated_token,
                variants=(),
                type_parameters=(),
                type_parameter_bounds=(),
            )
        self._specialized_type_list.append(placeholder)

        if isinstance(template, StructDeclaration):
            fields = tuple(
                replace(
                    field,
                    type_annotation=self._specialize_annotation(field.type_annotation, substitutions),
                )
                for field in deepcopy(template.fields)
            )
            specialized_decl = replace(placeholder, fields=fields)
            self._structs[generated_name] = specialized_decl
        else:
            variants = tuple(
                replace(
                    variant,
                    payload_types=tuple(
                        self._specialize_annotation(annotation, substitutions)
                        for annotation in variant.payload_types
                    ),
                )
                for variant in deepcopy(template.variants)
            )
            specialized_decl = replace(placeholder, variants=variants)
            self._enums[generated_name] = specialized_decl
            self._enum_type_names.add(generated_name)

        self._specialized_type_list[self._specialized_type_positions[key]] = specialized_decl
        return generated_name

    def _rewrite_struct_declaration(
        self, declaration: StructDeclaration, substitutions: dict[str, str]
    ) -> StructDeclaration:
        return replace(
            declaration,
            fields=tuple(
                replace(field, type_annotation=self._specialize_annotation(field.type_annotation, substitutions))
                for field in declaration.fields
            ),
        )

    def _rewrite_enum_declaration(
        self, declaration: EnumDeclaration, substitutions: dict[str, str]
    ) -> EnumDeclaration:
        return replace(
            declaration,
            variants=tuple(
                replace(
                    variant,
                    payload_types=tuple(
                        self._specialize_annotation(annotation, substitutions)
                        for annotation in variant.payload_types
                    ),
                )
                for variant in declaration.variants
            ),
        )

    def _validate_generic_declaration(self, function: FunctionDeclaration) -> None:
        if function.name.startswith(_INTERNAL_PREFIX):
            self._error(SourceSpan.from_token(function.name_token),
                        f"Function names beginning with '{_INTERNAL_PREFIX}' are reserved.")
        if function.name in BUILTIN_FUNCTIONS or function.name in self._nominal_names:
            self._error(SourceSpan.from_token(function.name_token),
                        f"Generic function name '{function.name}' conflicts with a reserved name.")
        self._validate_type_parameters(
            function.name, function.type_parameters, function.type_parameter_bounds
        )
        names = {item.lexeme for item in function.type_parameters}
        inferable = {
            token.lexeme
            for token in function.type_parameters
            if any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(token.lexeme)}(?![A-Za-z0-9_])",
                             parameter.type_annotation.name)
                   for parameter in function.params)
        }
        for missing in names - inferable:
            token = next(item for item in function.type_parameters if item.lexeme == missing)
            self._error(
                SourceSpan.from_token(token),
                f"Generic type parameter '{missing}' must appear in a parameter type so it can be inferred."
            )

    def _rewrite_function(self, function: FunctionDeclaration) -> FunctionDeclaration:
        params = tuple(
            replace(parameter, type_annotation=self._specialize_annotation(parameter.type_annotation, {}))
            for parameter in function.params
        )
        return_type = self._specialize_annotation(function.return_type, {})
        env = {p.name: p.type_annotation.name for p in params}
        previous_return_type = self._current_return_type
        self._current_return_type = return_type.name
        try:
            body = self._rewrite_block(function.body, env, {})
        finally:
            self._current_return_type = previous_return_type
        self._function_returns[function.name] = return_type.name
        return replace(function, params=params, return_type=return_type, body=body)

    def _rewrite_block(self, block: BlockStatement, env: dict[str, str],
                       substitutions: dict[str, str]) -> BlockStatement:
        local = dict(env)
        statements = tuple(self._rewrite_statement(s, local, substitutions) for s in block.statements)
        return replace(block, statements=statements) if statements != block.statements else block

    @staticmethod
    def _synthetic_token(
        text: str,
        span: SourceSpan,
        token_type: TokenType = TokenType.IDENTIFIER,
        literal: object = None,
    ) -> Token:
        return Token(
            token_type=token_type,
            lexeme=text,
            literal=literal,
            line=span.line,
            column=span.column,
            start_offset=span.start_offset,
            end_offset=span.end_offset,
        )

    def _lower_for_in_statement(
        self,
        statement: ForInStatement,
        env: dict[str, str],
        substitutions: dict[str, str],
    ) -> Statement:
        """Lower arrays and statically implemented Iterator values to ordinary control flow."""
        iterable = self._rewrite_expression(statement.iterable, env, substitutions)
        iterable_type = self._infer_expression_type(iterable, env)
        if iterable_type is None:
            self._error(
                statement.iterable.span,
                "Cannot determine the for-in source type; add an explicit type or use a typed iterator value.",
            )
            return replace(statement, iterable=iterable)

        span = statement.span
        iterable_token = self._synthetic_token(statement.temporary_name, span)
        iterable_ref = VariableExpression(
            name=statement.temporary_name,
            token=iterable_token,
            span=span,
        )
        iterable_type_token = self._synthetic_token(iterable_type, span)
        iterable_annotation = TypeAnnotation(
            name=iterable_type,
            token=iterable_type_token,
            span=span,
        )
        iterable_declaration = VariableDeclaration(
            name=statement.temporary_name,
            name_token=iterable_token,
            type_annotation=iterable_annotation,
            initializer=iterable,
            span=span,
        )

        if iterable_type.endswith("[]"):
            element_type = iterable_type[:-2]
            index_token = self._synthetic_token(statement.index_name, span)
            zero_token = self._synthetic_token("0", span, TokenType.INTEGER, 0)
            one_token = self._synthetic_token("1", span, TokenType.INTEGER, 1)
            zero = LiteralExpression(value=0, token=zero_token, span=span)
            one = LiteralExpression(value=1, token=one_token, span=span)
            index_ref = VariableExpression(
                name=statement.index_name,
                token=index_token,
                span=span,
            )
            len_token = self._synthetic_token("len", span)
            length = FunctionCallExpression(
                callee="len",
                callee_token=len_token,
                arguments=(iterable_ref,),
                span=span,
            )
            less_token = self._synthetic_token("<", span, TokenType.LESS)
            condition = BinaryExpression(
                left=index_ref,
                operator=less_token,
                right=length,
                span=span,
            )
            plus_token = self._synthetic_token("+", span, TokenType.PLUS)
            increment = AssignmentStatement(
                name=statement.index_name,
                name_token=index_token,
                value=BinaryExpression(
                    left=index_ref,
                    operator=plus_token,
                    right=one,
                    span=span,
                ),
                span=span,
            )
            item_value = IndexExpression(
                array=iterable_ref,
                index=index_ref,
                span=span,
            )
            binding_type_token = self._synthetic_token(element_type, span)
            binding_declaration = VariableDeclaration(
                name=statement.name,
                name_token=statement.name_token,
                type_annotation=TypeAnnotation(
                    name=element_type,
                    token=binding_type_token,
                    span=span,
                ),
                initializer=item_value,
                span=statement.body.span,
            )
            loop_body = BlockStatement(
                statements=(binding_declaration, *statement.body.statements),
                span=statement.body.span,
            )
            index_declaration = VariableDeclaration(
                name=statement.index_name,
                name_token=index_token,
                type_annotation=TypeAnnotation(
                    name="int",
                    token=self._synthetic_token("int", span, TokenType.TYPE_INT),
                    span=span,
                ),
                initializer=zero,
                span=span,
            )
            loop = ForStatement(
                initializer=index_declaration,
                condition=condition,
                increment=increment,
                body=loop_body,
                span=span,
            )
            lowered: Statement = BlockStatement(
                statements=(iterable_declaration, loop),
                span=span,
            )
            return self._rewrite_statement(lowered, dict(env), substitutions)

        iterator_traits = [
            name for name in self._trait_declarations
            if name == "Iterator" or name.endswith("__Iterator") or name.endswith("::Iterator")
        ]
        if len(iterator_traits) != 1:
            message = (
                "for-in requires an array or a value implementing 'Iterator'; "
                "import '@std/iter' to use the standard iterator protocol."
                if not iterator_traits
                else "for-in requires exactly one visible 'Iterator' trait; multiple declarations are ambiguous."
            )
            self._error(span, message)
            return replace(statement, iterable=iterable)

        iterator_trait = iterator_traits[0]
        trait = self._trait_declarations[iterator_trait]
        if "Item" not in trait.associated_types:
            self._error(
                trait.span,
                "The 'Iterator' trait must declare the associated type 'Item'.",
            )
            return replace(statement, iterable=iterable)
        signatures = {item.name: item for item in trait.methods}
        has_next_signature = signatures.get("has_next")
        next_signature = signatures.get("next")
        if (
            has_next_signature is None
            or len(has_next_signature.params) != 1
            or has_next_signature.return_type.name != "bool"
            or next_signature is None
            or len(next_signature.params) != 1
            or next_signature.return_type.name != "Self::Item"
        ):
            self._error(
                trait.span,
                "The 'Iterator' trait must declare 'has_next(self: Self) -> bool' and 'next(self: Self) -> Self::Item'.",
            )
            return replace(statement, iterable=iterable)

        canonical_type = self._canonical_type_name(iterable_type)
        implemented = (
            (iterator_trait, iterable_type) in self._trait_implementations
            or (iterator_trait, canonical_type) in self._trait_implementations
        )
        if not implemented:
            self._error(
                statement.iterable.span,
                f"for-in requires an array or a value implementing "
                f"'{iterator_trait.rsplit('__', 1)[-1]}'; got '{iterable_type}'.",
            )
            return replace(statement, iterable=iterable)
        associated = (
            self._associated_type_bindings.get((iterator_trait, iterable_type))
            or self._associated_type_bindings.get((iterator_trait, canonical_type))
            or {}
        )
        item_type = associated.get("Item")
        if item_type is None:
            self._error(
                statement.iterable.span,
                f"Iterator implementation for '{iterable_type}' has no concrete 'Item' type.",
            )
            return replace(statement, iterable=iterable)

        has_next_token = self._synthetic_token("has_next", span)
        has_next = MethodCallExpression(
            receiver=iterable_ref,
            name="has_next",
            name_token=has_next_token,
            arguments=(),
            span=span,
        )
        next_token = self._synthetic_token("next", span)
        next_value = MethodCallExpression(
            receiver=iterable_ref,
            name="next",
            name_token=next_token,
            arguments=(),
            span=span,
        )
        item_token = self._synthetic_token(item_type, span)
        item_declaration = VariableDeclaration(
            name=statement.name,
            name_token=statement.name_token,
            type_annotation=TypeAnnotation(
                name=item_type,
                token=item_token,
                span=span,
            ),
            initializer=next_value,
            span=statement.body.span,
        )
        loop_body = BlockStatement(
            statements=(item_declaration, *statement.body.statements),
            span=statement.body.span,
        )
        loop = WhileStatement(
            condition=has_next,
            body=loop_body,
            span=span,
        )
        lowered = BlockStatement(
            statements=(iterable_declaration, loop),
            span=span,
        )
        return self._rewrite_statement(lowered, dict(env), substitutions)

    def _rewrite_statement(self, stmt: Statement, env: dict[str, str],
                           substitutions: dict[str, str]) -> Statement:
        if isinstance(stmt, ForInStatement):
            return self._lower_for_in_statement(stmt, env, substitutions)
        if isinstance(stmt, VariableDeclaration):
            init = self._rewrite_expression(stmt.initializer, env, substitutions)
            annotation = self._specialize_annotation(stmt.type_annotation, substitutions)
            inferred = annotation.name if annotation else self._infer_expression_type(init, env)
            if inferred is not None:
                env[stmt.name] = inferred
            return replace(stmt, initializer=init, type_annotation=annotation) if (
                init is not stmt.initializer or annotation is not stmt.type_annotation
            ) else stmt
        if isinstance(stmt, AssignmentStatement):
            value = self._rewrite_expression(stmt.value, env, substitutions)
            return replace(stmt, value=value) if value is not stmt.value else stmt
        if isinstance(stmt, IndexAssignmentStatement):
            array = self._rewrite_expression(stmt.array, env, substitutions)
            index = self._rewrite_expression(stmt.index, env, substitutions)
            value = self._rewrite_expression(stmt.value, env, substitutions)
            return replace(stmt, array=array, index=index, value=value) if (
                (array, index, value) != (stmt.array, stmt.index, stmt.value)
            ) else stmt
        if isinstance(stmt, MemberAssignmentStatement):
            obj = self._rewrite_expression(stmt.object, env, substitutions)
            value = self._rewrite_expression(stmt.value, env, substitutions)
            return replace(stmt, object=obj, value=value) if (obj, value) != (stmt.object, stmt.value) else stmt
        if isinstance(stmt, BlockStatement):
            return self._rewrite_block(stmt, env, substitutions)
        if isinstance(stmt, IfStatement):
            condition = self._rewrite_expression(stmt.condition, env, substitutions)
            then = self._rewrite_block(stmt.then_branch, env, substitutions)
            other = stmt.else_branch
            if isinstance(other, BlockStatement):
                other = self._rewrite_block(other, env, substitutions)
            elif isinstance(other, IfStatement):
                other = self._rewrite_statement(other, dict(env), substitutions)
            return replace(stmt, condition=condition, then_branch=then, else_branch=other) if (
                (condition, then, other) != (stmt.condition, stmt.then_branch, stmt.else_branch)
            ) else stmt
        if isinstance(stmt, WhileStatement):
            condition = self._rewrite_expression(stmt.condition, env, substitutions)
            body = self._rewrite_block(stmt.body, env, substitutions)
            return replace(stmt, condition=condition, body=body) if (
                (condition, body) != (stmt.condition, stmt.body)
            ) else stmt
        if isinstance(stmt, ForStatement):
            local = dict(env)
            init = self._rewrite_statement(stmt.initializer, local, substitutions) if stmt.initializer else None
            condition = self._rewrite_expression(stmt.condition, local, substitutions) if stmt.condition else None
            increment = self._rewrite_statement(stmt.increment, local, substitutions) if stmt.increment else None
            body = self._rewrite_block(stmt.body, local, substitutions)
            values = (init, condition, increment, body)
            old = (stmt.initializer, stmt.condition, stmt.increment, stmt.body)
            return replace(stmt, initializer=init, condition=condition, increment=increment, body=body) if values != old else stmt
        if isinstance(stmt, ReturnStatement) and stmt.value is not None:
            value = self._rewrite_expression(stmt.value, env, substitutions)
            return replace(stmt, value=value) if value is not stmt.value else stmt
        if isinstance(stmt, PrintStatement):
            value = self._rewrite_expression(stmt.expression, env, substitutions)
            return replace(stmt, expression=value) if value is not stmt.expression else stmt
        if isinstance(stmt, ExpressionStatement):
            value = self._rewrite_expression(stmt.expression, env, substitutions)
            return replace(stmt, expression=value) if value is not stmt.expression else stmt
        if isinstance(stmt, (BreakStatement, ContinueStatement)):
            return stmt
        return stmt

    def _unify_type_pattern(
        self,
        pattern: str,
        actual: str,
        typevars: set[str],
        substitutions: dict[str, str],
        span: SourceSpan,
        owner: str,
    ) -> bool:
        """Unify one generic type expression with its inferred concrete type."""
        pattern_signature = self._parse_function_signature(pattern)
        actual_signature = self._parse_function_signature(actual)
        if pattern_signature is not None and actual_signature is not None:
            pattern_parameters, pattern_return, pattern_effects = pattern_signature
            actual_parameters, actual_return, actual_effects = actual_signature
            if (
                pattern_effects is not None
                and actual_effects is not None
                and not set(actual_effects).issubset(pattern_effects)
            ):
                self._error(
                    span,
                    f"Callback effect row {{{', '.join(actual_effects)}}} exceeds "
                    f"the generic constraint {{{', '.join(pattern_effects)}}} in '{owner}'.",
                )
                return False
            if len(pattern_parameters) != len(actual_parameters):
                return True
            valid = True
            for expected, found in zip(pattern_parameters, actual_parameters):
                valid = self._unify_type_pattern(
                    expected, found, typevars, substitutions, span, owner
                ) and valid
            valid = self._unify_type_pattern(
                pattern_return, actual_return, typevars, substitutions, span, owner
            ) and valid
            return valid

        pbase, pargs, prank = self._parse_type_shape(pattern)
        abase, aargs, arank = self._parse_type_shape(actual)

        if pbase in typevars and not pargs:
            if arank < prank:
                self._error(span,
                            f"Generic parameter '{pattern}' in '{owner}' requires a compatible array type, got '{actual}'.")
                return False
            inferred = actual[:len(actual) - 2 * prank] if prank else actual
            previous = substitutions.get(pbase)
            if previous is not None and previous != inferred:
                self._error(span,
                            f"Conflicting inferences for '{pbase}' in '{owner}': '{previous}' and '{inferred}'.")
                return False
            substitutions[pbase] = inferred
            return True

        if prank != arank:
            return True  # The ordinary semantic checker reports non-generic type mismatches.

        if pbase in self._generic_structs or pbase in self._generic_enums:
            descriptor = self._type_descriptors.get(abase)
            if descriptor is not None:
                actual_owner, actual_arguments, _kind = descriptor
            else:
                # A non-generic function value can expose its declared generic
                # nominal return type before that nominal instance has been
                # materialized. Unify its source-level arguments directly.
                actual_owner, actual_arguments, _actual_rank = self._parse_type_shape(actual)
            if actual_owner != pbase or len(pargs) != len(actual_arguments):
                return True
            for left, right in zip(pargs, actual_arguments):
                self._unify_type_pattern(left, right, typevars, substitutions, span, owner)
            return True

        if pargs:
            if abase == pbase and len(pargs) == len(aargs):
                for left, right in zip(pargs, aargs):
                    self._unify_type_pattern(left, right, typevars, substitutions, span, owner)
                return True
            return True

        expected = self._specialize_type_name(pattern, span, substitutions)
        return expected == actual

    def _infer_generic_type_arguments(
        self,
        owner: str,
        tokens: tuple[Token, ...],
        bounds: tuple[tuple[str, ...], ...],
        type_patterns: tuple[str, ...],
        arguments: tuple[Expression, ...],
        env: dict[str, str],
        explicit: tuple[TypeAnnotation, ...],
        span: SourceSpan,
    ) -> tuple[str, ...] | None:
        if explicit and len(explicit) != len(tokens):
            self._error(
                span,
                f"Generic declaration '{owner}' expects {len(tokens)} explicit type argument(s), got {len(explicit)}.",
            )
            return None
        substitutions: dict[str, str] = {}
        if explicit:
            for token, annotation in zip(tokens, explicit):
                substitutions[token.lexeme] = self._specialize_type_name(
                    annotation.name, annotation.span, {}
                )

        typevars = {item.lexeme for item in tokens}
        for index, (pattern, argument) in enumerate(zip(type_patterns, arguments)):
            actual = self._infer_expression_type(argument, env)
            if actual is None:
                if any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(item)}(?![A-Za-z0-9_])", pattern)
                       for item in typevars - substitutions.keys()):
                    variable = next(
                        item for item in tokens
                        if item.lexeme not in substitutions
                        and re.search(rf"(?<![A-Za-z0-9_]){re.escape(item.lexeme)}(?![A-Za-z0-9_])", pattern)
                    )
                    self._error(
                        argument.span,
                        f"Cannot infer generic type parameter '{variable.lexeme}' for '{owner}' "
                        f"from argument {index + 1}; use a value with a concrete type or provide explicit type arguments.",
                    )
                continue
            self._unify_type_pattern(pattern, actual, typevars, substitutions, argument.span, owner)

        missing = typevars - substitutions.keys()
        if missing:
            token = next(item for item in tokens if item.lexeme == sorted(missing)[0])
            self._error(
                span,
                f"Cannot infer generic type parameter '{token.lexeme}' for '{owner}'. "
                "Provide explicit type arguments when inference is ambiguous.",
            )
            return None
        concrete = tuple(substitutions[item.lexeme] for item in tokens)
        if not self._check_type_arguments(owner, tokens, bounds, concrete, span):
            return None
        return concrete

    def _rewrite_expression(
        self,
        expr: Expression,
        env: dict[str, str],
        substitutions: dict[str, str],
    ) -> Expression:
        if isinstance(expr, (ActorAskExpression, ActorSendExpression)):
            call = expr.call
            receiver = self._rewrite_expression(call.receiver, env, substitutions)
            arguments = tuple(self._rewrite_expression(item, env, substitutions) for item in call.arguments)
            rewritten_call = replace(call, receiver=receiver, arguments=arguments)
            return replace(expr, call=rewritten_call) if (receiver, arguments) != (call.receiver, call.arguments) else expr

        if isinstance(expr, TryExpression):
            value = self._rewrite_expression(expr.expression, env, substitutions)
            input_type = self._infer_expression_type(value, env)
            input_arguments = self._result_type_arguments(input_type)
            if input_arguments is None:
                self._error(
                    expr.span,
                    "Postfix '?' requires a value of type Result<T, E>.",
                )
                return replace(expr, expression=value)

            output_type = self._current_return_type
            output_arguments = self._result_type_arguments(output_type)
            input_success, input_error = input_arguments
            if output_arguments is None:
                self._error(
                    expr.span,
                    "Postfix '?' is only valid inside a function returning Result<U, E>.",
                )
                return replace(expr, expression=value)
            _output_success, output_error = output_arguments
            if input_error != output_error:
                self._error(
                    expr.span,
                    f"Cannot propagate Result error type '{input_error}' into return error type '{output_error}'.",
                )
                return replace(expr, expression=value)

            return replace(
                expr,
                expression=value,
                result_type_name=input_type,
                output_result_type_name=output_type,
                success_type_name=input_success,
                error_type_name=input_error,
            )

        if isinstance(expr, MethodCallExpression):
            receiver = self._rewrite_expression(expr.receiver, env, substitutions)
            arguments = tuple(
                self._rewrite_expression(item, env, substitutions)
                for item in expr.arguments
            )

            # Preserve enum construction syntax, including the existing
            # non-generic Enum.Variant(args) form and generic Enum<T>.Variant.
            if isinstance(receiver, TypeApplicationExpression):
                receiver = self._rewrite_expression(receiver, env, substitutions)
            if isinstance(receiver, VariableExpression) and receiver.name in self._enums:
                return EnumConstructorExpression(
                    enum_name=receiver.name,
                    enum_token=receiver.token,
                    variant_name=expr.name,
                    variant_token=expr.name_token,
                    arguments=arguments,
                    span=expr.span,
                )
            if isinstance(receiver, VariableExpression) and receiver.name in self._generic_enums:
                template = self._generic_enums[receiver.name]
                variant = next((item for item in template.variants if item.name == expr.name), None)
                if variant is None:
                    self._error(
                        expr.span,
                        f"Enum '{receiver.name}' has no variant '{expr.name}'.",
                    )
                    return expr
                concrete = self._infer_generic_type_arguments(
                    template.name,
                    template.type_parameters,
                    template.type_parameter_bounds,
                    tuple(item.name for item in variant.payload_types),
                    arguments,
                    env,
                    (),
                    expr.span,
                )
                if concrete is None:
                    return expr
                generated = self._instantiate_generic_nominal(receiver.name, concrete, expr.span)
                if generated is None:
                    return expr
                return EnumConstructorExpression(
                    enum_name=generated,
                    enum_token=replace(receiver.token, lexeme=generated),
                    variant_name=expr.name,
                    variant_token=expr.name_token,
                    arguments=arguments,
                    span=expr.span,
                )

            receiver_type = self._infer_expression_type(receiver, env)
            if receiver_type is None:
                self._error(
                    expr.span,
                    f"Cannot resolve receiver type for method '{expr.name}'.",
                )
                return expr
            canonical_type = self._canonical_type_name(receiver_type)
            dispatch_key = (canonical_type, expr.name)
            if dispatch_key not in self._method_dispatch:
                self._error(
                    expr.span,
                    f"Type '{canonical_type}' has no available trait method '{expr.name}'.",
                )
                return expr
            target = self._method_dispatch[dispatch_key]
            if target is None:
                self._error(
                    expr.span,
                    f"Ambiguous method '{expr.name}' for type '{canonical_type}'; multiple implemented traits provide this name.",
                )
                return expr
            return FunctionCallExpression(
                callee=target,
                callee_token=replace(expr.name_token, lexeme=target),
                arguments=(receiver, *arguments),
                span=expr.span,
            )

        if isinstance(expr, FunctionCallExpression):
            args = tuple(self._rewrite_expression(a, env, substitutions) for a in expr.arguments)
            rewritten = replace(expr, arguments=args) if args != expr.arguments else expr

            explicit_type_arguments = tuple(
                self._specialize_annotation(annotation, substitutions)
                for annotation in expr.type_arguments
            )
            struct_template = self._generic_structs.get(expr.callee)
            if struct_template is not None:
                patterns = tuple(item.type_annotation.name for item in struct_template.fields)
                concrete = self._infer_generic_type_arguments(
                    struct_template.name,
                    struct_template.type_parameters,
                    struct_template.type_parameter_bounds,
                    patterns,
                    args,
                    env,
                    explicit_type_arguments,
                    expr.span,
                )
                if concrete is None:
                    return rewritten
                generated = self._instantiate_generic_nominal(expr.callee, concrete, expr.span)
                if generated is None:
                    return rewritten
                return replace(
                    rewritten,
                    callee=generated,
                    callee_token=replace(expr.callee_token, lexeme=generated),
                    type_arguments=(),
                )
            template = self._generic_functions.get(expr.callee)
            if template is not None:
                name = self._specialize_call(template, args, env, explicit_type_arguments, expr.span)
                if name is None:
                    return rewritten
                return replace(
                    rewritten,
                    callee=name,
                    callee_token=replace(expr.callee_token, lexeme=name),
                    type_arguments=(),
                )
            if expr.type_arguments:
                self._error(expr.span,
                            f"Function or type '{expr.callee}' does not accept explicit type arguments.")
            return rewritten

        if isinstance(expr, LambdaExpression):
            params = tuple(
                replace(
                    parameter,
                    type_annotation=self._specialize_annotation(
                        parameter.type_annotation, substitutions
                    ),
                )
                for parameter in expr.params
            )
            local_env = dict(env)
            local_env.update({
                parameter.name: parameter.type_annotation.name
                for parameter in params
            })
            return_type = self._specialize_annotation(
                expr.return_type, substitutions
            )
            previous_return_type = self._current_return_type
            self._current_return_type = return_type.name
            try:
                body = self._rewrite_block(expr.body, local_env, substitutions)
            finally:
                self._current_return_type = previous_return_type
            return replace(
                expr,
                params=params,
                return_type=return_type,
                body=body,
            )

        if isinstance(expr, TypeApplicationExpression):
            type_text = expr.name + "<" + ",".join(item.name for item in expr.type_arguments) + ">"
            specialized = self._specialize_type_name(type_text, expr.span, substitutions)
            token = replace(expr.name_token, lexeme=specialized)
            return VariableExpression(name=specialized, token=token, span=expr.span)

        if isinstance(expr, UnaryExpression):
            value = self._rewrite_expression(expr.operand, env, substitutions)
            return replace(expr, operand=value) if value is not expr.operand else expr
        if isinstance(expr, BinaryExpression):
            left = self._rewrite_expression(expr.left, env, substitutions)
            right = self._rewrite_expression(expr.right, env, substitutions)
            return replace(expr, left=left, right=right) if (left, right) != (expr.left, expr.right) else expr
        if isinstance(expr, GroupingExpression):
            value = self._rewrite_expression(expr.expression, env, substitutions)
            return replace(expr, expression=value) if value is not expr.expression else expr
        if isinstance(expr, ArrayLiteralExpression):
            items = tuple(self._rewrite_expression(x, env, substitutions) for x in expr.elements)
            return replace(expr, elements=items) if items != expr.elements else expr
        if isinstance(expr, IndexExpression):
            array = self._rewrite_expression(expr.array, env, substitutions)
            index = self._rewrite_expression(expr.index, env, substitutions)
            return replace(expr, array=array, index=index) if (array, index) != (expr.array, expr.index) else expr
        if isinstance(expr, MemberExpression):
            obj = self._rewrite_expression(expr.object, env, substitutions)
            if isinstance(obj, VariableExpression) and obj.name in self._generic_enums:
                self._error(expr.span,
                            f"Generic enum variant '{obj.name}.{expr.name}' requires explicit type arguments, e.g. {obj.name}<int>.{expr.name}.")
            return replace(expr, object=obj) if obj is not expr.object else expr
        if isinstance(expr, EnumConstructorExpression):
            args = tuple(self._rewrite_expression(a, env, substitutions) for a in expr.arguments)
            explicit_enum_arguments = tuple(
                self._specialize_annotation(annotation, substitutions)
                for annotation in expr.type_arguments
            )
            template = self._generic_enums.get(expr.enum_name)
            if template is not None:
                variant = next((item for item in template.variants if item.name == expr.variant_name), None)
                if variant is None:
                    return replace(expr, arguments=args) if args != expr.arguments else expr
                patterns = tuple(item.name for item in variant.payload_types)
                concrete = self._infer_generic_type_arguments(
                    template.name,
                    template.type_parameters,
                    template.type_parameter_bounds,
                    patterns,
                    args,
                    env,
                    explicit_enum_arguments,
                    expr.span,
                )
                if concrete is None:
                    return replace(expr, arguments=args) if args != expr.arguments else expr
                generated = self._instantiate_generic_nominal(expr.enum_name, concrete, expr.span)
                if generated is None:
                    return replace(expr, arguments=args) if args != expr.arguments else expr
                return replace(
                    expr,
                    enum_name=generated,
                    enum_token=replace(expr.enum_token, lexeme=generated),
                    arguments=args,
                    type_arguments=(),
                )
            if expr.type_arguments:
                self._error(expr.span,
                            f"Enum '{expr.enum_name}' is not generic and cannot accept type arguments.")
            return replace(expr, arguments=args) if args != expr.arguments else expr

        if isinstance(expr, MatchExpression):
            subject = self._rewrite_expression(expr.subject, env, substitutions)
            subject_type = self._infer_expression_type(subject, env)
            subject_descriptor = self._type_descriptors.get(subject_type) if subject_type else None
            enum_owner = subject_type
            enum_args: tuple[str, ...] = ()
            if subject_descriptor is not None and subject_descriptor[2] == "enum":
                enum_owner, enum_args, _ = subject_descriptor
            enum_decl = self._enums.get(subject_type) if subject_type else None
            arms = []
            for arm in expr.arms:
                local = dict(env)
                rewritten_arm = arm
                if not arm.wildcard:
                    pattern_enum = arm.enum_name or ""
                    if pattern_enum in self._generic_enums:
                        if arm.type_arguments:
                            concrete = tuple(
                                self._specialize_type_name(item.name, item.span, substitutions)
                                for item in arm.type_arguments
                            )
                        elif subject_descriptor is not None and subject_descriptor[0] == pattern_enum:
                            concrete = enum_args
                        else:
                            self._error(
                                arm.span,
                                f"Pattern for generic enum '{pattern_enum}' must specify type arguments "
                                "or match the concrete enum type of its subject.",
                            )
                            concrete = ()
                        if concrete:
                            generated = self._instantiate_generic_nominal(pattern_enum, concrete, arm.span)
                            if generated is not None:
                                rewritten_arm = replace(arm, enum_name=generated, type_arguments=())
                    elif arm.type_arguments:
                        self._error(arm.span, f"Enum '{pattern_enum}' is not generic and cannot accept type arguments.")
                selected_enum = self._enums.get(rewritten_arm.enum_name or "")
                if selected_enum is not None and not rewritten_arm.wildcard:
                    variant = next((v for v in selected_enum.variants if v.name == rewritten_arm.variant_name), None)
                    if variant is not None:
                        for token, annotation in zip(rewritten_arm.bindings, variant.payload_types):
                            local[token.lexeme] = annotation.name
                body = self._rewrite_expression(arm.body, local, substitutions)
                arms.append(replace(rewritten_arm, body=body) if body is not rewritten_arm.body else rewritten_arm)
            arms = tuple(arms)
            return replace(expr, subject=subject, arms=arms) if (subject, arms) != (expr.subject, expr.arms) else expr
        return expr

    def _specialize_call(
        self,
        template: FunctionDeclaration,
        args: tuple[Expression, ...],
        env: dict[str, str],
        explicit_type_arguments: tuple[TypeAnnotation, ...] = (),
        call_span: SourceSpan | None = None,
    ) -> str | None:
        span = call_span or template.span
        if len(args) != len(template.params):
            self._error(span,
                        f"Generic function '{template.name}' expects {len(template.params)} argument(s), got {len(args)}.")
            return None
        patterns = tuple(item.type_annotation.name for item in template.params)
        concrete = self._infer_generic_type_arguments(
            template.name,
            template.type_parameters,
            template.type_parameter_bounds,
            patterns,
            args,
            env,
            explicit_type_arguments,
            span,
        )
        if concrete is None:
            return None
        key = (template.name, concrete)
        cached = self._specializations.get(key)
        if cached is not None:
            return cached.name
        digest = sha256("\0".join(concrete).encode("utf-8")).hexdigest()[:10]
        name = f"{_INTERNAL_PREFIX}{template.name}_{digest}"
        if name in self._reserved_names:
            self._error(span,
                        f"Generated specialization name '{name}' conflicts with a user declaration.")
            return None

        substitutions = {
            token.lexeme: value
            for token, value in zip(template.type_parameters, concrete)
        }
        params = tuple(
            replace(parameter, type_annotation=self._specialize_annotation(parameter.type_annotation, substitutions))
            for parameter in template.params
        )
        return_type = self._specialize_annotation(template.return_type, substitutions)
        placeholder = replace(
            template,
            name=name,
            name_token=replace(template.name_token, lexeme=name),
            params=params,
            return_type=return_type,
            body=replace(template.body, statements=()),
            type_parameters=(),
            type_parameter_bounds=(),
        )
        self._specializations[key] = placeholder
        self._specialization_positions[key] = len(self._specialization_list)
        self._specialization_list.append(placeholder)
        self._specialized_returns[name] = return_type.name

        local_env = {parameter.name: parameter.type_annotation.name for parameter in params}
        previous_return_type = self._current_return_type
        self._current_return_type = return_type.name
        try:
            body = self._rewrite_block(deepcopy(template.body), local_env, substitutions)
        finally:
            self._current_return_type = previous_return_type
        specialized = replace(placeholder, body=body)
        self._specializations[key] = specialized
        self._specialization_list[self._specialization_positions[key]] = specialized
        return name

    def _substitute_type_name(self, name: str, substitutions: dict[str, str]) -> str:
        return self._specialize_type_name(name, SourceSpan(1, 1, 0, 0), substitutions)

    def _substitute_annotation(self, annotation: TypeAnnotation | None,
                               substitutions: dict[str, str]) -> TypeAnnotation | None:
        return self._specialize_annotation(annotation, substitutions)

    def _infer_expression_type(self, expr: Expression, env: dict[str, str]) -> str | None:
        if isinstance(expr, SpawnExpression):
            if expr.call.callee in self._actors:
                return f"Actor<{expr.call.callee}>"
            function = self._functions.get(expr.call.callee)
            return f"Task<{function.return_type.name}>" if function is not None and function.is_task else None
        if isinstance(expr, ActorAskExpression):
            actor_type = self._infer_expression_type(expr.call.receiver, env)
            actor_name = actor_type[6:-1] if actor_type and actor_type.startswith("Actor<") and actor_type.endswith(">") else None
            actor = self._actors.get(actor_name) if actor_name else None
            method = next((item for item in actor.methods if item.name == expr.call.name), None) if actor else None
            return method.return_type.name if method else None
        if isinstance(expr, ActorSendExpression):
            return "void"
        if isinstance(expr, LambdaExpression):
            signature = "fn(" + ",".join(
                item.type_annotation.name for item in expr.params
            ) + ")->" + expr.return_type.name
            if expr.effect_annotation is not None:
                signature += "!{" + ",".join(expr.effect_annotation) + "}"
            return signature
        if isinstance(expr, TryExpression):
            return expr.success_type_name
        if isinstance(expr, LiteralExpression):
            if isinstance(expr.value, bool): return "bool"
            if isinstance(expr.value, int): return "int"
            if isinstance(expr.value, float): return "float"
            if isinstance(expr.value, str): return "string"
        if isinstance(expr, VariableExpression):
            known = env.get(expr.name)
            if known is not None:
                return known
            function = self._functions.get(expr.name)
            if function is not None:
                signature = "fn(" + ",".join(
                    item.type_annotation.name for item in function.params
                ) + ")->" + function.return_type.name
                if function.effect_annotation is not None:
                    signature += "!{" + ",".join(function.effect_annotation) + "}"
                return signature
            return None
        if isinstance(expr, GroupingExpression):
            return self._infer_expression_type(expr.expression, env)
        if isinstance(expr, ArrayLiteralExpression):
            if not expr.elements: return None
            types = [self._infer_expression_type(item, env) for item in expr.elements]
            if any(item is None for item in types) or len(set(types)) != 1: return None
            return types[0] + "[]"
        if isinstance(expr, EnumConstructorExpression):
            return expr.enum_name
        if isinstance(expr, MemberExpression):
            if isinstance(expr.object, VariableExpression) and expr.object.name in self._enums:
                return expr.object.name
            object_type = self._infer_expression_type(expr.object, env)
            declaration = self._structs.get(object_type) if object_type else None
            field = next((x for x in declaration.fields if x.name == expr.name), None) if declaration else None
            return field.type_annotation.name if field else None
        if isinstance(expr, IndexExpression):
            array_type = self._infer_expression_type(expr.array, env)
            return array_type[:-2] if array_type and array_type.endswith("[]") else None
        if isinstance(expr, UnaryExpression):
            return self._infer_expression_type(expr.operand, env)
        if isinstance(expr, BinaryExpression):
            left = self._infer_expression_type(expr.left, env)
            right = self._infer_expression_type(expr.right, env)
            if left is None or left != right: return None
            op = expr.operator.lexeme
            if op in {"==", "!=", "<", ">", "<=", ">=", "and", "or"}: return "bool"
            if op == "/": return "float"
            return left
        if isinstance(expr, MatchExpression):
            return self._infer_expression_type(expr.arms[0].body, env) if expr.arms else None
        if isinstance(expr, MethodCallExpression):
            if isinstance(expr.receiver, VariableExpression) and expr.receiver.name in self._enums:
                return expr.receiver.name
            receiver_type = self._infer_expression_type(expr.receiver, env)
            if receiver_type is None:
                return None
            canonical_type = self._canonical_type_name(receiver_type)
            return self._method_return_types.get((canonical_type, expr.name))
        if isinstance(expr, FunctionCallExpression):
            if expr.callee in self._specialized_returns: return self._specialized_returns[expr.callee]
            if expr.callee in self._structs: return expr.callee
            if expr.callee in self._function_returns: return self._function_returns[expr.callee]
            args = expr.arguments
            if expr.callee == "len": return "int"
            if expr.callee == "push": return "void"
            if expr.callee == "pop" and args:
                array = self._infer_expression_type(args[0], env)
                return array[:-2] if array and array.endswith("[]") else None
            if expr.callee in {"abs", "min", "max"} and args:
                return self._infer_expression_type(args[0], env)
            if expr.callee == "sqrt": return "float"
            if expr.callee in {"round", "to_int"}: return "int"
            if expr.callee == "to_float": return "float"
            if expr.callee in {"to_string", "substring", "read_text"}: return "string"
            if expr.callee in {"contains", "starts_with", "ends_with", "file_exists", "write_text"}: return "bool"
        return None
