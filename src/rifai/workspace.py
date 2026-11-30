"""Workspace discovery and dependency graph validation for Rifa'i."""
from __future__ import annotations
import glob
import re
import tomllib
from pathlib import Path
from typing import Any

class WorkspaceError(ValueError):
    """Invalid workspace layout or dependency graph."""

class Workspace:
    """Discover and validate packages declared by a workspace root."""
    def __init__(self, start: str | Path = ".") -> None:
        requested = Path(start).expanduser().resolve()
        if requested.is_file():
            requested = requested.parent
        self.root = self._find_root(requested)
        self.manifest_path = self.root / "rifai.toml"
        try:
            self.raw = tomllib.loads(self.manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise WorkspaceError(f"Cannot read workspace manifest {self.manifest_path}: {exc}") from exc
        config = self.raw.get("workspace")
        if not isinstance(config, dict):
            raise WorkspaceError(f"{self.manifest_path} has no [workspace] table.")
        members, excludes = config.get("members", []), config.get("exclude", [])
        if not isinstance(members, list) or not all(isinstance(x, str) and x.strip() for x in members):
            raise WorkspaceError("[workspace].members must be an array of relative patterns.")
        if not isinstance(excludes, list) or not all(isinstance(x, str) and x.strip() for x in excludes):
            raise WorkspaceError("[workspace].exclude must be an array of relative patterns.")
        self.members = self._load_members(members, excludes)

    @staticmethod
    def _find_root(start: Path) -> Path:
        for candidate in (start, *start.parents):
            path = candidate / "rifai.toml"
            if not path.is_file():
                continue
            try:
                raw = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise WorkspaceError(f"Cannot read {path}: {exc}") from exc
            if isinstance(raw.get("workspace"), dict):
                return candidate
        raise WorkspaceError("No workspace manifest found. Add [workspace] to rifai.toml.")

    @staticmethod
    def _safe_pattern(pattern: str) -> str:
        normalized = pattern.replace("\\", "/")
        path = Path(normalized)
        if path.is_absolute() or re.match(r"^[A-Za-z]:", normalized) or ".." in path.parts:
            raise WorkspaceError(f"Workspace member pattern must be relative and confined: {pattern!r}.")
        return normalized

    def _load_members(self, patterns: list[str], excludes: list[str]) -> dict[str, dict[str, Any]]:
        excluded = [self._safe_pattern(x) for x in excludes]
        paths: set[Path] = {self.root}
        for pattern in patterns:
            for item in glob.glob(str(self.root / self._safe_pattern(pattern)), recursive=True):
                path = Path(item).resolve()
                try:
                    path.relative_to(self.root)
                except ValueError as exc:
                    raise WorkspaceError(f"Workspace member escapes the root: {item}") from exc
                if not path.is_dir() or not (path / "rifai.toml").is_file():
                    continue
                rel = path.relative_to(self.root).as_posix()
                if any(Path(rel).match(rule) for rule in excluded):
                    continue
                paths.add(path)
        members: dict[str, dict[str, Any]] = {}
        for path in sorted(paths, key=lambda p: p.as_posix()):
            try:
                raw = tomllib.loads((path / "rifai.toml").read_text(encoding="utf-8"))
                package = raw.get("package")
                if not isinstance(package, dict):
                    if path == self.root:
                        continue
                    raise WorkspaceError(f"Workspace member {path} must declare a [package] table.")
                name, version = package.get("name"), package.get("version")
                if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
                    raise WorkspaceError(f"Workspace member {path} has an invalid package name.")
                if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", version):
                    raise WorkspaceError(f"Workspace member {name!r} has an invalid package version.")
                if name in members and members[name]["path"] != path:
                    raise WorkspaceError(f"Duplicate workspace package name {name!r}.")
                members[name] = {"name": name, "version": version, "path": path, "manifest": raw}
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise WorkspaceError(f"Cannot read workspace member {path}: {exc}") from exc
        if not members:
            raise WorkspaceError("Workspace contains no valid members.")
        return members

    def dependency_graph(self) -> dict[str, tuple[str, ...]]:
        by_path = {item["path"].resolve(): name for name, item in self.members.items()}
        graph: dict[str, tuple[str, ...]] = {}
        for name, member in self.members.items():
            dependencies = member["manifest"].get("dependencies", {})
            if not isinstance(dependencies, dict):
                raise WorkspaceError(f"{member['path']}/rifai.toml: [dependencies] must be a table.")
            edges: list[str] = []
            for dependency, spec in dependencies.items():
                if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", dependency):
                    raise WorkspaceError(f"Invalid dependency name {dependency!r} in {name}.")
                if isinstance(spec, str):
                    continue
                if not isinstance(spec, dict) or set(spec) != {"path"} or not isinstance(spec.get("path"), str):
                    raise WorkspaceError(f"Dependency {dependency!r} in {name} must use a SemVer range or path table.")
                raw_path = spec["path"]
                path = Path(raw_path)
                if not raw_path.strip() or path.is_absolute() or re.match(r"^[A-Za-z]:", raw_path) or "\\" in raw_path:
                    raise WorkspaceError(f"Invalid local dependency path {raw_path!r} in {name}.")
                target = (member["path"] / path).resolve()
                try:
                    child = tomllib.loads((target / "rifai.toml").read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                    raise WorkspaceError(f"Cannot load dependency {dependency!r} from {target}: {exc}") from exc
                child_name = child.get("package", {}).get("name")
                if child_name != dependency:
                    raise WorkspaceError(f"Local dependency name mismatch in {name}: expected {dependency!r}, found {child_name!r}.")
                if target in by_path:
                    edges.append(by_path[target])
            graph[name] = tuple(sorted(set(edges)))
        return graph

    def check(self) -> dict[str, tuple[str, ...]]:
        graph = self.dependency_graph()
        visiting: list[str] = []
        visited: set[str] = set()
        def visit(name: str) -> None:
            if name in visiting:
                cycle = visiting[visiting.index(name):] + [name]
                raise WorkspaceError("Workspace dependency cycle: " + " -> ".join(cycle))
            if name in visited:
                return
            visiting.append(name)
            for dependency in graph.get(name, ()):
                visit(dependency)
            visiting.pop()
            visited.add(name)
        for name in sorted(graph):
            visit(name)
        return graph

    def build_order(self) -> tuple[str, ...]:
        """Return a deterministic dependency-first order for workspace packages."""
        graph = self.check()
        ordered: list[str] = []
        visited: set[str] = set()

        def visit(name: str) -> None:
            if name in visited:
                return
            for dependency in graph[name]:
                visit(dependency)
            visited.add(name)
            ordered.append(name)

        for name in sorted(graph):
            visit(name)
        return tuple(ordered)

    def build(
        self,
        *,
        optimize: bool = True,
        locked: bool = False,
        registry: str | None = None,
    ) -> list[dict[str, Any]]:
        """Build every workspace package in dependency-first order."""
        return [
            build_package(
                self.members[name]["path"],
                optimize=optimize,
                locked=locked,
                registry=registry,
            )
            for name in self.build_order()
        ]

    def list_members(self) -> list[dict[str, Any]]:
        return sorted(self.members.values(), key=lambda item: item["name"])


def build_package(
    root: str | Path = ".",
    *,
    optimize: bool = True,
    locked: bool = False,
    registry: str | None = None,
) -> dict[str, Any]:
    """Resolve a package's dependencies and compile its manifest entry to bytecode."""
    from rifai.bytecode.serializer import BytecodeSerializer
    from rifai.compiler import Compiler
    from rifai.package_manager import PackageManager, load_manifest

    try:
        manifest = load_manifest(root)
        package_root = manifest.root.resolve()
        entry_path = (package_root / manifest.entry).resolve()
        try:
            entry_path.relative_to(package_root)
        except ValueError as exc:
            raise WorkspaceError(
                f"Package entry escapes the project root: {manifest.entry!r}."
            ) from exc
        if not entry_path.is_file():
            raise WorkspaceError(
                f"Package entry does not exist or is not a file: {entry_path}."
            )

        PackageManager(package_root, registry).install(locked=locked)
        source = entry_path.read_text(encoding="utf-8")
    except WorkspaceError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise WorkspaceError(f"Cannot prepare package {root}: {exc}") from exc

    compilation = Compiler(optimize=optimize).compile(
        source,
        source_name=str(entry_path),
    )
    if not compilation.is_success or compilation.module is None:
        details = "\\n".join(
            diagnostic.format(str(entry_path))
            for diagnostic in compilation.diagnostics
        )
        raise WorkspaceError(
            f"Compilation failed for {manifest.name}@{manifest.version}."
            + (f"\\n{details}" if details else "")
        )

    artifact = package_root / "build" / "rifai" / f"{manifest.name}.rbc"
    try:
        artifact.parent.mkdir(parents=True, exist_ok=True)
        BytecodeSerializer.write(compilation.module, artifact)
    except (OSError, ValueError) as exc:
        raise WorkspaceError(f"Could not write build artifact {artifact}: {exc}") from exc

    return {
        "name": manifest.name,
        "version": manifest.version,
        "root": package_root,
        "entry": entry_path,
        "artifact": artifact,
        "format_version": compilation.module.format_version,
        "instruction_count": len(compilation.module.main.instructions),
        "function_count": len(compilation.module.functions),
    }
