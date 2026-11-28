from __future__ import annotations

import json
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from rifai.compiler import Compiler
from rifai.package_manager import PackageError, PackageManager, initialize_project
from rifai.registry_server import FilesystemRegistryAdapter, HttpObjectStorageAdapter, RegistryHTTPServer
from rifai.vm.machine import VirtualMachine
from rifai.workspace import Workspace, WorkspaceError


def _write_package(root: Path, name: str, source: str, *, dependencies: dict | None = None) -> None:
    (root / "src").mkdir(parents=True, exist_ok=True)
    lines = [
        "[package]",
        f"name = {json.dumps(name)}",
        'version = "0.1.0"',
        'entry = "src/lib.rif"',
        "",
        "[dependencies]",
    ]
    for dep_name, value in sorted((dependencies or {}).items()):
        if isinstance(value, dict):
            lines.append(f'{dep_name} = {{ path = {json.dumps(value["path"])} }}')
        else:
            lines.append(f"{dep_name} = {json.dumps(value)}")
    (root / "rifai.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "src" / "lib.rif").write_text(source, encoding="utf-8")


def test_local_path_dependency_is_locked_verified_and_compiled_in_place(tmp_path: Path):
    library = tmp_path / "shared-math"
    _write_package(library, "shared-math", "pub fn double(value: int) -> int { return value * 2; }\n")
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer)
    resolved = manager.add("shared-math", {"path": "../shared-math"})
    assert [(item["name"], item["source"]) for item in resolved] == [("shared-math", "path")]
    assert not (consumer / "rifai_packages" / "shared-math").exists()
    lock = json.loads((consumer / "rifai.lock").read_text(encoding="utf-8"))
    assert lock["path_dependencies"][0]["path"] == "../shared-math"
    assert manager.verify()

    source_path = consumer / "src" / "main.rif"
    program = 'import "@shared-math" as math;\nprint(math::double(21));\n'
    source_path.write_text(program, encoding="utf-8")
    compiled = Compiler(optimize=False).compile(program, source_name=str(source_path))
    assert compiled.is_success, compiled.diagnostics
    assert VirtualMachine().execute(compiled.module).output == ("42",)

    (library / "src" / "lib.rif").write_text(
        "pub fn double(value: int) -> int { return value * 3; }\n", encoding="utf-8"
    )
    compiled = Compiler(optimize=False).compile(program, source_name=str(source_path))
    assert compiled.is_success, compiled.diagnostics
    assert VirtualMachine().execute(compiled.module).output == ("63",)
    with pytest.raises(PackageError, match="sources changed"):
        manager.verify()
    manager.update()
    assert manager.verify()


def test_invalid_local_path_add_rolls_back_the_manifest(tmp_path: Path):
    project = tmp_path / "consumer"
    initialize_project(project)
    manager = PackageManager(project)
    original = (project / "rifai.toml").read_text(encoding="utf-8")
    for invalid_path in ("", "/absolute/path", "../missing-package"):
        with pytest.raises(PackageError):
            manager.add("missing-package", {"path": invalid_path})
        assert "missing-package" not in manager.manifest.dependencies
        assert (project / "rifai.toml").read_text(encoding="utf-8") == original


def test_recursive_local_dependencies_and_cycles_are_checked(tmp_path: Path):
    leaf = tmp_path / "leaf"
    _write_package(leaf, "leaf", "pub fn value() -> int { return 40; }\n")
    middle = tmp_path / "middle"
    _write_package(
        middle,
        "middle",
        'import "@leaf" as leaf;\npub fn value() -> int { return leaf::value() + 2; }\n',
        dependencies={"leaf": {"path": "../leaf"}},
    )
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer)
    assert {item["name"] for item in manager.add("middle", {"path": "../middle"})} == {"leaf", "middle"}

    a, b = tmp_path / "cycle-a", tmp_path / "cycle-b"
    _write_package(a, "cycle-a", "pub fn a() -> int { return 1; }\n", dependencies={"cycle-b": {"path": "../cycle-b"}})
    _write_package(b, "cycle-b", "pub fn b() -> int { return 2; }\n", dependencies={"cycle-a": {"path": "../cycle-a"}})
    cycle_consumer = tmp_path / "cycle-consumer"
    initialize_project(cycle_consumer)
    with pytest.raises(PackageError, match="cycle"):
        PackageManager(cycle_consumer).add("cycle-a", {"path": "../cycle-a"})


def test_workspace_members_graph_and_cycle_detection(tmp_path: Path):
    root = tmp_path / "workspace"
    initialize_project(root)
    manifest = (root / "rifai.toml").read_text(encoding="utf-8")
    manifest = manifest.replace("[dependencies]", '[dependencies]\nworkspace-app = { path = "packages/app" }')
    manifest += '\n[workspace]\nmembers = ["packages/*"]\n'
    (root / "rifai.toml").write_text(manifest, encoding="utf-8")
    util = root / "packages" / "util"
    app = root / "packages" / "app"
    _write_package(util, "util", "pub fn value() -> int { return 42; }\n")
    _write_package(app, "workspace-app", "pub fn run() -> int { return 1; }\n",
                   dependencies={"util": {"path": "../util"}})

    workspace = Workspace(root)
    graph = workspace.check()
    assert graph["workspace-app"] == ("util",)
    assert {item["name"] for item in workspace.list_members()} == {"workspace", "util", "workspace-app"}
    app_manifest = (app / "rifai.toml").read_text(encoding="utf-8")
    app_manifest += '\nworkspace = { path = "../.." }\n'
    (app / "rifai.toml").write_text(app_manifest, encoding="utf-8")
    with pytest.raises(WorkspaceError, match="cycle"):
        Workspace(root).check()


def test_reference_registry_server_supports_v1_routes_auth_and_package_client(tmp_path: Path, monkeypatch):
    adapter = FilesystemRegistryAdapter(tmp_path / "registry")
    server = RegistryHTTPServer(("127.0.0.1", 0), adapter, read_token="read-secret", publish_token="publish-secret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/"
    try:
        with urlopen(base + "v1/health", timeout=3) as response:
            assert json.loads(response.read())["protocol"] == "rifai-registry-v1"
        with pytest.raises(HTTPError) as denied:
            urlopen(base + "v1/catalog", timeout=3)
        assert denied.value.code == 401
        request = Request(base + "v1/catalog", headers={"Authorization": "Bearer publish-secret"})
        with urlopen(request, timeout=3) as response:
            assert json.loads(response.read()) == {"packages": [], "schema": 1}

        publisher = tmp_path / "publisher"
        _write_package(publisher, "server-lib", "pub fn answer() -> int { return 42; }\n")
        monkeypatch.setenv("RIFAI_REGISTRY_TOKEN", "publish-secret")
        published = PackageManager(publisher, registry=base).publish()
        assert published["name"] == "server-lib"
        read_headers = {"Authorization": "Bearer read-secret"}
        with urlopen(Request(base + "v1/packages/server-lib", headers=read_headers), timeout=3) as response:
            index = json.loads(response.read())
        assert index["latest"] == "0.1.0"
        with urlopen(Request(base + "v1/packages/server-lib/0.1.0", headers=read_headers), timeout=3) as response:
            version = json.loads(response.read())
        assert version["version"] == "0.1.0"
        with urlopen(Request(base + "v1/packages/server-lib/0.1.0/archive", headers=read_headers), timeout=3) as response:
            assert response.headers["Content-Type"] == "application/gzip"
            assert response.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_registry_adapter_rejects_traversal_and_mutable_archives(tmp_path: Path):
    adapter = FilesystemRegistryAdapter(tmp_path / "registry")
    with pytest.raises(ValueError, match="Invalid registry resource"):
        adapter.write("../outside", b"no")
    adapter.write("packages/demo/1.0.0.tar.gz", b"first")
    with pytest.raises(FileExistsError, match="immutable"):
        adapter.write("packages/demo/1.0.0.tar.gz", b"changed")



def test_http_object_storage_adapter_bridges_an_external_object_service(tmp_path: Path, monkeypatch):
    upstream = RegistryHTTPServer(
        ("127.0.0.1", 0),
        FilesystemRegistryAdapter(tmp_path / "upstream-store"),
        publish_token="upstream-secret",
    )
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    upstream_url = f"http://127.0.0.1:{upstream.server_port}/"
    proxy = RegistryHTTPServer(
        ("127.0.0.1", 0),
        HttpObjectStorageAdapter(upstream_url, "upstream-secret"),
        read_token="read-secret",
        publish_token="proxy-publish-secret",
    )
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    proxy_url = f"http://127.0.0.1:{proxy.server_port}/"
    try:
        publisher = tmp_path / "proxy-publisher"
        _write_package(publisher, "bridged-lib", "pub fn answer() -> int { return 42; }\n")
        monkeypatch.setenv("RIFAI_REGISTRY_TOKEN", "proxy-publish-secret")
        published = PackageManager(publisher, registry=proxy_url).publish()
        assert published["name"] == "bridged-lib"
        assert (tmp_path / "upstream-store" / "index" / "bridged-lib.json").is_file()
        with urlopen(Request(proxy_url + "v1/packages/bridged-lib", headers={"Authorization": "Bearer read-secret"}), timeout=3) as response:
            index = json.loads(response.read())
        assert index["latest"] == "0.1.0"
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=3)
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=3)
