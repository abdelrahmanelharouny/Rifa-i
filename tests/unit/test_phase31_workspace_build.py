from __future__ import annotations

import json
from pathlib import Path

import pytest

from rifai.bytecode.module import FORMAT_VERSION
from rifai.bytecode.serializer import BytecodeSerializer
from rifai.cli import main
from rifai.package_manager import PackageManager, initialize_project
from rifai.vm.machine import VirtualMachine
from rifai.workspace import Workspace, WorkspaceError, build_package


def _write_package(
    root: Path,
    name: str,
    source: str,
    *,
    entry: str = "src/main.rif",
    dependencies: dict[str, dict[str, str] | str] | None = None,
) -> None:
    (root / "src").mkdir(parents=True, exist_ok=True)
    lines = [
        "[package]",
        f"name = {json.dumps(name)}",
        'version = "0.1.0"',
        f"entry = {json.dumps(entry)}",
        "",
        "[dependencies]",
    ]
    for dep_name, value in sorted((dependencies or {}).items()):
        if isinstance(value, dict):
            lines.append(f'{dep_name} = {{ path = {json.dumps(value["path"])} }}')
        else:
            lines.append(f"{dep_name} = {json.dumps(value)}")
    (root / "rifai.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / entry).parent.mkdir(parents=True, exist_ok=True)
    (root / entry).write_text(source, encoding="utf-8")


def _workspace(root: Path) -> tuple[Path, Path, Path]:
    initialize_project(root, "sample-workspace")
    manifest = (root / "rifai.toml").read_text(encoding="utf-8")
    (root / "rifai.toml").write_text(
        manifest + '\n[workspace]\nmembers = ["packages/*"]\n',
        encoding="utf-8",
    )
    shared = root / "packages" / "shared-math"
    app = root / "packages" / "workspace-app"
    _write_package(
        shared,
        "shared-math",
        "pub fn double(value: int) -> int { return value * 2; }\n",
        entry="src/lib.rif",
    )
    _write_package(
        app,
        "workspace-app",
        'import "@shared-math" as math;\nprint(math::double(21));\n',
        dependencies={"shared-math": {"path": "../shared-math"}},
    )
    return root, shared, app


def test_workspace_build_order_is_deterministic_and_dependency_first(tmp_path: Path):
    root, shared, app = _workspace(tmp_path / "workspace")
    workspace = Workspace(root)

    first = workspace.build_order()
    second = workspace.build_order()

    assert first == second
    assert first.index("shared-math") < first.index("workspace-app")
    assert set(first) == {"sample-workspace", "shared-math", "workspace-app"}


def test_workspace_build_compiles_every_member_and_runs_bytecode(tmp_path: Path):
    root, shared, app = _workspace(tmp_path / "workspace")
    workspace = Workspace(root)

    built = workspace.build()

    assert [item["name"] for item in built] == list(workspace.build_order())
    assert all(item["artifact"].is_file() for item in built)
    app_artifact = app / "build" / "rifai" / "workspace-app.rbc"
    module = BytecodeSerializer.read(app_artifact)
    assert module.format_version == FORMAT_VERSION == 9
    assert VirtualMachine().execute(module).output == ("42",)
    assert (shared / "build" / "rifai" / "shared-math.rbc").is_file()
    assert (root / "build" / "rifai" / "sample-workspace.rbc").is_file()


def test_single_package_build_command_creates_verified_bytecode(tmp_path: Path, capsys):
    root = tmp_path / "standalone"
    initialize_project(root, "standalone")
    manager = PackageManager(root)
    manager.install()

    assert main(["pkg", "--project", str(root), "build", "--locked"]) == 0
    output = capsys.readouterr().out
    assert "Built standalone@0.1.0" in output

    artifact = root / "build" / "rifai" / "standalone.rbc"
    module = BytecodeSerializer.read(artifact)
    assert VirtualMachine().execute(module).output == ("Hello from Rifa'i!",)


def test_workspace_build_reports_missing_entry_without_creating_artifact(tmp_path: Path):
    root = tmp_path / "bad-workspace"
    _write_package(
        root,
        "bad-workspace",
        'print("unused");\n',
        entry="src/missing.rif",
    )
    (root / "src" / "missing.rif").unlink()
    (root / "rifai.toml").write_text(
        (root / "rifai.toml").read_text(encoding="utf-8")
        + '\n[workspace]\nmembers = []\n',
        encoding="utf-8",
    )

    with pytest.raises(WorkspaceError, match="entry does not exist"):
        build_package(root)
    assert not (root / "build" / "rifai" / "bad-workspace.rbc").exists()


def test_workspace_build_rejects_dependency_cycles(tmp_path: Path):
    root, shared, app = _workspace(tmp_path / "workspace")
    manifest = (shared / "rifai.toml").read_text(encoding="utf-8")
    (shared / "rifai.toml").write_text(
        manifest + '\nworkspace-app = { path = "../workspace-app" }\n',
        encoding="utf-8",
    )

    with pytest.raises(WorkspaceError, match="cycle"):
        Workspace(root).build()
