"""Reference Rifa'i package registry with stable v1 and legacy object routes."""
from __future__ import annotations
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import threading
import tempfile
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener

MAX_BODY = 64 * 1024 * 1024
_PACKAGE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\Z")

from rifai.package_manager import (
    PackageError,
    _extract_archive,
    _manifest_dependencies,
    _validate_registry_catalog,
    _validate_registry_index,
    load_manifest,
)

class _NoRedirect(HTTPRedirectHandler):
    """Reject redirects so upstream storage tokens stay on the configured origin."""
    def redirect_request(self, request: Request, fp: Any, code: int, message: str, headers: Any, new_url: str):
        return None


def _open_storage_request(request: Request, *, timeout: float):
    return build_opener(_NoRedirect()).open(request, timeout=timeout)


class RegistryServerError(ValueError):
    """Invalid registry request or on-disk registry state."""

class FilesystemRegistryAdapter:
    """Path-confined filesystem implementation of the registry object API."""
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _target(self, resource: str) -> Path:
        path = PurePosixPath(resource)
        if not resource or "\\" in resource or path.is_absolute() or any(p in {"", ".", ".."} for p in path.parts):
            raise RegistryServerError("Invalid registry resource path.")
        target = (self.root / Path(*path.parts)).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise RegistryServerError("Registry resource escapes the storage root.") from exc
        return target

    def read(self, resource: str) -> bytes:
        try:
            data = self._target(resource).read_bytes()
        except FileNotFoundError as exc:
            raise FileNotFoundError(resource) from exc
        if len(data) > MAX_BODY:
            raise RegistryServerError("Stored object exceeds the size limit.")
        return data

    def write(self, resource: str, data: bytes) -> None:
        if len(data) > MAX_BODY:
            raise RegistryServerError("Registry object exceeds the upload limit.")
        target = self._target(resource)
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            if resource.startswith("packages/") and target.exists():
                if target.read_bytes() == data:
                    return
                raise FileExistsError("Published package archives are immutable.")
            if resource.startswith("index/") and target.exists():
                old = json.loads(target.read_text(encoding="utf-8"))
                new = json.loads(data.decode("utf-8"))
                old_versions = old.get("versions", {}) if isinstance(old, dict) else {}
                new_versions = new.get("versions", {}) if isinstance(new, dict) else {}
                for version, metadata in old_versions.items():
                    if new_versions.get(version) != metadata:
                        raise FileExistsError(f"Published version metadata is immutable: {version}.")
                if not set(old_versions).issubset(new_versions):
                    raise RegistryServerError("Index updates cannot remove published versions.")
            temp = target.with_name(f".{target.name}.tmp-{os.getpid()}-{threading.get_ident()}")
            try:
                with temp.open("wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp, target)
            finally:
                try:
                    temp.unlink()
                except FileNotFoundError:
                    pass

class RegistryStorageAdapter(Protocol):
    """Storage contract used by the HTTP registry front end."""
    def read(self, resource: str) -> bytes: ...
    def write(self, resource: str, data: bytes) -> None: ...


class HttpObjectStorageAdapter:
    """Bridge the registry to an external GET/PUT object store.

    The upstream accepts the Phase 27 object paths (catalog.json, index/*,
    packages/*). A bearer token may be supplied for private storage services.
    """
    def __init__(self, base_url: str, token: str | None = None, *, timeout: float = 20.0):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise RegistryServerError("Upstream storage URL must be an HTTP(S) origin/path without credentials, query, or fragment.")
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise RegistryServerError("External upstream storage must use HTTPS.")
        if timeout <= 0:
            raise RegistryServerError("Upstream storage timeout must be positive.")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _url(self, resource: str) -> str:
        path = PurePosixPath(resource)
        if not resource or "\\" in resource or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise RegistryServerError("Invalid upstream object path.")
        return self.base_url + "/" + quote(path.as_posix(), safe="/")

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/octet-stream, application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def read(self, resource: str) -> bytes:
        request = Request(self._url(resource), headers=self._headers(), method="GET")
        try:
            with _open_storage_request(request, timeout=self.timeout) as response:
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > MAX_BODY:
                    raise RegistryServerError("Upstream object exceeds the maximum size.")
                data = response.read(MAX_BODY + 1)
        except HTTPError as exc:
            if exc.code == 404:
                raise FileNotFoundError(resource) from exc
            raise RegistryServerError(f"Upstream object read failed with HTTP {exc.code}.") from exc
        except URLError as exc:
            raise RegistryServerError(f"Upstream object storage is unavailable: {exc.reason}") from exc
        if len(data) > MAX_BODY:
            raise RegistryServerError("Upstream object exceeds the maximum size.")
        return data

    def write(self, resource: str, data: bytes) -> None:
        url = self._url(resource)
        if len(data) > MAX_BODY:
            raise RegistryServerError("Upstream object exceeds the upload limit.")
        if resource.startswith("packages/"):
            try:
                existing = self.read(resource)
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if existing == data:
                    return
                raise FileExistsError("Published package archives are immutable.")
        elif resource.startswith("index/"):
            try:
                old_data = self.read(resource)
            except FileNotFoundError:
                old_data = None
            if old_data is not None:
                try:
                    old = json.loads(old_data.decode("utf-8"))
                    new = json.loads(data.decode("utf-8"))
                    old_versions = old.get("versions", {}) if isinstance(old, dict) else {}
                    new_versions = new.get("versions", {}) if isinstance(new, dict) else {}
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise RegistryServerError("Upstream package index is invalid JSON.") from exc
                for version, metadata in old_versions.items():
                    if new_versions.get(version) != metadata:
                        raise FileExistsError(f"Published version metadata is immutable: {version}.")
                if not set(old_versions).issubset(new_versions):
                    raise RegistryServerError("Index updates cannot remove published versions.")
        headers = self._headers()
        headers["Content-Type"] = "application/octet-stream"
        request = Request(url, data=data, headers=headers, method="PUT")
        try:
            with _open_storage_request(request, timeout=self.timeout) as response:
                if response.status < 200 or response.status >= 300:
                    raise RegistryServerError(f"Upstream object write failed with HTTP {response.status}.")
                if response.read(4096):
                    pass
        except HTTPError as exc:
            if exc.code == 409:
                raise FileExistsError("Upstream object store rejected an immutable write.") from exc
            raise RegistryServerError(f"Upstream object write failed with HTTP {exc.code}.") from exc
        except URLError as exc:
            raise RegistryServerError(f"Upstream object storage is unavailable: {exc.reason}") from exc


class RegistryRequestHandler(BaseHTTPRequestHandler):
    server_version = "RifaiRegistry/1"
    protocol_version = "HTTP/1.1"
    @property
    def adapter(self) -> RegistryStorageAdapter:
        return self.server.adapter  # type: ignore[attr-defined]
    @property
    def read_token(self) -> str | None:
        return self.server.read_token  # type: ignore[attr-defined]
    @property
    def publish_token(self) -> str | None:
        return self.server.publish_token  # type: ignore[attr-defined]
    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("RIFAI_REGISTRY_QUIET") != "1":
            super().log_message(format, *args)
    def _authorized(self, write: bool) -> bool:
        header = self.headers.get("Authorization", "")
        supplied = header[7:] if header.startswith("Bearer ") else ""
        if write:
            return bool(self.publish_token) and hmac.compare_digest(supplied, self.publish_token or "")
        if self.read_token or self.publish_token:
            return any(token and hmac.compare_digest(supplied, token) for token in (self.read_token, self.publish_token))
        return True
    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
    def _json(self, status: int, value: dict[str, Any]) -> None:
        self._send(status, (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
    def _resource(self, path: str) -> tuple[str, str] | None:
        if path in {"/catalog.json", "/v1/catalog", "/v1/catalog.json"}:
            return "catalog.json", "json"
        if re.fullmatch(r"/index/[a-z0-9]+(?:-[a-z0-9]+)*\.json", path):
            return path.lstrip("/"), "json"
        if path.startswith("/packages/"):
            parts = path.strip("/").split("/")
            if len(parts) != 3 or not _PACKAGE.fullmatch(parts[1]) or not parts[2].endswith(".tar.gz") or not _VERSION.fullmatch(parts[2][:-7]):
                raise RegistryServerError("Invalid package archive path.")
            return path.lstrip("/"), "binary"
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["v1", "packages"] and _PACKAGE.fullmatch(parts[2]):
            return f"index/{parts[2]}.json", "json"
        if len(parts) == 4 and parts[:2] == ["v1", "packages"] and _PACKAGE.fullmatch(parts[2]) and _VERSION.fullmatch(parts[3]):
            return f"index/{parts[2]}.json", "version"
        if len(parts) == 5 and parts[:2] == ["v1", "packages"] and _PACKAGE.fullmatch(parts[2]) and _VERSION.fullmatch(parts[3]) and parts[4] == "archive":
            return f"packages/{parts[2]}/{parts[3]}.tar.gz", "binary"
        return None
    def _safe_resource(self) -> tuple[str, str] | None:
        path = unquote(urlsplit(self.path).path)
        if "\x00" in path or "\\" in path:
            raise RegistryServerError("Invalid resource path.")
        return self._resource(path)
    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/v1/health":
            self._json(200, {"status": "ok", "protocol": "rifai-registry-v1"})
            return
        if not self._authorized(write=False):
            self._json(401, {"error": "Bearer read token required."})
            return
        try:
            resolved = self._safe_resource()
            if resolved is None:
                self._json(404, {"error": "Unknown registry endpoint."})
                return
            resource, representation = resolved
            data = self.adapter.read(resource)
            value: dict[str, Any] | None = None
            if representation in {"json", "version"}:
                value = json.loads(data.decode("utf-8"))
                if resource == "catalog.json":
                    _validate_registry_catalog(value)
                elif resource.startswith("index/"):
                    _validate_registry_index(Path(resource).stem, value)
            if representation == "version":
                assert value is not None
                version = urlsplit(self.path).path.strip("/").split("/")[-1]
                metadata = value.get("versions", {}).get(version)
                if metadata is None:
                    self._json(404, {"error": "Package version not found."})
                    return
                result = dict(metadata)
                result["name"] = value["name"]
                result["version"] = version
                self._json(200, result)
            else:
                content_type = "application/json" if representation == "json" else "application/gzip"
                self._send(200, data, content_type)
        except FileNotFoundError:
            if urlsplit(self.path).path in {"/catalog.json", "/v1/catalog", "/v1/catalog.json"}:
                self._json(200, {"schema": 1, "packages": []})
            else:
                self._json(404, {"error": "Registry resource not found."})
        except (RegistryServerError, PackageError, UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
            self._json(400, {"error": str(exc)})

    def do_PUT(self) -> None:
        if not self._authorized(write=True):
            self._json(403, {"error": "A publish bearer token is required."})
            return
        try:
            resolved = self._safe_resource()
            if resolved is None:
                self._json(404, {"error": "Unknown registry endpoint."})
                return
            resource, representation = resolved
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                self._json(411, {"error": "Content-Length is required."})
                return
            try:
                size = int(length)
            except ValueError:
                self._json(413, {"error": "Registry object length is invalid or too large."})
                return
            if size < 0 or size > MAX_BODY:
                self._json(413, {"error": "Registry object exceeds the upload limit."})
                return
            data = self.rfile.read(size)
            if len(data) != size:
                self._json(400, {"error": "Incomplete request body."})
                return

            if representation in {"json", "version"}:
                value = json.loads(data.decode("utf-8"))
                if not isinstance(value, dict):
                    raise RegistryServerError("Registry JSON must contain an object.")
                if resource.startswith("index/"):
                    name = Path(resource).stem
                    _validate_registry_index(name, value)
                    versions = value["versions"]
                    try:
                        old_value = json.loads(self.adapter.read(resource).decode("utf-8"))
                        old_versions = old_value.get("versions", {}) if isinstance(old_value, dict) else {}
                    except FileNotFoundError:
                        old_versions = {}
                    for version, metadata in versions.items():
                        archive_path = f"packages/{name}/{version}.tar.gz"
                        archive = self.adapter.read(archive_path)
                        if hashlib.sha256(archive).hexdigest() != metadata["sha256"]:
                            raise RegistryServerError(f"Archive checksum mismatch for {name}@{version}.")
                        if version not in old_versions:
                            with tempfile.TemporaryDirectory(prefix="rifai-registry-check-") as temporary:
                                destination = Path(temporary) / "package"
                                try:
                                    _extract_archive(archive, destination)
                                    package_manifest = load_manifest(destination)
                                    actual_dependencies = _manifest_dependencies(destination)
                                except PackageError as exc:
                                    raise RegistryServerError(
                                        f"Package archive {name}@{version} is invalid: {exc}"
                                    ) from exc
                                if package_manifest.name != name or package_manifest.version != version:
                                    raise RegistryServerError(
                                        f"Archive identity mismatch for {name}@{version}: "
                                        f"found {package_manifest.name}@{package_manifest.version}."
                                    )
                                if actual_dependencies != metadata.get("dependencies", {}):
                                    raise RegistryServerError(
                                        f"Archive dependency metadata mismatch for {name}@{version}."
                                    )
                                if package_manifest.description != metadata.get("description", ""):
                                    raise RegistryServerError(
                                        f"Archive description metadata mismatch for {name}@{version}."
                                    )
                elif resource == "catalog.json":
                    _validate_registry_catalog(value)
                    seen: set[str] = set()
                    for item in value["packages"]:
                        name = item["name"]
                        if name in seen:
                            raise RegistryServerError(f"Registry catalog contains duplicate package {name!r}.")
                        seen.add(name)
                        try:
                            index = json.loads(self.adapter.read(f"index/{name}.json").decode("utf-8"))
                            _validate_registry_index(name, index)
                        except FileNotFoundError as exc:
                            raise RegistryServerError(
                                f"Catalog package {name!r} has no published index."
                            ) from exc
                        if item.get("latest") != index.get("latest"):
                            raise RegistryServerError(
                                f"Catalog latest version for {name!r} does not match its package index."
                            )
                else:
                    raise RegistryServerError("Unsupported JSON resource.")
                data = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")

            self.adapter.write(resource, data)
            self._json(201, {"stored": resource})
        except FileExistsError as exc:
            self._json(409, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._json(409, {"error": f"Required package archive is missing: {exc}"})
        except (RegistryServerError, PackageError, UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError) as exc:
            self._json(400, {"error": str(exc)})


class RegistryHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    def __init__(self, address: tuple[str, int], adapter: RegistryStorageAdapter, *, read_token: str | None = None, publish_token: str | None = None):
        super().__init__(address, RegistryRequestHandler)
        self.adapter = adapter
        self.read_token = read_token
        self.publish_token = publish_token

def serve(root: str | Path = "./rifai-registry", host: str = "127.0.0.1", port: int = 8765, *, read_token: str | None = None, publish_token: str | None = None, storage_url: str | None = None, storage_token: str | None = None) -> None:
    """Run the reference server using local disk or a remote HTTP object store."""
    upstream_url = storage_url or os.environ.get("RIFAI_REGISTRY_STORAGE_URL")
    upstream_token = storage_token or os.environ.get("RIFAI_REGISTRY_STORAGE_TOKEN")
    adapter: RegistryStorageAdapter = (
        HttpObjectStorageAdapter(upstream_url, upstream_token)
        if upstream_url else FilesystemRegistryAdapter(root)
    )
    server = RegistryHTTPServer(
        (host, port), adapter,
        read_token=read_token or os.environ.get("RIFAI_REGISTRY_READ_TOKEN"),
        publish_token=publish_token or os.environ.get("RIFAI_REGISTRY_PUBLISH_TOKEN"),
    )
    print(f"Rifa'i registry listening on http://{host}:{server.server_port}")
    if not server.publish_token:
        print("Publishing is disabled: configure RIFAI_REGISTRY_PUBLISH_TOKEN or --publish-token.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
