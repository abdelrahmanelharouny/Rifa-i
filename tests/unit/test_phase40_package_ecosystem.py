from __future__ import annotations

import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from rifai.package_manager import (
    PackageError,
    PackageManager,
    Registry,
    _create_archive,
    initialize_project,
    version_satisfies,
)
from rifai.registry_server import (
    FilesystemRegistryAdapter,
    HttpObjectStorageAdapter,
    RegistryHTTPServer,
    RegistryServerError,
)


def _write_package(
    root: Path,
    name: str,
    version: str,
    source: str,
    *,
    dependencies: dict[str, str] | None = None,
    description: str = "Phase 40 test package",
) -> None:
    (root / "src").mkdir(parents=True, exist_ok=True)
    lines = [
        "[package]",
        f"name = {json.dumps(name)}",
        f"version = {json.dumps(version)}",
        f"description = {json.dumps(description)}",
        'entry = "src/lib.rif"',
        "",
        "[dependencies]",
    ]
    for dependency, constraint in sorted((dependencies or {}).items()):
        lines.append(f"{dependency} = {json.dumps(constraint)}")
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


def test_semver_rejects_empty_alternatives_and_preserves_prerelease_admission_rules():
    assert version_satisfies("1.2.3-alpha.2", ">=1.2.3-alpha <1.3.0")
    assert version_satisfies("1.2.3-beta", "^1.2.3-alpha")
    assert not version_satisfies("1.3.0-alpha", ">=1.2.3-alpha <2.0.0")
    assert not version_satisfies("1.2.3-alpha", "^1.2.3")
    assert not version_satisfies("2.0.0-alpha", "*")
    assert version_satisfies("2.0.0", "*")
    for invalid in ("^1.0.0 ||", "|| ^1.0.0", ">=1.0.0 |||| <2.0.0", "^"):
        with pytest.raises(PackageError):
            version_satisfies("1.2.0", invalid)


def test_locked_install_rejects_missing_transitive_package_before_download(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "base-publisher",
        registry,
        "base-lib",
        "1.0.0",
        "pub fn value() -> int { return 40; }\n",
    )
    _publish(
        tmp_path / "toolkit-publisher",
        registry,
        "toolkit-lib",
        "1.0.0",
        'import "@base-lib" as base;\npub fn answer() -> int { return base::value() + 2; }\n',
        dependencies={"base-lib": "^1.0.0"},
    )
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer, registry=str(registry))
    manager.add("toolkit-lib", "^1.0.0")
    lock_path = consumer / "rifai.lock"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["packages"] = [item for item in lock["packages"] if item["name"] != "base-lib"]
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(PackageError, match="graph is incomplete"):
        manager.install(locked=True)


def test_locked_install_rejects_versions_that_do_not_satisfy_manifest_ranges(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "publisher",
        registry,
        "versioned-lib",
        "1.2.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer, registry=str(registry))
    manager.add("versioned-lib", "^1.0.0")
    lock_path = consumer / "rifai.lock"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["packages"][0]["version"] = "2.0.0"
    lock["packages"][0]["archive"] = "packages/versioned-lib/2.0.0.tar.gz"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(PackageError, match="does not satisfy"):
        manager.install(locked=True)


def test_verify_rejects_unlocked_vendored_package_directories(tmp_path: Path):
    registry = tmp_path / "registry"
    _publish(
        tmp_path / "publisher",
        registry,
        "known-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer, registry=str(registry))
    manager.add("known-lib", "^1.0.0")
    rogue = consumer / "rifai_packages" / "rogue-lib"
    rogue.mkdir(parents=True)
    (rogue / "rifai.toml").write_text(
        '[package]\nname = "rogue-lib"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(PackageError, match="Unexpected vendored"):
        manager.verify()


def test_local_registry_rejects_mutating_published_archive_and_index_metadata(tmp_path: Path):
    registry_path = tmp_path / "registry"
    publisher = tmp_path / "publisher"
    _publish(
        publisher,
        registry_path,
        "immutable-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    registry = PackageManager(publisher, registry=str(registry_path)).registry
    archive_path = "packages/immutable-lib/1.0.0.tar.gz"
    original_archive = registry.read_bytes(archive_path)
    with pytest.raises(PackageError, match="immutable"):
        registry.write_bytes(archive_path, original_archive + b"changed")

    index_path = "index/immutable-lib.json"
    index = registry.read_json(index_path)
    index["versions"]["1.0.0"]["description"] = "rewritten metadata"
    with pytest.raises(PackageError, match="immutable"):
        registry.write_bytes(index_path, (json.dumps(index, sort_keys=True) + "\n").encode("utf-8"))


def test_catalog_reader_rejects_duplicate_and_malformed_entries(tmp_path: Path):
    registry_path = tmp_path / "registry"
    _publish(
        tmp_path / "publisher",
        registry_path,
        "catalog-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    catalog_path = registry_path / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["packages"].append(dict(catalog["packages"][0]))
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    consumer = tmp_path / "consumer"
    initialize_project(consumer)
    manager = PackageManager(consumer, registry=str(registry_path))
    with pytest.raises(PackageError, match="duplicate"):
        manager.search("catalog")


def test_remote_registry_and_object_storage_reject_redirects_without_forwarding_tokens(monkeypatch):
    target_headers: list[str | None] = []

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            target_headers.append(self.headers.get("Authorization"))
            body = b'{"schema":1,"packages":[]}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    target = ThreadingHTTPServer(("127.0.0.1", 0), TargetHandler)
    target_thread = threading.Thread(target=target.serve_forever, daemon=True)
    target_thread.start()
    target_url = f"http://127.0.0.1:{target.server_port}/catalog.json"

    class RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", target_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    redirect_thread = threading.Thread(target=redirect.serve_forever, daemon=True)
    redirect_thread.start()
    base = f"http://127.0.0.1:{redirect.server_port}/"
    monkeypatch.setenv("RIFAI_REGISTRY_TOKEN", "private-registry-token")
    try:
        with pytest.raises(PackageError, match="Redirects are not followed"):
            Registry(base).read_bytes("catalog.json")
        with pytest.raises(RegistryServerError, match="HTTP 302"):
            HttpObjectStorageAdapter(base, "private-storage-token").read("catalog.json")
        assert target_headers == []
    finally:
        redirect.shutdown()
        redirect.server_close()
        redirect_thread.join(timeout=3)
        target.shutdown()
        target.server_close()
        target_thread.join(timeout=3)


def test_reference_registry_rejects_archive_manifest_mismatch(tmp_path: Path):
    server = RegistryHTTPServer(
        ("127.0.0.1", 0),
        FilesystemRegistryAdapter(tmp_path / "registry"),
        publish_token="publish-secret",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/"
    publisher = tmp_path / "publisher"
    _write_package(
        publisher,
        "mismatched-lib",
        "1.0.0",
        "pub fn answer() -> int { return 42; }\n",
    )
    archive = _create_archive(publisher)
    archive_path = "packages/mismatched-lib/2.0.0.tar.gz"
    index = {
        "schema": 1,
        "name": "mismatched-lib",
        "latest": "2.0.0",
        "versions": {
            "2.0.0": {
                "archive": archive_path,
                "sha256": hashlib.sha256(archive).hexdigest(),
                "dependencies": {},
                "description": "Phase 40 test package",
            }
        },
    }
    headers = {
        "Authorization": "Bearer publish-secret",
        "Content-Type": "application/octet-stream",
    }
    try:
        archive_request = Request(base + archive_path, data=archive, headers=headers, method="PUT")
        with urlopen(archive_request, timeout=3) as response:
            assert response.status == 201
        index_request = Request(
            base + "index/mismatched-lib.json",
            data=json.dumps(index).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with pytest.raises(HTTPError) as rejected:
            urlopen(index_request, timeout=3)
        assert rejected.value.code == 400
        payload = json.loads(rejected.value.read())
        assert "Archive identity mismatch" in payload["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
