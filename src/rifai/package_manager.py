"""Package manifests, semantic versioning, lockfiles, and Rifa'i registries.

The registry format is intentionally simple and transport-neutral:
  index/<name>.json
  packages/<name>/<version>.tar.gz
  catalog.json

A registry may be a local directory or an HTTPS endpoint that serves those
paths. Publishing uses atomic local writes or HTTP PUT (archive first, index
last). Package archives contain source files and package metadata only.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import total_ordering
import hashlib
import gzip
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse, unquote
from urllib.request import Request, urlopen, url2pathname, HTTPRedirectHandler, build_opener


MANIFEST_NAME = "rifai.toml"
LOCK_NAME = "rifai.lock"
LOCK_VERSION = 1
PACKAGE_DIR = "rifai_packages"
_MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
_MAX_UNPACKED_BYTES = 128 * 1024 * 1024
_MAX_ARCHIVE_FILES = 4096
_PACKAGE_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
_VERSION = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z"
)


class PackageError(Exception):
    """An actionable package-manager or registry error."""


@total_ordering
@dataclass(frozen=True, slots=True, eq=False)
class SemanticVersion:
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()
    build: tuple[str, ...] = ()

    @classmethod
    def parse(cls, value: str) -> SemanticVersion:
        if not isinstance(value, str):
            raise PackageError(f"Invalid semantic version: {value!r}")
        match = _VERSION.fullmatch(value.strip())
        if match is None:
            raise PackageError(
                f"Invalid semantic version {value!r}; expected MAJOR.MINOR.PATCH."
            )
        prerelease = tuple(match.group(4).split(".")) if match.group(4) else ()
        build = tuple(match.group(5).split(".")) if match.group(5) else ()
        if any(part.isdigit() and len(part) > 1 and part.startswith("0") for part in prerelease):
            raise PackageError(f"Invalid semantic version {value!r}: numeric prerelease identifiers cannot have leading zeroes.")
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease, build)

    def _key(self) -> tuple[Any, ...]:
        if not self.prerelease:
            return (self.major, self.minor, self.patch, 1, ())
        identifiers = tuple(
            (0, int(item)) if item.isdigit() else (1, item)
            for item in self.prerelease
        )
        return (self.major, self.minor, self.patch, 0, identifiers)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemanticVersion):
            return NotImplemented
        return (
            self.major, self.minor, self.patch, self.prerelease
        ) == (
            other.major, other.minor, other.patch, other.prerelease
        )

    def __hash__(self) -> int:
        return hash((self.major, self.minor, self.patch, self.prerelease))

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemanticVersion):
            return NotImplemented
        if (self.major, self.minor, self.patch) != (other.major, other.minor, other.patch):
            return (self.major, self.minor, self.patch) < (other.major, other.minor, other.patch)
        if not self.prerelease:
            return False
        if not other.prerelease:
            return True
        for left, right in zip(self.prerelease, other.prerelease):
            if left == right:
                continue
            if left.isdigit() and right.isdigit():
                return int(left) < int(right)
            if left.isdigit() != right.isdigit():
                return left.isdigit()
            return left < right
        return len(self.prerelease) < len(other.prerelease)

    def __str__(self) -> str:
        suffix = "-" + ".".join(self.prerelease) if self.prerelease else ""
        build = "+" + ".".join(self.build) if self.build else ""
        return f"{self.major}.{self.minor}.{self.patch}{suffix}{build}"


def _partial_version(value: str) -> tuple[int, int, int, int]:
    """Return major/minor/patch and the number of explicitly supplied parts."""
    match = re.fullmatch(r"(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?(?:\.(0|[1-9]\d*))?", value)
    if match is None:
        raise PackageError(f"Invalid version constraint component: {value!r}")
    parts = [int(item) if item is not None else 0 for item in match.groups()]
    count = 1 + (match.group(2) is not None) + (match.group(3) is not None)
    return parts[0], parts[1], parts[2], count


def version_satisfies(version: SemanticVersion | str, constraint: str) -> bool:
    """Evaluate supported SemVer ranges, including prerelease admission rules."""
    candidate = SemanticVersion.parse(version) if isinstance(version, str) else version
    if not isinstance(constraint, str) or not constraint.strip():
        raise PackageError("A dependency version constraint must be a non-empty string.")
    alternatives = constraint.split("||")
    if any(not item.strip() for item in alternatives):
        raise PackageError(f"Invalid empty alternative in version constraint: {constraint!r}")
    for alternative in alternatives:
        tokens = [item for item in re.split(r"[\s,]+", alternative.strip()) if item]
        if not tokens:
            raise PackageError(f"Invalid empty version constraint: {constraint!r}")
        explicit_cores: set[tuple[int, int, int]] = set()
        for raw in tokens:
            token = raw
            for prefix in (">=", "<=", ">", "<", "=", "^", "~"):
                if token.startswith(prefix):
                    token = token[len(prefix):]
                    break
            match = _VERSION.fullmatch(token)
            if match is not None and match.group(4):
                explicit_cores.add((int(match.group(1)), int(match.group(2)), int(match.group(3))))
        if candidate.prerelease and (candidate.major, candidate.minor, candidate.patch) not in explicit_cores:
            continue

        matched = True
        for raw in tokens:
            operator, token = "", raw
            for prefix in (">=", "<=", ">", "<", "=", "^", "~"):
                if token.startswith(prefix):
                    operator, token = prefix, token[len(prefix):]
                    break
            if not token:
                raise PackageError(f"Missing version after operator in {raw!r}.")
            if token in {"*", "x", "X", "latest"}:
                if operator:
                    raise PackageError(f"Wildcard version cannot use operator {operator!r}: {raw!r}")
                continue
            parts = token.split(".")
            wildcard = next((i for i, part in enumerate(parts) if part.lower() in {"*", "x"}), len(parts))
            if wildcard < len(parts):
                if operator or any(part.lower() not in {"*", "x"} for part in parts[wildcard:]):
                    raise PackageError(f"Invalid wildcard version constraint: {raw!r}")
                prefix = ".".join(parts[:wildcard])
                if not prefix:
                    continue
                major, minor, patch, count = _partial_version(prefix)
                lower = SemanticVersion(major, minor, patch)
                upper = (
                    SemanticVersion(major + 1, 0, 0) if count == 1
                    else SemanticVersion(major, minor + 1, 0) if count == 2
                    else SemanticVersion(major, minor, patch + 1)
                )
                ok = candidate >= lower and candidate < upper
            else:
                full = _VERSION.fullmatch(token)
                if full is not None:
                    target = SemanticVersion.parse(token)
                    major, minor, patch, count = target.major, target.minor, target.patch, 3
                else:
                    major, minor, patch, count = _partial_version(token)
                    target = SemanticVersion(major, minor, patch)
                if operator == "^":
                    upper = (
                        SemanticVersion(major + 1, 0, 0) if major > 0
                        else SemanticVersion(0, minor + 1, 0) if minor > 0
                        else SemanticVersion(0, 0, patch + 1)
                    )
                    ok = candidate >= target and candidate < upper
                elif operator == "~":
                    upper = SemanticVersion(major, minor + 1, 0) if count >= 2 else SemanticVersion(major + 1, 0, 0)
                    ok = candidate >= target and candidate < upper
                elif operator in {">=", "<=", ">", "<", "="}:
                    ok = {
                        ">=": candidate >= target, "<=": candidate <= target,
                        ">": candidate > target, "<": candidate < target,
                        "=": candidate == target,
                    }[operator]
                elif count < 3:
                    upper = SemanticVersion(major, minor + 1, 0) if count == 2 else SemanticVersion(major + 1, 0, 0)
                    ok = candidate >= target and candidate < upper
                else:
                    ok = candidate == target
            if not ok:
                matched = False
                break
        if matched:
            return True
    return False


def validate_package_name(name: str) -> str:
    normalized = name.strip() if isinstance(name, str) else ""
    if not _PACKAGE_NAME.fullmatch(normalized):
        raise PackageError(
            f"Invalid package name {name!r}; use lowercase letters, digits, and single hyphens."
        )
    return normalized


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    files = sorted(
        item for item in root.rglob("*")
        if item.is_file()
        and not any(part in {".git", "__pycache__", ".venv", "venv", "dist", "build"} for part in item.relative_to(root).parts)
    )
    for path in files:
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _manifest_path(start: Path) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        manifest = candidate / MANIFEST_NAME
        if manifest.is_file():
            return manifest
    return None


@dataclass(frozen=True, slots=True)
class ProjectManifest:
    root: Path
    path: Path
    name: str
    version: str
    entry: str
    description: str
    dependencies: dict[str, Any]
    registry: str | None
    raw: dict[str, Any]


def load_manifest(root_or_file: str | Path = ".") -> ProjectManifest:
    requested = Path(root_or_file).expanduser().resolve()
    path = requested if requested.name == MANIFEST_NAME else _manifest_path(requested)
    if path is None or not path.is_file():
        raise PackageError(f"No {MANIFEST_NAME} found in {requested} or its parent directories. Run 'rifai pkg init' first.")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackageError(f"Cannot read {path}: {exc}") from exc
    package = raw.get("package")
    if not isinstance(package, dict):
        raise PackageError(f"{path}: expected a [package] table.")
    name = validate_package_name(package.get("name", ""))
    version = str(package.get("version", ""))
    SemanticVersion.parse(version)
    entry = package.get("entry", "src/main.rif")
    if (
        not isinstance(entry, str)
        or not entry
        or "\\" in entry
        or Path(entry).is_absolute()
        or re.match(r"^[A-Za-z]:", entry)
        or ".." in PurePosixPath(entry).parts
        or PurePosixPath(entry).is_absolute()
    ):
        raise PackageError(f"{path}: [package].entry must be a relative path inside the package.")
    dependencies = raw.get("dependencies", {})
    if not isinstance(dependencies, dict):
        raise PackageError(f"{path}: [dependencies] must be a table.")
    for dep_name, spec in dependencies.items():
        validate_package_name(dep_name)
        if isinstance(spec, str):
            if not spec.strip():
                raise PackageError(f"{path}: dependency {dep_name!r} has an empty version range.")
        elif isinstance(spec, dict):
            if set(spec) != {"path"} or not isinstance(spec.get("path"), str) or not spec["path"].strip():
                raise PackageError(f"{path}: local dependency {dep_name!r} must contain exactly one relative path.")
            dependency_path = Path(spec["path"])
            if dependency_path.is_absolute() or re.match(r"^[A-Za-z]:", spec["path"]) or "\\" in spec["path"]:
                raise PackageError(f"{path}: dependency {dep_name!r} path must be relative.")
        else:
            raise PackageError(f"{path}: unsupported dependency declaration for {dep_name!r}.")
    registries = raw.get("registries", {})
    registry = registries.get("default") if isinstance(registries, dict) else None
    if registry is not None and not isinstance(registry, str):
        raise PackageError(f"{path}: [registries].default must be a URL or local path string.")
    return ProjectManifest(
        root=path.parent.resolve(),
        path=path,
        name=name,
        version=version,
        entry=entry.replace("\\", "/"),
        description=str(package.get("description", "")),
        dependencies=dependencies,
        registry=registry,
        raw=raw,
    )


def _toml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _write_dependencies(path: Path, dependencies: dict[str, Any]) -> None:
    """Replace only [dependencies], preserving unrelated manifest sections."""
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    section_start = None
    section_end = len(lines)
    for index, line in enumerate(lines):
        match = re.match(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$", line)
        if not match:
            continue
        if match.group(1).strip() == "dependencies":
            section_start = index
            for following in range(index + 1, len(lines)):
                if re.match(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$", lines[following]):
                    section_end = following
                    break
            break
    dependency_lines = ["[dependencies]"]
    for name in sorted(dependencies):
        validate_package_name(name)
        value = dependencies[name]
        if isinstance(value, str):
            dependency_lines.append(f"{name} = {_toml_quote(value)}")
        elif isinstance(value, dict) and isinstance(value.get("path"), str):
            dependency_lines.append(f"{name} = {{ path = {_toml_quote(value['path'])} }}")
        else:
            raise PackageError(f"Cannot serialize dependency {name!r}.")
    if section_start is None:
        new_lines = lines + ([""] if lines and lines[-1].strip() else []) + dependency_lines
    else:
        new_lines = lines[:section_start] + dependency_lines + lines[section_end:]
    _atomic_write(path, ("\n".join(new_lines).rstrip() + "\n").encode("utf-8"))


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _registry_value(manifest: ProjectManifest | None, override: str | None) -> str:
    value = override or (manifest.registry if manifest is not None else None)
    if value is None:
        value = str(Path.home() / ".rifai" / "registry")
    value = value.strip()
    if not value:
        raise PackageError("Registry URL/path cannot be empty.")
    parsed = urlparse(value)
    if parsed.scheme in {"http", "https"}:
        if parsed.username or parsed.password or not parsed.hostname:
            raise PackageError("Registry URL must contain a host and must not embed credentials.")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise PackageError("Remote package registries must use HTTPS.")
        return value.rstrip("/") + "/"
    if parsed.scheme == "file":
        return value.rstrip("/") + "/"
    path = Path(value).expanduser()
    if not path.is_absolute() and manifest is not None:
        path = manifest.root / path
    return path.resolve().as_uri().rstrip("/") + "/"


class _NoRedirect(HTTPRedirectHandler):
    """Reject redirects so bearer credentials remain on the configured registry origin."""
    def redirect_request(self, request: Request, fp: Any, code: int, message: str, headers: Any, new_url: str):
        return None


def _open_registry_request(request: Request, *, timeout: float):
    return build_opener(_NoRedirect()).open(request, timeout=timeout)


def _validate_range(value: Any, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PackageError(f"{context} must be a non-empty SemVer range.")
    version_satisfies("0.0.0", value)
    return value


def _validate_registry_index(name: str, value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or type(value.get("schema")) is not int
        or value.get("schema") != 1
        or value.get("name") != name
        or not isinstance(value.get("versions"), dict)
    ):
        raise PackageError(f"Registry index for {name!r} has an invalid schema.")
    versions = value["versions"]
    for version, metadata in versions.items():
        if not isinstance(version, str) or str(SemanticVersion.parse(version)) != version:
            raise PackageError(f"Registry index for {name!r} contains a non-canonical version.")
        if not isinstance(metadata, dict):
            raise PackageError(f"Registry index for {name!r} contains invalid version metadata.")
        if metadata.get("archive") != f"packages/{name}/{version}.tar.gz":
            raise PackageError(f"Registry version {name}@{version} has an unsafe archive path.")
        if not isinstance(metadata.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", metadata["sha256"]):
            raise PackageError(f"Registry version {name}@{version} has an invalid SHA-256.")
        deps = metadata.get("dependencies", {})
        if not isinstance(deps, dict):
            raise PackageError(f"Registry version {name}@{version} has invalid dependencies.")
        for dependency, constraint in deps.items():
            validate_package_name(dependency)
            _validate_range(constraint, context=f"Dependency {dependency!r} in {name}@{version}")
        if not isinstance(metadata.get("description", ""), str):
            raise PackageError(f"Registry version {name}@{version} has an invalid description.")
    latest = value.get("latest")
    if latest is not None:
        if not isinstance(latest, str) or latest not in versions:
            raise PackageError(f"Registry index for {name!r} has an invalid latest version.")
        top = SemanticVersion.parse(latest)
        if any(top < SemanticVersion.parse(item) for item in versions):
            raise PackageError(f"Registry index for {name!r} has a stale latest version.")
    return value


def _validate_registry_catalog(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or type(value.get("schema")) is not int
        or value.get("schema") != 1
        or not isinstance(value.get("packages"), list)
    ):
        raise PackageError("Registry catalog has an invalid schema.")
    names: set[str] = set()
    for item in value["packages"]:
        if not isinstance(item, dict):
            raise PackageError("Registry catalog contains an invalid package entry.")
        name = validate_package_name(item.get("name", ""))
        if name in names:
            raise PackageError(f"Registry catalog contains duplicate package {name!r}.")
        names.add(name)
        if not isinstance(item.get("description", ""), str):
            raise PackageError(f"Registry catalog entry {name!r} has an invalid description.")
        if item.get("latest") is not None:
            SemanticVersion.parse(item["latest"])
    return value


class Registry:
    def __init__(self, base: str):
        self.base = base.rstrip("/") + "/"
        self.parsed = urlparse(self.base)
        self.local_root = Path(url2pathname(unquote(self.parsed.path))).resolve() if self.parsed.scheme == "file" else None
        self.token = os.environ.get("RIFAI_REGISTRY_TOKEN")

    def _url(self, relative: str) -> str:
        pure = PurePosixPath(relative)
        if pure.is_absolute() or ".." in pure.parts:
            raise PackageError("Registry resource path is invalid.")
        return urljoin(self.base, quote(pure.as_posix(), safe="/.-_"))

    def read_bytes(self, relative: str) -> bytes:
        if self.local_root is not None:
            path = (self.local_root / Path(*PurePosixPath(relative).parts)).resolve()
            try:
                path.relative_to(self.local_root)
                return path.read_bytes()
            except ValueError as exc:
                raise PackageError("Registry path escapes its root.") from exc
            except FileNotFoundError as exc:
                raise PackageError(f"Registry resource not found: {relative}") from exc
            except OSError as exc:
                raise PackageError(f"Cannot read registry resource {relative}: {exc}") from exc
        request = Request(self._url(relative), headers={"User-Agent": "rifai-package-manager/0.35.0"})
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with _open_registry_request(request, timeout=20) as response:
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > _MAX_ARCHIVE_BYTES:
                    raise PackageError(f"Registry resource exceeds {_MAX_ARCHIVE_BYTES} bytes.")
                data = response.read(_MAX_ARCHIVE_BYTES + 1)
        except PackageError:
            raise
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise PackageError(f"Registry request failed for {relative}: {exc}. Redirects are not followed.") from exc
        if len(data) > _MAX_ARCHIVE_BYTES:
            raise PackageError(f"Registry resource exceeds {_MAX_ARCHIVE_BYTES} bytes.")
        return data

    def write_bytes(self, relative: str, data: bytes) -> None:
        if len(data) > _MAX_ARCHIVE_BYTES:
            raise PackageError(f"Refusing to publish a resource larger than {_MAX_ARCHIVE_BYTES} bytes.")
        if relative.startswith("index/") and relative.endswith(".json"):
            try:
                _validate_registry_index(PurePosixPath(relative).stem, json.loads(data.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PackageError(f"Cannot publish invalid registry index {relative}.") from exc
        elif relative == "catalog.json":
            try:
                _validate_registry_catalog(json.loads(data.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise PackageError("Cannot publish an invalid registry catalog.") from exc
        if self.local_root is not None:
            target = (self.local_root / Path(*PurePosixPath(relative).parts)).resolve()
            try:
                target.relative_to(self.local_root)
            except ValueError as exc:
                raise PackageError("Registry path escapes its root.") from exc
            if relative.startswith("packages/") and target.exists():
                if target.read_bytes() == data:
                    return
                raise PackageError(f"Published package archive is immutable: {relative}")
            if relative.startswith("index/") and target.exists():
                try:
                    old = _validate_registry_index(PurePosixPath(relative).stem, json.loads(target.read_text(encoding="utf-8")))
                    new = _validate_registry_index(PurePosixPath(relative).stem, json.loads(data.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise PackageError(f"Cannot update invalid registry index {relative}.") from exc
                old_versions, new_versions = old["versions"], new["versions"]
                if any(new_versions.get(version) != metadata for version, metadata in old_versions.items()):
                    raise PackageError(f"Published version metadata is immutable: {relative}")
                if not set(old_versions).issubset(new_versions):
                    raise PackageError("Registry index updates cannot remove published versions.")
            _atomic_write(target, data)
            return
        headers = {"Content-Type": "application/octet-stream", "User-Agent": "rifai-package-manager/0.41.0"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(self._url(relative), data=data, headers=headers, method="PUT")
        try:
            with _open_registry_request(request, timeout=30) as response:
                response.read(4096)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise PackageError(
                f"Registry rejected publishing {relative}: {exc}. Redirects are not followed."
            ) from exc

    def read_json(self, relative: str) -> dict[str, Any]:
        try:
            value = json.loads(self.read_bytes(relative).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PackageError(f"Registry JSON is invalid: {relative}") from exc
        if not isinstance(value, dict):
            raise PackageError(f"Registry JSON must contain an object: {relative}")
        return value

    def read_index(self, name: str) -> dict[str, Any]:
        return _validate_registry_index(name, self.read_json(f"index/{name}.json"))

    def archive_bytes(self, archive: str) -> bytes:
        # Archive paths are always registry-relative. Never follow an arbitrary
        # URL from index/lock metadata or forward registry credentials elsewhere.
        path = PurePosixPath(archive)
        if "\\" in archive or path.is_absolute() or ".." in path.parts or not path.parts:
            raise PackageError("Package archive path is not registry-relative.")
        return self.read_bytes(path.as_posix())


def _safe_archive_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if "\0" in name or "\\" in name or path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise PackageError(f"Unsafe path in package archive: {name!r}")
    if re.match(r"^[A-Za-z]:", name):
        raise PackageError(f"Unsafe drive-qualified path in package archive: {name!r}")
    return path


def _extract_archive(data: bytes, destination: Path) -> None:
    if len(data) > _MAX_ARCHIVE_BYTES:
        raise PackageError("Package archive exceeds the download size limit.")
    total_size = 0
    count = 0
    seen: set[str] = set()
    destination.mkdir(parents=True, exist_ok=True)
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise PackageError(f"Package archive is not a valid gzip tar file: {exc}") from exc
    with archive:
        for member in archive:
            count += 1
            if count > _MAX_ARCHIVE_FILES:
                raise PackageError("Package archive contains too many files.")
            relative = _safe_archive_name(member.name)
            normalized_name = relative.as_posix().casefold()
            if normalized_name in seen:
                raise PackageError(f"Duplicate path in package archive: {member.name}")
            seen.add(normalized_name)
            if not member.isfile():
                raise PackageError(f"Package archives may contain regular files only: {member.name}")
            total_size += member.size
            if member.size < 0 or total_size > _MAX_UNPACKED_BYTES:
                raise PackageError("Package archive exceeds the unpacked size limit.")
            target = (destination / Path(*relative.parts)).resolve()
            try:
                target.relative_to(destination.resolve())
            except ValueError as exc:
                raise PackageError(f"Package archive path escapes destination: {member.name}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                raise PackageError(f"Cannot extract package member: {member.name}")
            with source, target.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)


def _create_archive(root: Path) -> bytes:
    root = root.resolve()
    included = []
    for path in root.rglob("*"):
        if path.is_symlink():
            raise PackageError(f"Package source tree contains a symlink: {path.relative_to(root)}")
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        parts = relative.parts
        if any(part in {".git", ".github", "__pycache__", ".venv", "venv", "build", "dist", PACKAGE_DIR} for part in parts):
            continue
        if any(part.startswith(".") for part in parts):
            continue
        if path.name in {LOCK_NAME}:
            continue
        if path.suffix == ".rif" or path.name in {MANIFEST_NAME, "README.md", "LICENSE", "LICENSE.txt", "COPYING"}:
            included.append(path)
    if not any(item.name == MANIFEST_NAME for item in included):
        raise PackageError(f"Package root must contain {MANIFEST_NAME}.")
    if len(included) > _MAX_ARCHIVE_FILES:
        raise PackageError("Package contains too many source files.")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", filename="", mtime=0, compresslevel=9) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for path in sorted(included, key=lambda item: item.relative_to(root).as_posix()):
                relative = path.relative_to(root).as_posix()
                _safe_archive_name(relative)
                size = path.stat().st_size
                if size > _MAX_UNPACKED_BYTES:
                    raise PackageError(f"Package file is too large: {relative}")
                info = tarfile.TarInfo(relative)
                info.size = size
                info.mode = 0o644
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                with path.open("rb") as handle:
                    archive.addfile(info, handle)
    data = buffer.getvalue()
    if len(data) > _MAX_ARCHIVE_BYTES:
        raise PackageError("Compressed package archive exceeds the size limit.")
    return data


def _local_tree_digest(root: Path) -> str:
    """Hash local package source, excluding generated and vendored state."""
    digest = hashlib.sha256()
    ignored = {".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "build", "dist", PACKAGE_DIR}
    files = sorted(item for item in root.rglob("*") if item.is_file())
    for path in files:
        relative = path.relative_to(root)
        if any(part in ignored for part in relative.parts) or path.name == LOCK_NAME:
            continue
        if path.is_symlink():
            raise PackageError(f"Local dependency contains a symlink: {relative.as_posix()}")
        digest.update(relative.as_posix().encode("utf-8") + b"\\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\\0")
    return digest.hexdigest()


def _resolve_local_dependency(manifest: ProjectManifest, name: str, spec: Any) -> tuple[Path, ProjectManifest]:
    if not isinstance(spec, dict) or set(spec) != {"path"} or not isinstance(spec.get("path"), str):
        raise PackageError(f"Local dependency {name!r} must use a TOML path table.")
    raw_path = spec["path"]
    relative = Path(raw_path)
    if not raw_path.strip() or relative.is_absolute() or re.match(r"^[A-Za-z]:", raw_path) or "\\" in raw_path:
        raise PackageError(f"Local dependency {name!r} must use a relative path.")
    target = (manifest.root / relative).resolve()
    if target == manifest.root or not target.is_dir():
        raise PackageError(f"Local dependency {name!r} does not resolve to a package directory: {target}")
    child = load_manifest(target)
    if child.name != name:
        raise PackageError(f"Local dependency name mismatch: requested {name!r}, found {child.name!r}.")
    entry = (target / child.entry).resolve()
    try:
        entry.relative_to(target)
    except ValueError as exc:
        raise PackageError(f"Entry point for local dependency {name!r} escapes its package root.") from exc
    if not entry.is_file():
        raise PackageError(f"Entry point for local dependency {name!r} does not exist: {entry}")
    return target, child


def _manifest_dependencies(root: Path) -> dict[str, str]:
    manifest = load_manifest(root)
    result: dict[str, str] = {}
    for name, spec in manifest.dependencies.items():
        if not isinstance(spec, str):
            raise PackageError("Published packages may only declare registry version dependencies.")
        result[validate_package_name(name)] = spec
    return result


def _version_candidates(index: dict[str, Any], constraints: list[str]) -> list[str]:
    versions = [SemanticVersion.parse(item) for item in index["versions"]]
    allows_prerelease = any(re.search(r"\d+-[0-9A-Za-z]", item) for item in constraints)
    stable = [item for item in versions if not item.prerelease]
    ordered = sorted(versions if allows_prerelease else stable or versions, reverse=True)
    return [
        str(version) for version in ordered
        if all(version_satisfies(version, constraint) for constraint in constraints)
    ]


def _load_lock(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PackageError(f"No lockfile found at {path}.") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PackageError(f"Cannot read lockfile {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("lock_version") != LOCK_VERSION or not isinstance(value.get("packages"), list):
        raise PackageError("Lockfile has an unsupported or invalid schema; run 'rifai pkg update'.")
    return value


class PackageManager:
    def __init__(self, root: str | Path = ".", registry: str | None = None):
        self.manifest = load_manifest(root)
        self.root = self.manifest.root
        self.registry_url = _registry_value(self.manifest, registry)
        self.registry = Registry(self.registry_url)
        self.vendor = self.root / PACKAGE_DIR
        self.lock_path = self.root / LOCK_NAME

    def _collect_path_dependencies(self) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        local: dict[str, dict[str, Any]] = {}
        constraints: dict[str, list[str]] = {}
        visiting: list[Path] = [self.root]
        visited: set[Path] = set()

        def walk(manifest: ProjectManifest) -> None:
            for raw_name, spec in manifest.dependencies.items():
                name = validate_package_name(raw_name)
                if isinstance(spec, str):
                    constraints.setdefault(name, []).append(spec)
                    continue
                target, child = _resolve_local_dependency(manifest, name, spec)
                if target in visiting:
                    cycle = visiting[visiting.index(target):] + [target]
                    raise PackageError("Local dependency cycle detected: " + " -> ".join(path.name for path in cycle))
                relative = Path(os.path.relpath(target, self.root)).as_posix()
                record = {
                    "name": name, "version": child.version, "source": "path", "path": relative,
                    "tree_sha256": _local_tree_digest(target),
                    "dependencies": {key: (dict(value) if isinstance(value, dict) else value)
                                     for key, value in sorted(child.dependencies.items())},
                }
                previous = local.get(name)
                if previous is not None and previous["path"] != relative:
                    raise PackageError(f"Local dependency {name!r} resolves to multiple package paths.")
                local[name] = record
                if target not in visited:
                    visiting.append(target)
                    walk(child)
                    visiting.pop()
                    visited.add(target)

        walk(self.manifest)
        collision = sorted(set(local).intersection(constraints))
        if collision:
            raise PackageError("A package cannot be both a path and registry dependency: " + ", ".join(collision))
        return local, constraints

    def _validate_path_lock_entries(self, entries: Any) -> list[dict[str, Any]]:
        if not isinstance(entries, list):
            raise PackageError("Lockfile path_dependencies must be an array.")
        expected, _ = self._collect_path_dependencies()
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        required = {"name", "version", "source", "path", "tree_sha256", "dependencies"}
        for item in entries:
            if not isinstance(item, dict) or item.get("source") != "path" or not required.issubset(item):
                raise PackageError("Lockfile contains an incomplete local dependency entry.")
            name = validate_package_name(item["name"])
            if name in seen:
                raise PackageError(f"Lockfile contains duplicate local dependency {name!r}.")
            seen.add(name)
            SemanticVersion.parse(item["version"])
            if not isinstance(item["path"], str) or not item["path"].strip():
                raise PackageError(f"Invalid locked path for local dependency {name!r}.")
            relative = Path(item["path"])
            if relative.is_absolute() or re.match(r"^[A-Za-z]:", item["path"]) or "\\" in item["path"]:
                raise PackageError(f"Unsafe locked path for local dependency {name!r}.")
            if not isinstance(item["tree_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["tree_sha256"]):
                raise PackageError(f"Invalid source digest for local dependency {name!r}.")
            if not isinstance(item["dependencies"], dict):
                raise PackageError(f"Invalid dependency table for local dependency {name!r}.")
            normalized.append({key: item[key] for key in required})
        normalized.sort(key=lambda item: item["name"])
        current = [expected[name] for name in sorted(expected)]
        if normalized != current:
            raise PackageError("Local path dependency sources changed since the lockfile was created; run 'rifai pkg update'.")
        return normalized

    def _resolve(self) -> dict[str, dict[str, Any]]:
        local_dependencies, constraints = self._collect_path_dependencies()
        selected: dict[str, str] = {}
        metadata: dict[str, dict[str, Any]] = {}

        index_cache: dict[str, dict[str, Any] | None] = {}
        missing_packages: set[str] = set()
        resolution_attempts = 0
        max_resolution_attempts = 10_000
        max_resolved_packages = 512

        def index_for(name: str) -> dict[str, Any] | None:
            if name not in index_cache:
                try:
                    index_cache[name] = self.registry.read_index(name)
                except PackageError as exc:
                    message = str(exc).lower()
                    if "not found" in message or "404" in message:
                        index_cache[name] = None
                        missing_packages.add(name)
                    else:
                        raise
            return index_cache[name]

        def solve(
            current: dict[str, str],
            current_metadata: dict[str, dict[str, Any]],
            requirements: dict[str, list[str]],
        ) -> tuple[dict[str, str], dict[str, dict[str, Any]]] | None:
            nonlocal resolution_attempts
            requirements = {key: list(value) for key, value in requirements.items()}
            for local_name, local_package in local_dependencies.items():
                local_constraints = requirements.pop(local_name, [])
                if local_constraints and not all(
                    version_satisfies(local_package["version"], spec) for spec in local_constraints
                ):
                    return None
            resolution_attempts += 1
            if resolution_attempts > max_resolution_attempts:
                raise PackageError(
                    f"Dependency resolution exceeded {max_resolution_attempts} search attempts."
                )
            if len(requirements) > max_resolved_packages:
                raise PackageError(
                    f"Dependency graph exceeds the limit ({max_resolved_packages} packages)."
                )
            for name, version in current.items():
                if not all(version_satisfies(version, spec) for spec in requirements.get(name, [])):
                    return None
            unresolved = sorted(name for name in requirements if name not in current)
            if not unresolved:
                return current, current_metadata
            # Choose the most constrained package first, improving backtracking.
            ranked: list[tuple[int, str, list[str]]] = []
            for name in unresolved:
                index = index_for(name)
                if index is None:
                    return None
                candidates = _version_candidates(index, requirements[name])
                ranked.append((len(candidates), name, candidates))
            _, name, candidates = min(ranked, key=lambda item: (item[0], item[1]))
            if not candidates:
                # Return control to the caller so an earlier package choice can
                # be backtracked to another version with compatible dependencies.
                return None
            index = index_for(name)
            if index is None:
                return None
            last_conflict = False
            for version in candidates:
                record = index["versions"][version]
                deps = record.get("dependencies", {})
                next_requirements = {key: list(value) for key, value in requirements.items()}
                malformed = False
                for child, child_spec in deps.items():
                    try:
                        child_name = validate_package_name(child)
                    except PackageError:
                        malformed = True
                        break
                    if not isinstance(child_spec, str) or not child_spec.strip():
                        malformed = True
                        break
                    next_requirements.setdefault(child_name, []).append(child_spec)
                if malformed:
                    raise PackageError(f"Registry metadata for {name}@{version} contains invalid dependency declarations.")
                next_current = dict(current)
                next_current[name] = version
                next_metadata = dict(current_metadata)
                next_metadata[name] = {
                    "name": name,
                    "version": version,
                    "archive": record["archive"],
                    "sha256": record["sha256"],
                    "dependencies": dict(deps),
                    "description": record.get("description", ""),
                    "registry": self.registry_url,
                }
                result = solve(next_current, next_metadata, next_requirements)
                if result is not None:
                    return result
                last_conflict = True
            if last_conflict:
                return None
            return None

        result = solve(selected, metadata, constraints)
        if result is None:
            rendered = "; ".join(
                f"{name}: {' AND '.join(values)}" for name, values in sorted(constraints.items())
            )
            if missing_packages:
                missing = ", ".join(sorted(missing_packages))
                raise PackageError(
                    f"Could not resolve dependency graph; package(s) missing from registry: {missing}. "
                    f"Direct constraints: {rendered}"
                )
            raise PackageError(f"Dependency version conflict: {rendered}")
        resolved = dict(result[1])
        resolved.update(local_dependencies)
        return resolved

    def _stage_registry_package(self, package: dict[str, Any], stage: Path) -> dict[str, Any]:
        data = Registry(package["registry"]).archive_bytes(package["archive"])
        actual = _sha256(data)
        if actual != package["sha256"]:
            raise PackageError(
                f"Checksum mismatch for {package['name']}@{package['version']}: "
                f"expected {package['sha256']}, got {actual}."
            )
        expected_archive = f"packages/{package['name']}/{package['version']}.tar.gz"
        if package["archive"] != expected_archive:
            raise PackageError(f"Unexpected archive path for {package['name']}@{package['version']}.")
        target = stage / package["name"]
        _extract_archive(data, target)
        installed_manifest = load_manifest(target)
        if installed_manifest.name != package["name"] or installed_manifest.version != package["version"]:
            raise PackageError(
                f"Package archive identity mismatch: expected {package['name']}@{package['version']}, "
                f"found {installed_manifest.name}@{installed_manifest.version}."
            )
        if installed_manifest.dependencies != package["dependencies"]:
            raise PackageError(f"Dependency metadata mismatch in {package['name']}@{package['version']}.")
        package["tree_sha256"] = _tree_digest(target)
        return package

    def _write_lock(self, packages: list[dict[str, Any]], path_dependencies: list[dict[str, Any]] | None = None) -> None:
        lock = {
            "lock_version": LOCK_VERSION,
            "manifest_sha256": _sha256(self.manifest.path.read_bytes()),
            "registry": self.registry_url,
            "packages": sorted(packages, key=lambda item: item["name"]),
            "path_dependencies": sorted(path_dependencies or [], key=lambda item: item["name"]),
        }
        _atomic_write(
            self.lock_path,
            (json.dumps(lock, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )

    def _validate_lock_entries(
        self, lock: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Validate lockfile structure and prove its dependency graph is closed."""
        if type(lock.get("lock_version")) is not int or lock.get("lock_version") != LOCK_VERSION:
            raise PackageError("Lockfile has an unsupported schema; run 'rifai pkg update'.")
        if lock.get("manifest_sha256") != _sha256(self.manifest.path.read_bytes()):
            raise PackageError("Manifest changed since the lockfile was created; run 'rifai pkg update'.")
        if lock.get("registry") != self.registry_url:
            raise PackageError("Lockfile registry differs from the configured registry; run 'rifai pkg update'.")
        raw_packages = lock.get("packages")
        if not isinstance(raw_packages, list):
            raise PackageError("Lockfile packages must be an array.")
        packages: list[dict[str, Any]] = []
        registry_by_name: dict[str, dict[str, Any]] = {}
        required = {"name", "version", "source", "archive", "sha256", "dependencies", "registry", "tree_sha256"}
        for item in raw_packages:
            if not isinstance(item, dict) or not required.issubset(item):
                raise PackageError("Lockfile contains an incomplete registry package entry.")
            name = validate_package_name(item["name"])
            version = SemanticVersion.parse(item["version"])
            if str(version) != item["version"]:
                raise PackageError(f"Lockfile contains a non-canonical version for {name!r}.")
            if name in registry_by_name:
                raise PackageError(f"Lockfile contains duplicate package entry {name!r}.")
            if item["source"] != "registry" or item["registry"] != self.registry_url:
                raise PackageError(f"Locked package {name!r} has an unsupported source or registry.")
            if item["archive"] != f"packages/{name}/{version}.tar.gz":
                raise PackageError(f"Locked archive path for {name!r} is invalid.")
            for key in ("sha256", "tree_sha256"):
                if not isinstance(item[key], str) or not re.fullmatch(r"[0-9a-f]{64}", item[key]):
                    raise PackageError(f"Lockfile {key} for {name!r} is invalid.")
            if not isinstance(item["dependencies"], dict):
                raise PackageError(f"Lockfile dependency table for {name!r} is invalid.")
            for dependency, constraint in item["dependencies"].items():
                validate_package_name(dependency)
                _validate_range(constraint, context=f"Locked dependency {dependency!r} of {name}@{version}")
            if not isinstance(item.get("description", ""), str):
                raise PackageError(f"Lockfile description for {name!r} is invalid.")
            normalized = dict(item)
            normalized["name"], normalized["version"] = name, str(version)
            registry_by_name[name] = normalized
            packages.append(normalized)

        path_dependencies = self._validate_path_lock_entries(lock.get("path_dependencies", []))
        path_by_name = {item["name"]: item for item in path_dependencies}
        collisions = sorted(set(registry_by_name).intersection(path_by_name))
        if collisions:
            raise PackageError("A dependency cannot be locked from both a registry and a local path: " + ", ".join(collisions))

        reachable: set[str] = set()
        pending = list(self.manifest.dependencies.items())
        while pending:
            name, declaration = pending.pop()
            name = validate_package_name(name)
            package = registry_by_name.get(name) or path_by_name.get(name)
            if package is None:
                raise PackageError(f"Lockfile dependency graph is incomplete: {name!r} is required but not locked.")
            if isinstance(declaration, str):
                _validate_range(declaration, context=f"Dependency {name!r}")
                locked_version = SemanticVersion.parse(package["version"])
                if not version_satisfies(locked_version, declaration):
                    raise PackageError(f"Locked version {name}@{locked_version} does not satisfy {declaration!r}.")
            elif isinstance(declaration, dict) and set(declaration) == {"path"}:
                if name not in path_by_name:
                    raise PackageError(f"Dependency {name!r} is declared as a path but is not path-locked.")
            else:
                raise PackageError(f"Unsupported dependency declaration for {name!r} in the lock graph.")
            if name in reachable:
                continue
            reachable.add(name)
            dependencies = package.get("dependencies", {})
            if not isinstance(dependencies, dict):
                raise PackageError(f"Lockfile dependency table for {name!r} is invalid.")
            for child, child_declaration in dependencies.items():
                child = validate_package_name(child)
                if isinstance(child_declaration, str):
                    _validate_range(child_declaration, context=f"Dependency {child!r} of {name!r}")
                elif not (
                    name in path_by_name and isinstance(child_declaration, dict)
                    and set(child_declaration) == {"path"}
                ):
                    raise PackageError(f"Published dependency {name!r} contains unsupported path declaration for {child!r}.")
                pending.append((child, child_declaration))

        expected_names = set(registry_by_name) | set(path_by_name)
        if reachable != expected_names:
            unused = ", ".join(sorted(expected_names - reachable))
            raise PackageError(f"Lockfile contains packages outside the declared dependency graph: {unused}.")
        return sorted(packages, key=lambda item: item["name"]), path_dependencies

    def _install_locked(self, lock: dict[str, Any]) -> list[dict[str, Any]]:
        packages, path_dependencies = self._validate_lock_entries(lock)
        stage = Path(tempfile.mkdtemp(prefix=".rifai-packages-", dir=self.root))
        try:
            verified: list[dict[str, Any]] = []
            for item in packages:
                current = {
                    "name": item["name"], "version": item["version"],
                    "archive": item["archive"], "sha256": item["sha256"],
                    "dependencies": item["dependencies"], "registry": item["registry"],
                }
                self._stage_registry_package(current, stage)
                if current["tree_sha256"] != item["tree_sha256"]:
                    raise PackageError(f"Installed package content changed for {item['name']}@{item['version']}.")
                verified.append({**item, "tree_sha256": current["tree_sha256"]})
            self._commit_install(stage, verified, path_dependencies)
            return sorted([*verified, *path_dependencies], key=lambda item: item["name"])
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def _commit_install(
        self,
        stage: Path,
        packages: list[dict[str, Any]],
        path_dependencies: list[dict[str, Any]] | None = None,
    ) -> None:
        """Swap vendor files and lockfile as one recoverable transaction."""
        suffix = stage.name.removeprefix(".rifai-packages-")
        backup_vendor = self.root / f".{PACKAGE_DIR}.backup-{suffix}"
        backup_lock = self.root / f".{LOCK_NAME}.backup-{suffix}"
        moved_vendor = False
        moved_lock = False
        installed_vendor = False
        try:
            if self.vendor.exists():
                os.replace(self.vendor, backup_vendor)
                moved_vendor = True
            if self.lock_path.exists():
                os.replace(self.lock_path, backup_lock)
                moved_lock = True
            os.replace(stage, self.vendor)
            installed_vendor = True
            self._write_lock(packages, path_dependencies)
        except Exception:
            if installed_vendor and self.vendor.exists():
                shutil.rmtree(self.vendor, ignore_errors=True)
            if moved_vendor and backup_vendor.exists():
                os.replace(backup_vendor, self.vendor)
            if self.lock_path.exists():
                self.lock_path.unlink()
            if moved_lock and backup_lock.exists():
                os.replace(backup_lock, self.lock_path)
            raise
        else:
            if backup_vendor.exists():
                shutil.rmtree(backup_vendor, ignore_errors=True)
            if backup_lock.exists():
                try:
                    backup_lock.unlink()
                except OSError:
                    pass

    def install(self, *, locked: bool = False, force_update: bool = False) -> list[dict[str, Any]]:
        if locked:
            return self._install_locked(_load_lock(self.lock_path))
        if not force_update and self.lock_path.is_file():
            try:
                lock = _load_lock(self.lock_path)
                if lock.get("manifest_sha256") == _sha256(self.manifest.path.read_bytes()):
                    # A matching lock is authoritative: no accidental upgrades.
                    return self._install_locked(lock)
            except PackageError as exc:
                if "Manifest changed" not in str(exc):
                    raise
        resolved = self._resolve()
        path_dependencies = [dict(item) for item in resolved.values() if item.get("source") == "path"]
        registry_packages = {name: item for name, item in resolved.items() if item.get("source") != "path"}
        stage = Path(tempfile.mkdtemp(prefix=".rifai-packages-", dir=self.root))
        try:
            installed: list[dict[str, Any]] = []
            for name in sorted(registry_packages):
                item = dict(registry_packages[name])
                self._stage_registry_package(item, stage)
                installed.append({**item, "source": "registry"})
            self._commit_install(stage, installed, path_dependencies)
            return sorted([*installed, *path_dependencies], key=lambda item: item["name"])
        finally:
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def add(self, name: str, version: str | dict[str, str] = "*") -> list[dict[str, Any]]:
        name = validate_package_name(name)
        if name in self.manifest.dependencies:
            raise PackageError(f"Dependency {name!r} already exists; use 'rifai pkg update' to refresh compatible versions.")
        if isinstance(version, str):
            SemanticVersion.parse(version) if _VERSION.fullmatch(version) else None
        elif isinstance(version, dict) and set(version) == {"path"} and isinstance(version.get("path"), str):
            raw_path = version["path"]
            path = Path(raw_path)
            if not raw_path.strip() or path.is_absolute() or re.match(r"^[A-Za-z]:", raw_path) or "\\" in raw_path:
                raise PackageError("A local dependency path must be non-empty and relative.")
        else:
            raise PackageError("A local dependency must use a path declaration.")
        original_manifest = self.manifest.path.read_bytes()
        dependencies = dict(self.manifest.dependencies)
        dependencies[name] = version
        _write_dependencies(self.manifest.path, dependencies)
        try:
            self.manifest = load_manifest(self.root)
            return self.install(force_update=True)
        except Exception:
            _atomic_write(self.manifest.path, original_manifest)
            self.manifest = load_manifest(self.root)
            raise

    def remove(self, name: str) -> list[dict[str, Any]]:
        name = validate_package_name(name)
        if name not in self.manifest.dependencies:
            raise PackageError(f"Dependency {name!r} is not declared in {MANIFEST_NAME}.")
        original_manifest = self.manifest.path.read_bytes()
        dependencies = dict(self.manifest.dependencies)
        del dependencies[name]
        _write_dependencies(self.manifest.path, dependencies)
        try:
            self.manifest = load_manifest(self.root)
            return self.install(force_update=True)
        except Exception:
            _atomic_write(self.manifest.path, original_manifest)
            self.manifest = load_manifest(self.root)
            raise

    def update(self) -> list[dict[str, Any]]:
        """Re-resolve every declared range and intentionally refresh the lockfile."""
        return self.install(force_update=True)

    def verify(self) -> list[dict[str, Any]]:
        lock = _load_lock(self.lock_path)
        packages, path_dependencies = self._validate_lock_entries(lock)
        expected_names = {item["name"] for item in packages}
        if self.vendor.is_symlink():
            raise PackageError("The vendored package directory must not be a symbolic link.")
        if self.vendor.exists():
            children = list(self.vendor.iterdir())
            linked = [item.name for item in children if item.is_symlink()]
            if linked:
                raise PackageError("Vendored packages must not be symbolic links: " + ", ".join(sorted(linked)))
            actual_names = {item.name for item in children if item.is_dir()}
            unexpected, missing = sorted(actual_names - expected_names), sorted(expected_names - actual_names)
            if unexpected:
                raise PackageError("Unexpected vendored package directories: " + ", ".join(unexpected))
            if missing:
                raise PackageError("Missing installed package directories: " + ", ".join(missing))
        elif expected_names:
            raise PackageError("Installed package directory is missing; run 'rifai pkg install --locked'.")
        for item in packages:
            name, version = item["name"], SemanticVersion.parse(item["version"])
            directory = self.vendor / name
            installed = load_manifest(directory)
            if installed.name != name or installed.version != str(version):
                raise PackageError(f"Installed package identity mismatch for {name}@{version}.")
            if _tree_digest(directory) != item["tree_sha256"]:
                raise PackageError(f"Installed package files were modified: {name}@{version}.")
        return sorted([*packages, *path_dependencies], key=lambda item: item["name"])

    def list_packages(self) -> list[dict[str, Any]]:
        if not self.lock_path.is_file():
            return []
        packages, path_dependencies = self._validate_lock_entries(_load_lock(self.lock_path))
        return sorted([*packages, *path_dependencies], key=lambda item: item["name"])

    def pack(self, output: str | Path | None = None) -> Path:
        data = _create_archive(self.root)
        default = self.root / "dist" / f"{self.manifest.name}-{self.manifest.version}.tar.gz"
        destination = Path(output).expanduser().resolve() if output else default
        if destination.exists() and destination.is_dir():
            raise PackageError(f"Archive output path is a directory: {destination}")
        _atomic_write(destination, data)
        return destination

    def publish(self) -> dict[str, Any]:
        dependencies = _manifest_dependencies(self.root)
        archive_data = _create_archive(self.root)
        archive_hash = _sha256(archive_data)
        name, version = self.manifest.name, self.manifest.version
        try:
            index = self.registry.read_index(name)
        except PackageError as exc:
            if "not found" not in str(exc).lower():
                raise
            index = {"schema": 1, "name": name, "versions": {}}
        if version in index["versions"]:
            raise PackageError(f"{name}@{version} is already published; package versions are immutable.")
        relative_archive = f"packages/{name}/{version}.tar.gz"
        self.registry.write_bytes(relative_archive, archive_data)
        index["versions"][version] = {
            "archive": relative_archive,
            "sha256": archive_hash,
            "dependencies": dependencies,
            "description": self.manifest.description,
        }
        index["latest"] = max(index["versions"], key=SemanticVersion.parse)
        index["schema"] = 1
        index["name"] = name
        self.registry.write_bytes(
            f"index/{name}.json",
            (json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
        # The catalog is written last so search never points to an unindexed release.
        catalog_path = "catalog.json"
        try:
            catalog = self.registry.read_json(catalog_path)
        except PackageError as exc:
            if "not found" not in str(exc).lower():
                raise
            catalog = {"schema": 1, "packages": []}
        entries = [item for item in catalog.get("packages", []) if isinstance(item, dict) and item.get("name") != name]
        entries.append({"name": name, "description": self.manifest.description, "latest": index["latest"]})
        catalog = {"schema": 1, "packages": sorted(entries, key=lambda item: item["name"])}
        self.registry.write_bytes(catalog_path, (json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        return {"name": name, "version": version, "sha256": archive_hash, "archive": relative_archive}

    def search(self, query: str) -> list[dict[str, Any]]:
        catalog = _validate_registry_catalog(self.registry.read_json("catalog.json"))
        needle = query.casefold().strip()
        return [
            item for item in catalog["packages"]
            if needle in (item["name"] + " " + item.get("description", "")).casefold()
        ][:50]

    def info(self, name: str) -> dict[str, Any]:
        name = validate_package_name(name)
        return self.registry.read_index(name)


def initialize_project(path: str | Path = ".", name: str | None = None, *, create_directory: bool = False) -> Path:
    target = Path(path).expanduser().resolve()
    package_name = validate_package_name(name or re.sub(r"[^a-z0-9]+", "-", target.name.lower()).strip("-") or "rifai-project")
    if create_directory:
        target.mkdir(parents=True, exist_ok=False)
    elif target.exists() and not target.is_dir():
        raise PackageError(f"Project path is not a directory: {target}")
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / MANIFEST_NAME
    if manifest_path.exists():
        raise PackageError(f"{manifest_path} already exists; refusing to overwrite it.")
    manifest = (
        "[package]\n"
        f"name = {_toml_quote(package_name)}\n"
        'version = "0.1.0"\n'
        "description = \"A Rifa'i package\"\n"
        'entry = "src/main.rif"\n'
        "\n"
        "[dependencies]\n"
        "\n"
    )
    _atomic_write(manifest_path, manifest.encode("utf-8"))
    source = target / "src" / "main.rif"
    source.parent.mkdir(parents=True, exist_ok=True)
    if not source.exists():
        _atomic_write(source, b"print(\"Hello from Rifa'i!\");\n")
    gitignore = target / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.is_file() else ""
    additions = "\n".join(item for item in (PACKAGE_DIR + "/", ".rifai-packages-*/", "dist/", "build/") if item + "\n" not in existing)
    if additions:
        _atomic_write(gitignore, (existing.rstrip() + "\n" + additions + "\n").lstrip().encode("utf-8"))
    return manifest_path


def run_package_command(args: Any) -> int:
    try:
        command = args.pkg_action
        if command == "workspace":
            from rifai.workspace import Workspace
            workspace = Workspace(args.project)
            if args.workspace_action == "list":
                for item in workspace.list_members():
                    relative = item["path"].relative_to(workspace.root).as_posix()
                    print(f'{item["name"]} {item["version"]} ({relative or "."})')
            elif args.workspace_action == "graph":
                graph = workspace.check()
                for name, dependencies in sorted(graph.items()):
                    print(f'{name} -> {", ".join(dependencies) if dependencies else "(no workspace dependencies)"}')
            elif args.workspace_action == "check":
                graph = workspace.check()
                print(f"Workspace is valid: {len(workspace.members)} package(s), {sum(len(items) for items in graph.values())} local edge(s).")
            elif args.workspace_action == "build":
                built = workspace.build(
                    optimize=not args.no_optimize,
                    locked=args.locked,
                    registry=args.registry,
                )
                for item in built:
                    print(f'Built {item["name"]}@{item["version"]}: {item["artifact"]}')
                print(f"Workspace build succeeded: {len(built)} package(s), dependency-first order.")
            else:
                raise PackageError(f"Unknown workspace command: {args.workspace_action}")
            return 0
        if command == "registry-serve":
            from rifai.registry_server import serve
            serve(
                args.root, args.host, args.port,
                read_token=args.read_token,
                publish_token=args.publish_token,
                storage_url=args.storage_url,
                storage_token=args.storage_token,
            )
            return 0
        if command == "init":
            path = initialize_project(args.path, args.name)
            print(f"Initialized Rifa'i package: {path.parent}")
            print(f"Manifest: {path}")
            print(f"Entry: {path.parent / 'src' / 'main.rif'}")
            return 0
        if command == "new":
            path = initialize_project(args.name, args.name, create_directory=True)
            print(f"Created Rifa'i project: {path.parent}")
            return 0
        if command == "build":
            from rifai.workspace import build_package
            item = build_package(
                args.project,
                optimize=not args.no_optimize,
                locked=args.locked,
                registry=args.registry,
            )
            print(f'Built {item["name"]}@{item["version"]}: {item["artifact"]}')
            print(
                f'Bytecode v{item["format_version"]}: '
                f'{item["instruction_count"]} main instruction(s), '
                f'{item["function_count"]} function(s).'
            )
            return 0

        manager = PackageManager(args.project, args.registry)
        if command == "add":
            if args.path is not None and args.version_explicit:
                raise PackageError("Use either a SemVer range or --path, not both.")
            requested = {"path": args.path} if args.path is not None else args.version
            packages = manager.add(args.name, requested)
            detail = f"path {args.path}" if args.path is not None else args.version
            print(f"Added {args.name} ({detail}); locked {len(packages)} package(s).")
        elif command == "remove":
            packages = manager.remove(args.name)
            print(f"Removed {args.name}; {len(packages)} package(s) remain.")
        elif command == "install":
            packages = manager.install(locked=args.locked)
            print(f"Installed {len(packages)} package(s).")
        elif command == "update":
            packages = manager.update()
            print(f"Updated dependency lock: {len(packages)} package(s).")
        elif command == "list":
            packages = manager.list_packages()
            if not packages:
                print("No locked dependencies.")
            for item in packages:
                direct = item["name"] in manager.manifest.dependencies
                marker = "direct" if direct else "transitive"
                print(f'{item["name"]} {item["version"]} ({marker})')
        elif command == "verify":
            packages = manager.verify()
            print(f"Verified {len(packages)} installed package(s) against {LOCK_NAME}.")
        elif command == "pack":
            output = manager.pack(args.output)
            print(f"Package archive created: {output}")
            print(f"SHA-256: {_sha256(output.read_bytes())}")
        elif command == "publish":
            published = manager.publish()
            print(f'Published {published["name"]}@{published["version"]}')
            print(f'Archive: {published["archive"]}')
            print(f'SHA-256: {published["sha256"]}')
        elif command == "search":
            results = manager.search(args.query)
            if not results:
                print("No packages matched the search.")
            for item in results:
                print(f'{item["name"]} {item.get("latest", "")} — {item.get("description", "")}')
        elif command == "info":
            index = manager.info(args.name)
            print(f'{index["name"]}:')
            for version in sorted(index["versions"], key=SemanticVersion.parse, reverse=True):
                record = index["versions"][version]
                print(f'  {version}  {record.get("description", "")}')
        else:
            raise PackageError(f"Unknown package command: {command}")
        return 0
    except PackageError as exc:
        print(f"[pkg] {exc}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError, KeyError, TypeError) as exc:
        print(f"[pkg] {exc}", file=sys.stderr)
        return 1
