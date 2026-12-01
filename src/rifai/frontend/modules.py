"""Module graph loading, export filtering, and namespace rewriting for Rifa'i."""

from __future__ import annotations

from dataclasses import fields, is_dataclass, replace
import hashlib
from pathlib import Path
import re
import tomllib
from typing import Callable

from rifai.errors.diagnostics import Diagnostic, DiagnosticPhase
from rifai.frontend.ast_nodes import (
    EnumConstructorExpression,
    EnumDeclaration,
    FunctionCallExpression,
    FunctionDeclaration,
    ImportDeclaration,
    MatchArm,
    Program,
    SourceSpan,
    StructDeclaration,
    TraitDeclaration,
    TraitImplementation,
    TypeAnnotation,
    TypeApplicationExpression,
    VariableDeclaration,
    VariableExpression,
)
from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.frontend.tokens import Token


_TYPE_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z_][A-Za-z0-9_]*)?")


class ModuleResolver:
    """Resolve a bounded source graph and flatten it with deterministic module scopes.

    Legacy unaliased imports remain source-compatible: public symbols are brought
    into the importing module's unqualified namespace. Aliased imports use the
    alias::symbol form and receive isolated, deterministic internal symbol names.
    """

    def __init__(
        self,
        remap_locations: Callable[[object, int, int], object],
        *,
        max_modules: int = 128,
        max_source_chars: int = 5 * 1024 * 1024,
    ) -> None:
        if max_modules < 1 or max_source_chars < 1:
            raise ValueError("Module resolver limits must be positive.")
        self._remap_locations = remap_locations
        self.max_modules = max_modules
        self.max_source_chars = max_source_chars

    @staticmethod
    def _diagnostic(span: SourceSpan, message: str) -> Diagnostic:
        return Diagnostic(
            phase=DiagnosticPhase.PARSER,
            message=message,
            line=span.line,
            column=span.column,
            start_offset=span.start_offset,
            end_offset=span.end_offset,
        )

    @staticmethod
    def _decl_name(declaration: object) -> str | None:
        if isinstance(declaration, (FunctionDeclaration, StructDeclaration, EnumDeclaration, VariableDeclaration, TraitDeclaration)):
            return declaration.name
        return None

    @staticmethod
    def _is_public(declaration: object) -> bool:
        return getattr(declaration, "visibility", "public") != "private"

    @staticmethod
    def _stdlib_root() -> Path:
        return Path(__file__).resolve().parents[1] / "stdlib_modules"

    @staticmethod
    def _project_root(directory: Path) -> Path:
        for candidate in (directory.resolve(), *directory.resolve().parents):
            if (candidate / "rifai.toml").is_file():
                return candidate
        return directory.resolve()

    @classmethod
    def _module_label(cls, path: Path, root_directory: Path) -> str:
        try:
            return path.relative_to(root_directory).as_posix()
        except ValueError:
            try:
                return "@std/" + path.relative_to(cls._stdlib_root()).as_posix()
            except ValueError:
                for candidate in (path.parent, *path.parent.parents):
                    manifest_path = candidate / "rifai.toml"
                    if manifest_path.is_file():
                        try:
                            package = tomllib.loads(manifest_path.read_text(encoding="utf-8")).get("package", {})
                            package_name = package.get("name", candidate.name)
                            return f"@local/{package_name}/" + path.relative_to(candidate).as_posix()
                        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
                            continue
                raise ValueError(f"Resolved module is outside permitted roots: {path}")

    def _resolve_path(
        self,
        import_decl: ImportDeclaration,
        importing_path: Path,
        root_directory: Path,
    ) -> tuple[Path | None, Diagnostic | None]:
        raw_path = import_decl.path.replace("\\", "/")
        allowed_root = root_directory

        if raw_path.startswith("@std/"):
            relative = Path(raw_path[5:])
            if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                return None, self._diagnostic(
                    import_decl.span,
                    "Standard-library imports must use a module path below @std/.",
                )
            allowed_root = self._stdlib_root().resolve()
            base = (allowed_root / relative).resolve()
        elif raw_path.startswith("@"):
            package_spec = raw_path[1:]
            package_name, separator, subpath = package_spec.partition("/")
            if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", package_name):
                return None, self._diagnostic(
                    import_decl.span,
                    f"Invalid package import '{raw_path}'. Expected @package-name or @package-name/module.",
                )
            package_root: Path | None = None
            importer_root = self._project_root(importing_path.parent)
            dependency_spec: object = None
            for manifest_root in (importer_root, root_directory):
                candidate_manifest = manifest_root / "rifai.toml"
                if not candidate_manifest.is_file():
                    continue
                try:
                    candidate_raw = tomllib.loads(candidate_manifest.read_text(encoding="utf-8"))
                    candidate_dependencies = candidate_raw.get("dependencies", {})
                    if isinstance(candidate_dependencies, dict) and package_name in candidate_dependencies:
                        dependency_spec = candidate_dependencies[package_name]
                        break
                except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                    continue
            if isinstance(dependency_spec, dict) and set(dependency_spec) == {"path"} and isinstance(dependency_spec.get("path"), str):
                local_path = Path(dependency_spec["path"])
                if local_path.is_absolute() or re.match(r"^[A-Za-z]:", dependency_spec["path"]) or "\\" in dependency_spec["path"]:
                    return None, self._diagnostic(import_decl.span, f"Local dependency '{package_name}' must use a relative path.")
                package_root = (importer_root / local_path).resolve()
                if not (package_root / "rifai.toml").is_file():
                    return None, self._diagnostic(import_decl.span, f"Local dependency '{package_name}' has no rifai.toml manifest.")
                allowed_root = package_root
            else:
                package_root = (root_directory / "rifai_packages" / package_name).resolve()
                try:
                    package_root.relative_to(root_directory.resolve())
                except ValueError:
                    return None, self._diagnostic(import_decl.span, "Package import escapes the project directory.")
            if not package_root.is_dir():
                return None, self._diagnostic(
                    import_decl.span,
                    f"Package '{package_name}' is not installed. Run 'rifai pkg install'.",
                )
            try:
                package_metadata = tomllib.loads((package_root / "rifai.toml").read_text(encoding="utf-8"))
                if package_metadata.get("package", {}).get("name") != package_name:
                    raise ValueError("package manifest name does not match dependency name")
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError, ValueError) as exc:
                return None, self._diagnostic(import_decl.span, f"Invalid package manifest for '{package_name}': {exc}.")
            if separator:
                relative = Path(subpath)
                if relative.is_absolute() or ".." in relative.parts or not relative.parts:
                    return None, self._diagnostic(
                        import_decl.span,
                        f"Package import '{raw_path}' contains an invalid submodule path.",
                    )
                base = (package_root / relative).resolve()
            else:
                manifest_path = package_root / "rifai.toml"
                try:
                    package_manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
                    package_table = package_manifest.get("package", {})
                    entry = package_table.get("entry", "src/lib.rif")
                    if (
                        not isinstance(entry, str)
                        or not entry
                        or Path(entry).is_absolute()
                        or ".." in Path(entry.replace("\\", "/")).parts
                        or re.match(r"^[A-Za-z]:", entry)
                    ):
                        raise ValueError("invalid package entry path")
                    base = (package_root / Path(entry)).resolve()
                    base.relative_to(package_root)
                except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError, ValueError) as exc:
                    return None, self._diagnostic(
                        import_decl.span,
                        f"Could not read entry point for package '{package_name}': {exc}.",
                    )
        else:
            relative = Path(raw_path)
            if relative.is_absolute() or not raw_path or ".." in relative.parts:
                return None, self._diagnostic(
                    import_decl.span,
                    "Imports must use a relative .rif path without parent-directory segments.",
                )
            if relative.suffix and relative.suffix.lower() != ".rif":
                return None, self._diagnostic(
                    import_decl.span,
                    "Module imports must target a .rif source file or a package directory.",
                )
            base = (importing_path.parent / relative).resolve()

        candidates = (
            [base]
            if base.suffix.lower() == ".rif"
            else [base.with_suffix(".rif"), base / "__init__.rif", base / "mod.rif"]
        )
        candidate = next((item.resolve() for item in candidates if item.is_file()), None)
        if candidate is None:
            return None, self._diagnostic(
                import_decl.span,
                f"Imported source module '{import_decl.path}' does not exist (expected a .rif file or package entry point).",
            )
        try:
            candidate.relative_to(allowed_root.resolve())
        except ValueError:
            return None, self._diagnostic(
                import_decl.span,
                f"Import '{import_decl.path}' escapes its permitted source root.",
            )
        return candidate, None

    def _internal_name(self, path: Path, root_directory: Path, name: str) -> str:
        label = self._module_label(path, root_directory)
        digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:12]
        return f"__m_{digest}__{name}"

    def _rewrite(
        self,
        value: object,
        resolve_name: Callable[[str], str],
    ) -> object:
        if isinstance(value, TypeAnnotation):
            return replace(
                value,
                name=_TYPE_PART.sub(
                    lambda match: (
                        match.group(0)
                        if match.group(0) == "Self" or match.group(0).startswith("Self::")
                        else resolve_name(match.group(0))
                    ),
                    value.name,
                ),
            )
        if isinstance(value, TraitDeclaration):
            return replace(
                value,
                name=resolve_name(value.name),
                methods=tuple(self._rewrite(item, resolve_name) for item in value.methods),
            )
        if isinstance(value, TraitImplementation):
            return replace(
                value,
                trait_name=resolve_name(value.trait_name),
                type_annotation=self._rewrite(value.type_annotation, resolve_name),
                methods=tuple(self._rewrite(item, resolve_name) for item in value.methods),
                associated_types=tuple(
                    (name, self._rewrite(annotation, resolve_name))
                    for name, annotation in value.associated_types
                ),
            )
        if isinstance(value, StructDeclaration):
            return replace(
                value,
                fields=tuple(self._rewrite(item, resolve_name) for item in value.fields),
                type_parameter_bounds=tuple(
                    tuple(resolve_name(bound) for bound in group)
                    for group in value.type_parameter_bounds
                ),
            )
        if isinstance(value, EnumDeclaration):
            return replace(
                value,
                variants=tuple(self._rewrite(item, resolve_name) for item in value.variants),
                type_parameter_bounds=tuple(
                    tuple(resolve_name(bound) for bound in group)
                    for group in value.type_parameter_bounds
                ),
            )
        if isinstance(value, FunctionDeclaration):
            return replace(
                value,
                params=tuple(self._rewrite(item, resolve_name) for item in value.params),
                return_type=self._rewrite(value.return_type, resolve_name),
                body=self._rewrite(value.body, resolve_name),
                type_parameter_bounds=tuple(
                    tuple(resolve_name(bound) for bound in group)
                    for group in value.type_parameter_bounds
                ),
            )
        if isinstance(value, FunctionCallExpression):
            return replace(
                value,
                callee=resolve_name(value.callee),
                arguments=tuple(self._rewrite(item, resolve_name) for item in value.arguments),
                type_arguments=tuple(self._rewrite(item, resolve_name) for item in value.type_arguments),
            )
        if isinstance(value, VariableExpression):
            return replace(value, name=resolve_name(value.name))
        if isinstance(value, TypeApplicationExpression):
            return replace(
                value,
                name=resolve_name(value.name),
                type_arguments=tuple(self._rewrite(item, resolve_name) for item in value.type_arguments),
            )
        if isinstance(value, EnumConstructorExpression):
            return replace(
                value,
                enum_name=resolve_name(value.enum_name),
                arguments=tuple(self._rewrite(item, resolve_name) for item in value.arguments),
                type_arguments=tuple(self._rewrite(item, resolve_name) for item in value.type_arguments),
            )
        if isinstance(value, MatchArm):
            return replace(
                value,
                enum_name=resolve_name(value.enum_name) if value.enum_name is not None else None,
                body=self._rewrite(value.body, resolve_name),
                type_arguments=tuple(self._rewrite(item, resolve_name) for item in value.type_arguments),
            )
        if isinstance(value, tuple):
            return tuple(self._rewrite(item, resolve_name) for item in value)
        if isinstance(value, list):
            return [self._rewrite(item, resolve_name) for item in value]
        if is_dataclass(value) and not isinstance(value, Token):
            return replace(
                value,
                **{
                    item.name: self._rewrite(getattr(value, item.name), resolve_name)
                    for item in fields(value)
                    if item.name not in {"name", "callee", "enum_name"}
                },
            )
        return value

    def expand(
        self,
        program: Program,
        source: str,
        source_name: str | None,
    ) -> tuple[Program, str, tuple[Diagnostic, ...]]:
        root_imports = [
            item for item in program.declarations
            if isinstance(item, ImportDeclaration)
        ]
        if not root_imports:
            return program, source, ()
        if not source_name or source_name.startswith("<"):
            return program, source, (
                self._diagnostic(
                    root_imports[0].span,
                    "Source imports require compiling from a .rif file path.",
                ),
            )

        root_path = Path(source_name).expanduser().resolve()
        root_directory = self._project_root(root_path.parent)
        modules: dict[Path, tuple[str, Program]] = {root_path: (source, program)}
        edges: dict[Path, list[tuple[ImportDeclaration, Path]]] = {}
        visiting: set[Path] = set()
        visited: set[Path] = set()
        ordered: list[Path] = []
        diagnostics: list[Diagnostic] = []
        total_chars = 0

        def visit(path: Path) -> None:
            nonlocal total_chars
            if path in visiting:
                diagnostics.append(Diagnostic(
                    phase=DiagnosticPhase.PARSER,
                    message=f"Import cycle detected at '{path}'.",
                    line=1,
                    column=1,
                ))
                return
            if path in visited:
                return
            if len(visited) + len(visiting) >= self.max_modules:
                diagnostics.append(Diagnostic(
                    phase=DiagnosticPhase.PARSER,
                    message=f"Module graph exceeds the limit ({self.max_modules} source files).",
                    line=1,
                    column=1,
                ))
                return

            module_source, module_program = modules[path]
            total_chars += len(module_source)
            if total_chars > self.max_source_chars:
                diagnostics.append(Diagnostic(
                    phase=DiagnosticPhase.PARSER,
                    message=f"Combined module source exceeds the limit ({self.max_source_chars} characters).",
                    line=1,
                    column=1,
                ))
                return

            visiting.add(path)
            edges[path] = []
            seen_aliases: set[str] = set()
            for declaration in module_program.declarations:
                if not isinstance(declaration, ImportDeclaration):
                    continue
                if declaration.alias is not None:
                    if declaration.alias in seen_aliases:
                        diagnostics.append(self._diagnostic(
                            declaration.span,
                            f"Module alias '{declaration.alias}' is declared more than once in this module.",
                        ))
                        continue
                    seen_aliases.add(declaration.alias)

                dependency, error = self._resolve_path(declaration, path, root_directory)
                if error is not None:
                    diagnostics.append(error)
                    continue
                assert dependency is not None
                if dependency not in modules:
                    try:
                        candidate_size = dependency.stat().st_size
                        if candidate_size > self.max_source_chars or total_chars + candidate_size > self.max_source_chars:
                            diagnostics.append(self._diagnostic(
                                declaration.span,
                                f"Combined module source exceeds the limit ({self.max_source_chars} characters).",
                            ))
                            continue
                        imported_source = dependency.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        diagnostics.append(self._diagnostic(
                            declaration.span,
                            f"Could not read imported module '{dependency}': {exc}.",
                        ))
                        continue
                    imported_lex = Lexer(imported_source).scan_tokens()
                    if imported_lex.has_errors:
                        diagnostics.extend(
                            replace(item, message=f"{dependency}: {item.message}")
                            for item in imported_lex.diagnostics
                        )
                        continue
                    imported_parse = Parser(imported_lex.tokens).parse()
                    if imported_parse.has_errors:
                        diagnostics.extend(
                            replace(item, message=f"{dependency}: {item.message}")
                            for item in imported_parse.diagnostics
                        )
                        continue
                    modules[dependency] = (imported_source, imported_parse.program)
                edges[path].append((declaration, dependency))
                visit(dependency)
            visiting.remove(path)
            visited.add(path)
            ordered.append(path)

        visit(root_path)
        if diagnostics:
            return program, source, tuple(diagnostics)

        local_names: dict[Path, dict[str, str]] = {}
        exports: dict[Path, dict[str, str]] = {}
        for path, (_, module_program) in modules.items():
            names: dict[str, str] = {}
            public_names: dict[str, str] = {}
            for declaration in module_program.declarations:
                name = self._decl_name(declaration)
                if name is None:
                    continue
                internal = (
                    name
                    if path == root_path
                    else self._internal_name(path, root_directory, name)
                )
                names[name] = internal
                if self._is_public(declaration):
                    public_names[name] = internal
            local_names[path] = names
            exports[path] = public_names

        module_bindings: dict[Path, tuple[dict[str, dict[str, str]], dict[str, str], set[str]]] = {}
        for path in ordered:
            aliases: dict[str, dict[str, str]] = {}
            unqualified: dict[str, str] = {}
            ambiguous: set[str] = set()
            for declaration, dependency in edges.get(path, []):
                if declaration.alias is not None:
                    aliases[declaration.alias] = exports[dependency]
                    continue
                for symbol, internal in exports[dependency].items():
                    if symbol in unqualified and unqualified[symbol] != internal:
                        ambiguous.add(symbol)
                    else:
                        unqualified[symbol] = internal
            module_bindings[path] = aliases, unqualified, ambiguous

        flattened: list = []
        composite_parts: list[str] = []
        composite_length = 0
        composite_lines = 0

        for path in ordered:
            module_source, module_program = modules[path]
            relative_label = self._module_label(path, root_directory)
            prefix = f"// module: {relative_label}\n"
            line_offset = composite_lines + prefix.count("\n")
            char_offset = composite_length + len(prefix)
            composite_parts.extend((prefix, module_source))
            if not module_source.endswith("\n"):
                composite_parts.append("\n")
            composite_length += len(prefix) + len(module_source) + (0 if module_source.endswith("\n") else 1)
            composite_lines += prefix.count("\n") + module_source.count("\n") + (0 if module_source.endswith("\n") else 1)

            aliases, unqualified, ambiguous = module_bindings[path]
            own = local_names[path]

            def resolve_name(name: str) -> str:
                if "::" in name:
                    alias, symbol = name.split("::", 1)
                    target = aliases.get(alias)
                    if target is None:
                        return f"__unresolved_module_{alias}__{symbol}"
                    return target.get(symbol, f"__unresolved_export_{alias}__{symbol}")
                if name in own:
                    return own[name]
                if name in ambiguous:
                    return f"__ambiguous_import__{name}"
                return unqualified.get(name, name)

            for declaration in module_program.declarations:
                if isinstance(declaration, ImportDeclaration):
                    continue
                rewritten = self._rewrite(declaration, resolve_name)
                declaration_name = self._decl_name(declaration)
                if declaration_name is not None and isinstance(
                    rewritten,
                    (FunctionDeclaration, StructDeclaration, EnumDeclaration, VariableDeclaration),
                ):
                    rewritten = replace(rewritten, name=own[declaration_name])
                flattened.append(
                    self._remap_locations(rewritten, line_offset, char_offset)
                )

        combined_source = "".join(composite_parts)
        combined_program = replace(
            program,
            declarations=tuple(flattened),
            span=(
                SourceSpan.between(flattened[0].span, flattened[-1].span)
                if flattened
                else program.span
            ),
        )
        return combined_program, combined_source, ()
