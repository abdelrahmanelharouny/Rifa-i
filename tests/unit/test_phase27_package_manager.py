from __future__ import annotations

import io
import json
from pathlib import Path
import tarfile

import pytest

from rifai.compiler import Compiler
from rifai.package_manager import (
    PackageError,
    PackageManager,
    SemanticVersion,
    _extract_archive,
    initialize_project,
    version_satisfies,
)
from rifai.vm.machine import VirtualMachine


def _write_package(
    root: Path,
    name: str,
    version: str,
    source: str,
    *,
    dependencies: dict[str, str] | None = None,
) -> None:
    (root / "src").mkdir(parents=True)
    lines = [
        "[package]",
        f"name = {json.dumps(name)}",
        f"version = {json.dumps(version)}",
        f"description = {json.dumps(name + ' test package')}",
        'entry = "src/lib.rif"',
        "",
        "[dependencies]",
    ]
    for dep_name, constraint in sorted((dependencies or {}).items()):
        lines.append(f"{dep_name} = {json.dumps(constraint)}")
    (root / "rifai.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "src" / "lib.rif").write_text(source, encoding="utf-8")


def _publish(
    root: Path,
    registry: Path,
    name: str,
    version: str,
    source: str,
    *,
    dependencies: dict[str, str] | None = None,
) -> dict:
    _write_package(root, name, version, source, dependencies=dependencies)
    return PackageManager(root, registry=str(registry)).publish()


def test_semver_precedence_and_build_metadata():
    versions = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
    ]
    assert [str(item) for item in sorted(map(SemanticVersion.parse, reversed(versions)))] == versions
    assert str(SemanticVersion.parse("2.1.0+build.17")) == "2.1.0+build.17"
    assert SemanticVersion.parse("2.1.0+build.17") == SemanticVersion.parse("2.1.0+other")
    assert version_satisfies("1.0.0-experimental", "=1.0.0-experimental")
    with pytest.raises(PackageError, match="Invalid wildcard"):
        version_satisfies("1.2.3", "1.*.3")
    with pytest.raises(PackageError, match="leading zeroes"):
        SemanticVersion.parse("1.0.0-rc.01")
    with pytest.raises(PackageError, match="MAJOR.MINOR.PATCH"):
        SemanticVersion.parse("1.2")


@pytest.mark.parametrize(
    ("candidate", "constraint", "expected"),
    [
        ("1.9.9", "^1.2.0", True),
        ("2.0.0", "^1.2.0", False),
        ("0.2.9", "^0.2.0", True),
        ("0.3.0", "^0.2.0", False),
        ("0.0.4", "^0.0.3", False),
        ("1.2.9", "~1.2.0", True),
        ("1.3.0", "~1.2.0", False),
        ("1.8.0", "1.x", True),
        ("2.0.0", "1.x", False),
        ("1.4.0", ">=1.0.0 <2.0.0", True),
        ("2.0.0", ">=1.0.0 <2.0.0", False),
        ("2.4.0", "^1.0.0 || ^2.0.0", True),
        ("1.2.3", "1.2", True),
        ("1.3.0", "1.2", False),
    ],
)
def test_semver_range_constraints(candidate: str, constraint: str, expected: bool):
    assert version_satisfies(candidate, constraint) is expected


def test_initialize_project_creates_manifest_entry_and_gitignore(tmp_path: Path):
    root = tmp_path / "weather-app"
    manifest = initialize_project(root)
    assert manifest.is_file()
    assert (root / "src" / "main.rif").is_file()
    text = manifest.read_text(encoding="utf-8")
    assert 'name = "weather-app"' in text
    assert 'entry = "src/main.rif"' in text
    assert "rifai_packages/" in (root / ".gitignore").read_text(encoding="utf-8")
    with pytest.raises(PackageError, match="already exists"):
        initialize_project(root)


def test_registry_publish_install_lock_verify_and_package_import(tmp_path: Path):
    registry = tmp_path / "registry"
    package_root = tmp_path / "publisher"
    _publish(
        package_root,
        registry,
        "greeting",
        "1.2.0",
        'pub fn greet(name: string) -> string { return "Hello " + name; }\n',
    )

    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer, registry=str(registry))
    installed = manager.add("greeting", "^1.0.0")
    assert [item["name"] for item in installed] == ["greeting"]
    assert manager.verify()
    assert manager.list_packages()[0]["version"] == "1.2.0"

    source_path = consumer / "src" / "main.rif"
    source = (
        'import "@greeting" as greeting;\n'
        "print(greeting::greet(\"Rifa'i\"));\n"
    )
    source_path.write_text(source, encoding="utf-8")
    compiled = Compiler(optimize=False).compile(source, source_name=str(source_path))
    assert compiled.is_success, compiled.diagnostics
    execution = VirtualMachine().execute(compiled.module)
    assert execution.output == ("Hello Rifa'i",)

    index = manager.info("greeting")
    assert index["latest"] == "1.2.0"
    assert manager.search("greeting")[0]["name"] == "greeting"


def test_transitive_dependencies_are_resolved_locked_and_importable(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "base-publisher",
        registry,
        "base",
        "1.5.0",
        "pub fn base_answer() -> int { return 40; }\n",
    )
    _publish(
        tmp_path / "toolkit-publisher",
        registry,
        "toolkit",
        "1.0.0",
        'import "@base" as base;\n'
        "pub fn answer() -> int { return base::base_answer() + 2; }\n",
        dependencies={"base": "^1.0.0"},
    )

    root = tmp_path / "consumer"
    initialize_project(root)
    manager = PackageManager(root, registry=str(registry))
    packages = manager.add("toolkit", "^1.0.0")
    assert [item["name"] for item in packages] == ["base", "toolkit"]
    lock = json.loads((root / "rifai.lock").read_text(encoding="utf-8"))
    assert {item["name"] for item in lock["packages"]} == {"base", "toolkit"}
    assert manager.verify()

    source_path = root / "src" / "main.rif"
    source = 'import "@toolkit" as toolkit;\nprint(toolkit::answer());\n'
    source_path.write_text(source, encoding="utf-8")
    compiled = Compiler(optimize=False).compile(source, source_name=str(source_path))
    assert compiled.is_success, compiled.diagnostics
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_locked_install_restores_modified_files_and_verify_detects_tampering(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "publisher",
        registry,
        "stable-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    root = tmp_path / "consumer"
    initialize_project(root)
    manager = PackageManager(root, registry=str(registry))
    manager.add("stable-lib", "^1.0.0")

    installed_source = root / "rifai_packages" / "stable-lib" / "src" / "lib.rif"
    installed_source.write_text(
        "pub fn answer() -> int { return 0; }\n",
        encoding="utf-8",
    )
    with pytest.raises(PackageError, match="modified"):
        manager.verify()

    manager.install(locked=True)
    assert manager.verify()
    assert "return 42" in installed_source.read_text(encoding="utf-8")


def test_registry_checksum_mismatch_rolls_back_manifest_change(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "publisher",
        registry,
        "checksum-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    index_path = registry / "index" / "checksum-lib.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    index["versions"]["1.0.0"]["sha256"] = "0" * 64
    index_path.write_text(json.dumps(index), encoding="utf-8")

    root = tmp_path / "consumer"
    initialize_project(root)
    manager = PackageManager(root, registry=str(registry))
    with pytest.raises(PackageError, match="Checksum mismatch"):
        manager.add("checksum-lib", "^1.0.0")
    manifest = (root / "rifai.toml").read_text(encoding="utf-8")
    assert "checksum-lib" not in manifest
    assert not (root / "rifai.lock").exists()


def test_package_archive_rejects_path_traversal_and_symlinks(tmp_path: Path):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        payload = b"owned"
        member = tarfile.TarInfo("../escape.txt")
        member.size = len(payload)
        archive.addfile(member, io.BytesIO(payload))
    with pytest.raises(PackageError, match="Unsafe path"):
        _extract_archive(buffer.getvalue(), tmp_path / "extract")

    package_root = tmp_path / "package"
    _write_package(
        package_root,
        "symlink-lib",
        "1.0.0",
        "pub fn answer() -> int { return 1; }\n",
    )
    outside = tmp_path / "outside.rif"
    outside.write_text("private fn hidden() -> int { return 0; }\n", encoding="utf-8")
    try:
        (package_root / "src" / "external.rif").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symbolic links are not available on this runner.")
    from rifai.package_manager import _create_archive

    with pytest.raises(PackageError, match="symlink"):
        _create_archive(package_root)


def test_standard_library_modules_are_importable_from_source(tmp_path: Path):
    source_path = tmp_path / "main.rif"
    source = (
        'import "@std/math" as math;\n'
        'import "@std/strings" as strings;\n'
        "print(math::square_int(6));\n"
        'print(strings::repeat("ab", 2));\n'
    )
    source_path.write_text(source, encoding="utf-8")
    compiled = Compiler(optimize=False).compile(source, source_name=str(source_path))
    assert compiled.is_success, compiled.diagnostics
    assert VirtualMachine().execute(compiled.module).output == ("36", "abab")


def test_cli_exposes_package_manager_commands():
    from rifai.cli import build_parser

    parsed = build_parser().parse_args(["pkg", "--registry", "/tmp/registry", "add", "example", "^1.0.0"])
    assert parsed.command == "pkg"
    assert parsed.pkg_action == "add"
    assert parsed.name == "example"
    assert parsed.version == "^1.0.0"



def test_package_cli_end_to_end_with_local_registry(tmp_path: Path, monkeypatch, capsys):
    from rifai.cli import main

    registry = tmp_path / "registry"
    publisher = tmp_path / "publisher"
    _write_package(
        publisher,
        "cli-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    monkeypatch.chdir(publisher)
    assert main(["pkg", "--registry", str(registry), "publish"]) == 0
    assert "Published cli-lib@1.0.0" in capsys.readouterr().out

    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    source_path = consumer / "src" / "main.rif"
    source = 'import "@cli-lib" as library;\nprint(library::answer());\n'
    source_path.write_text(source, encoding="utf-8")

    assert main([
        "pkg", "--project", str(consumer), "--registry", str(registry),
        "add", "cli-lib", "^1.0.0",
    ]) == 0
    assert "Added cli-lib" in capsys.readouterr().out
    assert main([
        "pkg", "--project", str(consumer), "--registry", str(registry),
        "install", "--locked",
    ]) == 0
    assert "Installed 1 package(s)" in capsys.readouterr().out
    assert main(["run", str(source_path)]) == 0
    assert capsys.readouterr().out.strip() == "42"

    assert main([
        "pkg", "--project", str(consumer), "--registry", str(registry),
        "verify",
    ]) == 0
    assert "Verified 1 installed package(s)" in capsys.readouterr().out


def test_package_archive_is_reproducible(tmp_path: Path):
    from rifai.package_manager import _create_archive

    root = tmp_path / "package"
    _write_package(
        root,
        "stable-archive",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    assert _create_archive(root) == _create_archive(root)



def test_dependency_solver_backtracks_to_compatible_transitive_version(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "runtime",
        registry,
        "runtime",
        "1.5.0",
        "pub fn runtime_value() -> int { return 40; }\n",
    )
    _publish(
        tmp_path / "engine-v2",
        registry,
        "engine",
        "2.0.0",
        "pub fn engine_value() -> int { return 2; }\n",
        dependencies={"runtime": "^2.0.0"},
    )
    _publish(
        tmp_path / "engine-v1",
        registry,
        "engine",
        "1.0.0",
        'import "@runtime" as runtime;\n'
        "pub fn engine_value() -> int { return runtime::runtime_value() + 2; }\n",
        dependencies={"runtime": "^1.0.0"},
    )

    root = tmp_path / "consumer"
    initialize_project(root)
    manager = PackageManager(root, registry=str(registry))
    resolved = manager.add("engine", "*")
    versions = {item["name"]: item["version"] for item in resolved}
    assert versions == {"engine": "1.0.0", "runtime": "1.5.0"}


def test_update_refreshes_lock_and_remove_cleans_transitive_install(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "demo-v1",
        registry,
        "demo-lib",
        "1.0.0",
        "pub fn answer() -> int { return 1; }\n",
    )
    root = tmp_path / "consumer"
    initialize_project(root)
    manager = PackageManager(root, registry=str(registry))
    assert manager.add("demo-lib", "^1.0.0")[0]["version"] == "1.0.0"

    _publish(
        tmp_path / "demo-v1-1",
        registry,
        "demo-lib",
        "1.1.0",
        "pub fn answer() -> int { return 2; }\n",
    )
    # A normal install honors the existing lock, while update refreshes it.
    assert manager.install()[0]["version"] == "1.0.0"
    assert manager.update()[0]["version"] == "1.1.0"
    assert manager.remove("demo-lib") == []
    assert manager.list_packages() == []
    assert manager.verify() == []
    assert not (root / "rifai_packages" / "demo-lib").exists()


def test_pkg_new_cli_scaffolds_project_directory(tmp_path: Path, monkeypatch):
    from rifai.cli import main

    monkeypatch.chdir(tmp_path)
    assert main(["pkg", "new", "fresh-app"]) == 0
    assert (tmp_path / "fresh-app" / "rifai.toml").is_file()
    assert (tmp_path / "fresh-app" / "src" / "main.rif").is_file()
