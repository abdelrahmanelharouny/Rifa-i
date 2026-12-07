"""Unified project assurance runner for the Rifa'i language toolchain.

The assurance layer composes existing compiler, bytecode, VM, native, golden
language-test, and TwinSpec facilities. It deliberately does not change source
syntax, bytecode, runtime semantics, or package formats.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import tomllib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from rifai import __version__
from rifai.bytecode.verifier import BytecodeVerifier
from rifai.compiler import Compiler
from rifai.capabilities import CapabilityPolicy
from rifai.native import NativeBackendError, NativeCompiler
from rifai.testing import discover_tests, run_language_test
from rifai.vm.machine import VirtualMachine
from rifai.vm.recording import RuntimeTraceSession, TraceError
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


MANIFEST_NAME = "rifai-assurance.toml"
REPORT_FORMAT = "rifai.assurance.report.v1"
SUPPORTED_CHECKS = frozenset({"language-tests", "source", "twinspec", "schedule", "record-replay"})
SUPPORTED_TARGETS = frozenset({"vm", "native"})
_EXCLUDED_DIRS = frozenset({
    ".git", ".venv", "venv", "env", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "build", "dist", "node_modules",
    "rifai_packages", ".rifai",
})


class AssuranceError(ValueError):
    """Raised when an assurance manifest or invocation is invalid."""


@dataclass(frozen=True, slots=True)
class AssuranceCheck:
    name: str
    kind: str
    path: str
    targets: tuple[str, ...] | None = None
    seed: int | None = None
    cases: int | None = None
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class AssuranceConfig:
    root: Path
    name: str
    seed: int
    targets: tuple[str, ...]
    cases: int | None
    minimize: bool
    minimize_budget: int
    checks: tuple[AssuranceCheck, ...]
    manifest_path: Path | None = None


@dataclass(frozen=True, slots=True)
class AssuranceFinding:
    code: str
    severity: str
    message: str
    path: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AssuranceCheckResult:
    name: str
    kind: str
    status: str
    path: str
    duration_ms: int
    summary: str
    evidence: Mapping[str, Any] = field(default_factory=dict)
    findings: tuple[AssuranceFinding, ...] = ()


def parse_targets(value: str | Sequence[str]) -> tuple[str, ...]:
    """Parse a target list and reject duplicates or unsupported backends."""
    raw = value.split(",") if isinstance(value, str) else list(value)
    targets = tuple(item.strip().lower() for item in raw if isinstance(item, str) and item.strip())
    if not targets:
        raise AssuranceError("At least one target is required: vm, native.")
    if len(set(targets)) != len(targets):
        raise AssuranceError("Target names must not be repeated.")
    invalid = sorted(set(targets) - SUPPORTED_TARGETS)
    if invalid:
        raise AssuranceError(
            "Unsupported target(s): " + ", ".join(invalid) + ". Choose vm and/or native."
        )
    return targets


def _positive_int(value: Any, label: str, *, maximum: int = 2**63 - 1) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise AssuranceError(f"{label} must be an integer between 1 and {maximum}.")
    return value


def _seed_value(value: Any, label: str = "seed") -> int:
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        raise AssuranceError(f"{label} must be an integer between 0 and 2^64-1.")
    return value


def _project_path(root: Path, value: str, *, label: str) -> Path:
    """Resolve a manifest path without permitting absolute or escaping paths."""
    if not isinstance(value, str) or not value.strip():
        raise AssuranceError(f"{label} must be a non-empty relative path.")
    if "\\" in value:
        raise AssuranceError(f"{label} must use forward slashes, not backslashes.")
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts:
        raise AssuranceError(f"{label} must stay inside the project root.")
    candidate = (root / Path(*relative.parts)).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise AssuranceError(f"{label} resolves outside the project root.") from exc
    return candidate


def _validate_check_path(root: Path, check: AssuranceCheck) -> Path:
    path = _project_path(root, check.path, label=f"path for check {check.name!r}")
    if not path.exists():
        raise AssuranceError(f"Path for check {check.name!r} does not exist: {check.path}")
    if check.kind == "language-tests" and not (path.is_file() and path.suffix.lower() == ".rif") and not path.is_dir():
        raise AssuranceError(f"language-tests check {check.name!r} needs a .rif file or directory.")
    if check.kind == "source" and (not path.is_file() or path.suffix.lower() != ".rif"):
        raise AssuranceError(f"source check {check.name!r} needs an existing .rif file.")
    if check.kind == "twinspec" and (not path.is_file() or not path.name.endswith(".twinspec.toml")):
        raise AssuranceError(f"twinspec check {check.name!r} needs an existing *.twinspec.toml file.")
    if check.kind == "schedule" and (not path.is_file() or not path.name.endswith(".schedule.json")):
        raise AssuranceError(f"schedule check {check.name!r} needs an existing *.schedule.json file.")
    if check.kind == "record-replay" and (not path.is_file() or path.suffix.lower() != ".rif"):
        raise AssuranceError(f"record-replay check {check.name!r} needs an existing .rif source file.")
    return path


def _load_manifest(root: Path, path: Path) -> AssuranceConfig:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise AssuranceError(f"Could not read assurance manifest {path}: {exc}") from exc

    unknown_top = sorted(set(document) - {"assurance", "checks"})
    if unknown_top:
        raise AssuranceError("Unknown top-level manifest table(s): " + ", ".join(unknown_top) + ".")

    metadata = document.get("assurance")
    if not isinstance(metadata, dict):
        raise AssuranceError(f"{path}: expected an [assurance] table.")
    allowed_metadata = {
        "version", "name", "seed", "targets", "cases", "minimize", "minimize_budget"
    }
    unknown_metadata = sorted(set(metadata) - allowed_metadata)
    if unknown_metadata:
        raise AssuranceError("Unknown [assurance] option(s): " + ", ".join(unknown_metadata) + ".")
    if type(metadata.get("version")) is not int or metadata["version"] != 1:
        raise AssuranceError("[assurance].version must be the integer 1.")

    name = metadata.get("name", root.name or "Rifa'i project")
    if not isinstance(name, str) or not name.strip():
        raise AssuranceError("[assurance].name must be a non-empty string.")
    seed = _seed_value(metadata.get("seed", 42))
    raw_targets = metadata.get("targets", ["vm"])
    if not isinstance(raw_targets, list) or any(not isinstance(item, str) for item in raw_targets):
        raise AssuranceError("[assurance].targets must be an array of strings.")
    targets = parse_targets(raw_targets)
    cases_raw = metadata.get("cases")
    cases = None if cases_raw is None else _positive_int(cases_raw, "[assurance].cases", maximum=10_000)
    minimize = metadata.get("minimize", True)
    if type(minimize) is not bool:
        raise AssuranceError("[assurance].minimize must be a boolean.")
    minimize_budget = metadata.get("minimize_budget", 64)
    if type(minimize_budget) is not int or not 0 <= minimize_budget <= 100_000:
        raise AssuranceError("[assurance].minimize_budget must be an integer between 0 and 100000.")

    raw_checks = document.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise AssuranceError("The manifest must contain at least one [[checks]] table.")

    checks: list[AssuranceCheck] = []
    names: set[str] = set()
    for index, raw in enumerate(raw_checks, start=1):
        if not isinstance(raw, dict):
            raise AssuranceError(f"Check #{index} must be a TOML table.")
        allowed = {"name", "kind", "path", "targets", "seed", "cases", "enabled"}
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise AssuranceError(f"Unknown option(s) in check #{index}: " + ", ".join(unknown) + ".")
        check_name = raw.get("name")
        kind = raw.get("kind")
        check_path = raw.get("path")
        if not isinstance(check_name, str) or not check_name.strip():
            raise AssuranceError(f"Check #{index} needs a non-empty name.")
        if check_name in names:
            raise AssuranceError(f"Duplicate assurance check name: {check_name!r}.")
        names.add(check_name)
        if kind not in SUPPORTED_CHECKS:
            raise AssuranceError(
                f"Check {check_name!r} has unsupported kind {kind!r}; "
                f"choose {', '.join(sorted(SUPPORTED_CHECKS))}."
            )
        if not isinstance(check_path, str) or not check_path.strip():
            raise AssuranceError(f"Check {check_name!r} needs a non-empty path.")
        check_targets = None
        if "targets" in raw:
            if kind in {"language-tests", "schedule", "record-replay"}:
                raise AssuranceError(f"Check {check_name!r}: targets are not valid for {kind}.")
            if not isinstance(raw["targets"], list) or any(not isinstance(item, str) for item in raw["targets"]):
                raise AssuranceError(f"Check {check_name!r}: targets must be an array of strings.")
            check_targets = parse_targets(raw["targets"])
        check_seed = _seed_value(raw["seed"], f"seed for check {check_name!r}") if "seed" in raw else None
        check_cases = (
            _positive_int(raw["cases"], f"cases for check {check_name!r}", maximum=10_000)
            if "cases" in raw else None
        )
        enabled = raw.get("enabled", True)
        if type(enabled) is not bool:
            raise AssuranceError(f"Check {check_name!r}: enabled must be a boolean.")
        check = AssuranceCheck(
            name=check_name,
            kind=kind,
            path=check_path,
            targets=check_targets,
            seed=check_seed,
            cases=check_cases,
            enabled=enabled,
        )
        if enabled:
            _validate_check_path(root, check)
        checks.append(check)

    return AssuranceConfig(
        root=root.resolve(),
        name=name,
        seed=seed,
        targets=targets,
        cases=cases,
        minimize=minimize,
        minimize_budget=minimize_budget,
        checks=tuple(checks),
        manifest_path=path.resolve(),
    )


def _walk_for_suites(root: Path) -> tuple[Path, ...]:
    found: list[Path] = []
    search_roots = [root / name for name in ("tests", "examples", "assurance")]
    for search_root in search_roots:
        if not search_root.is_dir():
            continue
        for current, directories, filenames in os.walk(search_root, followlinks=False):
            current_path = Path(current)
            directories[:] = sorted(
                name for name in directories
                if name not in _EXCLUDED_DIRS
                and not (current_path / name).is_symlink()
            )
            for filename in sorted(filenames):
                if filename.endswith(".twinspec.toml"):
                    candidate = (current_path / filename).resolve()
                    try:
                        candidate.relative_to(root.resolve())
                    except ValueError:
                        continue
                    found.append(candidate)
    return tuple(sorted(set(found)))


def _walk_for_schedules(root: Path) -> tuple[Path, ...]:
    found: list[Path] = []
    for search_root in (root / "tests", root / "examples", root / "assurance"):
        if not search_root.is_dir():
            continue
        for current, directories, filenames in os.walk(search_root, followlinks=False):
            current_path = Path(current)
            directories[:] = sorted(
                name for name in directories
                if name not in _EXCLUDED_DIRS and not (current_path / name).is_symlink()
            )
            for filename in sorted(filenames):
                if filename.endswith(".schedule.json"):
                    candidate = (current_path / filename).resolve()
                    try:
                        candidate.relative_to(root.resolve())
                    except ValueError:
                        continue
                    found.append(candidate)
    return tuple(sorted(set(found)))


def _discover_config(root: Path, requested: Path) -> AssuranceConfig:
    checks: list[AssuranceCheck] = []
    if requested.is_file():
        if requested.name.endswith(".twinspec.toml"):
            checks.append(AssuranceCheck(requested.name, "twinspec", requested.relative_to(root).as_posix()))
        elif requested.name.endswith(".schedule.json"):
            checks.append(AssuranceCheck(requested.name, "schedule", requested.relative_to(root).as_posix()))
        elif requested.suffix.lower() == ".rif":
            checks.append(AssuranceCheck(requested.name, "source", requested.relative_to(root).as_posix()))
        else:
            raise AssuranceError("Assurance target must be a project directory, .rif file, *.twinspec.toml, or *.schedule.json file.")
    else:
        language_tests = root / "tests" / "language"
        if language_tests.is_dir():
            checks.append(AssuranceCheck("Rifa'i language golden tests", "language-tests", "tests/language"))
        for suite in _walk_for_suites(root):
            checks.append(AssuranceCheck(
                suite.name.removesuffix(".twinspec.toml"),
                "twinspec",
                suite.relative_to(root).as_posix(),
            ))
        for scenario in _walk_for_schedules(root):
            checks.append(AssuranceCheck(
                scenario.name.removesuffix(".schedule.json"),
                "schedule",
                scenario.relative_to(root).as_posix(),
            ))
        package_manifest = root / "rifai.toml"
        if package_manifest.is_file():
            try:
                package_data = tomllib.loads(package_manifest.read_text(encoding="utf-8"))
                package = package_data.get("package", {})
                entry = package.get("entry", "src/main.rif") if isinstance(package, dict) else "src/main.rif"
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise AssuranceError(f"Could not inspect {package_manifest}: {exc}") from exc
            entry_path = _project_path(root, entry, label="package entry")
            if entry_path.is_file() and entry_path.suffix.lower() == ".rif":
                checks.append(AssuranceCheck("Package entry program", "source", entry))
    if not checks:
        raise AssuranceError(
            f"No assurance checks were discovered in {root}. Add {MANIFEST_NAME}, "
            "a tests/language directory, a TwinSpec suite, a schedule scenario, or pass a supported file."
        )
    return AssuranceConfig(
        root=root.resolve(),
        name=root.name or "Rifa'i project",
        seed=42,
        targets=("vm",),
        cases=None,
        minimize=True,
        minimize_budget=64,
        checks=tuple(checks),
    )


def load_assurance_config(
    target: str | Path = ".",
    *,
    manifest: str | Path | None = None,
) -> AssuranceConfig:
    """Load a project manifest or discover the safe default checks."""
    requested = Path(target).expanduser().resolve()
    if not requested.exists():
        raise AssuranceError(f"Assurance target does not exist: {requested}")
    if requested.is_file() and requested.name == MANIFEST_NAME:
        root = requested.parent
        manifest_path = requested
    elif requested.is_file():
        root = requested.parent
        manifest_path = None
    elif requested.is_dir():
        root = requested
        manifest_path = root / MANIFEST_NAME
    else:
        raise AssuranceError(f"Unsupported assurance target: {requested}")

    if manifest is not None:
        manifest_path = Path(manifest).expanduser()
        if not manifest_path.is_absolute():
            manifest_path = (root / manifest_path).resolve()
        else:
            manifest_path = manifest_path.resolve()
        try:
            manifest_path.relative_to(root.resolve())
        except ValueError as exc:
            raise AssuranceError("The assurance manifest must be inside the project root.") from exc
    if manifest_path is not None and manifest_path.is_file():
        return _load_manifest(root.resolve(), manifest_path)
    if manifest is not None:
        raise AssuranceError(f"Assurance manifest does not exist: {manifest_path}")
    return _discover_config(root.resolve(), requested)


def _relative(root: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name


def _output_digest(lines: Sequence[str]) -> str:
    encoded = json.dumps(list(lines), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _failure(code: str, message: str, path: str, **details: Any) -> AssuranceFinding:
    return AssuranceFinding(code, "error", message, path, details)


def _run_language_tests(
    root: Path,
    spec: AssuranceCheck,
    path: Path,
) -> AssuranceCheckResult:
    started = time.perf_counter()
    tests = discover_tests(path)
    findings: list[AssuranceFinding] = []
    passed = 0
    failed = 0
    if not tests:
        findings.append(_failure("language_tests.empty", "No Rifa'i language tests were found.", spec.path))
    for test_path in tests:
        resolved = test_path.resolve()
        try:
            resolved.relative_to(root.resolve())
        except ValueError:
            failed += 1
            findings.append(_failure(
                "language_tests.path_escape",
                "A discovered test resolves outside the project root.",
                _relative(root, test_path) or test_path.name,
            ))
            continue
        sidecar_escape = False
        for sidecar in (
            resolved.with_suffix(resolved.suffix + ".out"),
            resolved.with_suffix(resolved.suffix + ".err"),
        ):
            if sidecar.exists():
                try:
                    sidecar.resolve().relative_to(root.resolve())
                except ValueError:
                    sidecar_escape = True
                    break
        if sidecar_escape:
            failed += 1
            findings.append(_failure(
                "language_tests.sidecar_escape",
                "A golden-test sidecar resolves outside the project root.",
                _relative(root, test_path) or test_path.name,
            ))
            continue
        outcome = run_language_test(resolved)
        if outcome.passed:
            passed += 1
        else:
            failed += 1
            findings.append(_failure(
                "language_tests.failed",
                outcome.message,
                _relative(root, resolved) or resolved.name,
                actual_output=outcome.actual_output[:4000],
            ))

    status = "PASS" if failed == 0 and tests else "FAIL"
    return AssuranceCheckResult(
        name=spec.name,
        kind=spec.kind,
        status=status,
        path=spec.path,
        duration_ms=max(0, round((time.perf_counter() - started) * 1000)),
        summary=f"{passed} passed, {failed} failed, {len(tests)} total language test(s).",
        evidence={"total": len(tests), "passed": passed, "failed": failed},
        findings=tuple(findings),
    )


def _native_available(compiler: str | None) -> bool:
    configured = compiler or os.environ.get("CC")
    if configured:
        try:
            parts = shlex.split(configured)
        except ValueError:
            return False
        return bool(parts) and shutil.which(parts[0]) is not None
    return any(shutil.which(name) is not None for name in ("clang", "gcc", "cc"))


def _run_source_check(
    root: Path,
    spec: AssuranceCheck,
    path: Path,
    *,
    targets: tuple[str, ...],
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
) -> AssuranceCheckResult:
    started = time.perf_counter()
    findings: list[AssuranceFinding] = []
    evidence: dict[str, Any] = {"targets": list(targets)}
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        findings.append(_failure("source.read_failed", str(exc), spec.path))
        return AssuranceCheckResult(
            spec.name, spec.kind, "FAIL", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            "Source file could not be read.", evidence, tuple(findings),
        )

    source_hash = hashlib.sha256(source.encode("utf-8")).hexdigest()
    evidence["source_sha256"] = source_hash
    compilation = Compiler().compile(source, source_name=str(path))
    if not compilation.is_success or compilation.module is None:
        diagnostics = [item.format(str(path)) for item in compilation.diagnostics]
        findings.append(_failure(
            "source.compile_failed",
            "Source compilation failed.",
            spec.path,
            diagnostics=diagnostics,
        ))
        return AssuranceCheckResult(
            spec.name, spec.kind, "FAIL", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            "Compilation failed.", evidence, tuple(findings),
        )

    validation = BytecodeVerifier().verify(compilation.module)
    if not validation.is_valid:
        diagnostics = [item.format(str(path)) for item in validation.diagnostics]
        findings.append(_failure(
            "source.bytecode_invalid",
            "The compiler emitted bytecode that did not pass verification.",
            spec.path,
            diagnostics=diagnostics,
        ))
        return AssuranceCheckResult(
            spec.name, spec.kind, "FAIL", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            "Bytecode verification failed.", evidence, tuple(findings),
        )

    evidence["bytecode_version"] = compilation.module.format_version
    evidence["function_count"] = len(compilation.module.functions)
    evidence["main_instruction_count"] = len(compilation.module.main.instructions)
    outputs: dict[str, list[str]] = {}
    blocked = False

    if "vm" in targets:
        try:
            execution = VirtualMachine(max_steps=max_steps, allow_file_io=False).execute(compilation.module)
            outputs["vm"] = list(execution.output)
            evidence["vm"] = {
                "status": "PASS",
                "output_lines": len(execution.output),
                "output_sha256": _output_digest(execution.output),
            }
        except (VMRuntimeError, BytecodeValidationError, ValueError) as exc:
            detail = exc.format_stack_trace() if isinstance(exc, VMRuntimeError) else str(exc)
            findings.append(_failure("source.vm_failed", detail, spec.path))
            evidence["vm"] = {"status": "FAIL"}

    if "native" in targets:
        if not _native_available(compiler):
            blocked = True
            message = "No compatible C11 compiler was found; install Clang/GCC or configure CC."
            findings.append(AssuranceFinding(
                "source.native_unavailable", "blocked", message, spec.path, {}
            ))
            evidence["native"] = {"status": "BLOCKED"}
        elif compilation.ir_module is None:
            findings.append(_failure(
                "source.native_ir_missing",
                "Compilation did not produce typed IR for the Native backend.",
                spec.path,
            ))
            evidence["native"] = {"status": "FAIL"}
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="rifai-assure-native-") as temp_dir:
                    executable = Path(temp_dir) / ("assurance.exe" if os.name == "nt" else "assurance")
                    native = NativeCompiler(
                        compile_timeout=compile_timeout,
                        max_steps=max_steps,
                        allow_file_io=False,
                    ).compile(
                        compilation.ir_module,
                        executable,
                        compiler=compiler,
                        optimization=2,
                    )
                    process = subprocess.run(
                        [str(native.executable_path)],
                        cwd=root,
                        check=False,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=run_timeout,
                    )
                    native_output = tuple(process.stdout.replace("\\r\\n", "\\n").replace("\\r", "\\n").splitlines())
                    if process.returncode != 0:
                        findings.append(_failure(
                            "source.native_failed",
                            "Native executable returned a non-zero exit code.",
                            spec.path,
                            return_code=process.returncode,
                            stderr=process.stderr[-4000:],
                        ))
                        evidence["native"] = {"status": "FAIL", "return_code": process.returncode}
                    else:
                        outputs["native"] = list(native_output)
                        evidence["native"] = {
                            "status": "PASS",
                            "compiler": native.compiler,
                            "compiler_version": native.compiler_version,
                            "output_lines": len(native_output),
                            "output_sha256": _output_digest(native_output),
                        }
            except subprocess.TimeoutExpired:
                findings.append(_failure(
                    "source.native_timeout",
                    f"Native execution exceeded {run_timeout} seconds.",
                    spec.path,
                ))
                evidence["native"] = {"status": "FAIL"}
            except (NativeBackendError, OSError, ValueError) as exc:
                findings.append(_failure("source.native_compile_failed", str(exc), spec.path))
                evidence["native"] = {"status": "FAIL"}

    if "vm" in outputs and "native" in outputs and outputs["vm"] != outputs["native"]:
        findings.append(_failure(
            "source.backend_output_mismatch",
            "VM and Native C11 outputs differ.",
            spec.path,
            vm_output=outputs["vm"][:100],
            native_output=outputs["native"][:100],
        ))

    has_errors = any(item.severity == "error" for item in findings)
    status = "BLOCKED" if blocked and not has_errors else "FAIL" if has_errors else "PASS"
    summary = (
        "Source compiled, bytecode verified, and selected backend(s) executed."
        if status == "PASS"
        else "One or more source/backend checks failed."
        if status == "FAIL"
        else "A requested backend is unavailable in this environment."
    )
    return AssuranceCheckResult(
        spec.name,
        spec.kind,
        status,
        spec.path,
        max(0, round((time.perf_counter() - started) * 1000)),
        summary,
        evidence,
        tuple(findings),
    )


def _slug(value: str) -> str:
    import re

    normalized = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-._")
    return normalized[:48] or "check"


def _run_twinspec_check(
    root: Path,
    spec: AssuranceCheck,
    path: Path,
    *,
    seed: int,
    cases: int | None,
    targets: tuple[str, ...],
    minimize: bool,
    minimize_budget: int,
    max_steps: int,
    compile_timeout: int,
    run_timeout: float,
    compiler: str | None,
) -> AssuranceCheckResult:
    started = time.perf_counter()
    from rifai.twinspec import run_twinspec

    artifact_root = root / ".rifai" / "assurance"
    slug = _slug(spec.name)
    report_path = artifact_root / "twinspec" / f"{slug}.json"
    failures_path = artifact_root / "failures" / slug
    messages: list[str] = []
    result_code = run_twinspec(
        path,
        targets=targets,
        seed=seed,
        cases=cases,
        compiler=compiler,
        compile_timeout=compile_timeout,
        run_timeout=run_timeout,
        max_steps=max_steps,
        minimize=minimize,
        minimize_budget=minimize_budget,
        failures_dir=failures_path,
        json_output=report_path,
        output_fn=messages.append,
    )
    findings: list[AssuranceFinding] = []
    try:
        suite_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        suite_hash = ""
    evidence: dict[str, Any] = {
        "seed": seed,
        "targets": list(targets),
        "suite_sha256": suite_hash,
        "console": messages[-20:],
        "suite_report": _relative(root, report_path),
    }
    suite_report: dict[str, Any] | None = None
    try:
        suite_report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        suite_report = None

    if suite_report is not None:
        properties = suite_report.get("properties", [])
        total_cases = sum(
            item.get("cases", 0) for item in properties if isinstance(item, dict)
        )
        failed_properties = [
            item for item in properties
            if isinstance(item, dict) and not item.get("passed", False)
        ]
        evidence.update({
            "property_count": len(properties),
            "total_cases": total_cases,
            "failed_property_count": len(failed_properties),
            "suite_passed": suite_report.get("passed") is True,
        })
        for item in failed_properties:
            findings.append(_failure(
                "twinspec.property_failed",
                f"Property {item.get('name', '<unnamed>')!r} failed.",
                spec.path,
                failed_cases=item.get("failed_cases", [])[:10],
                failure_artifact=item.get("failure_artifact", ""),
                minimized_source=item.get("minimized_source", ""),
            ))
    else:
        findings.append(_failure(
            "twinspec.report_missing",
            "TwinSpec did not produce a readable JSON report.",
            spec.path,
            console=messages[-20:],
        ))

    if result_code != 0 and not findings:
        findings.append(_failure(
            "twinspec.execution_failed",
            "TwinSpec returned a non-zero status.",
            spec.path,
            return_code=result_code,
            console=messages[-20:],
        ))

    blocked = False
    if result_code != 0 and "native" in targets and not _native_available(compiler):
        failed_cases = [
            case
            for item in (suite_report or {}).get("properties", [])
            if isinstance(item, dict) and not item.get("passed", False)
            for case in item.get("failed_cases", [])
            if isinstance(case, dict)
        ]
        native_only_failure = bool(failed_cases) and all(
            "native compilation failed" in str(case.get("reason", "")).lower()
            for case in failed_cases
        )
        if native_only_failure:
            blocked = True
            findings = [
                item for item in findings if item.code != "twinspec.property_failed"
            ]
            findings.append(AssuranceFinding(
                "twinspec.native_unavailable",
                "blocked",
                "Native target was requested but no compatible C11 compiler is available.",
                spec.path,
                {},
            ))

    passed = result_code == 0 and not findings
    has_errors = any(item.severity == "error" for item in findings)
    status = "PASS" if passed else "FAIL" if has_errors else "BLOCKED" if blocked else "FAIL"
    return AssuranceCheckResult(
        spec.name,
        spec.kind,
        status,
        spec.path,
        max(0, round((time.perf_counter() - started) * 1000)),
        (
            f"{evidence.get('property_count', 0)} property/properties and "
            f"{evidence.get('total_cases', 0)} generated case(s)."
            if status == "PASS"
            else "TwinSpec encountered one or more failing or unavailable checks."
        ),
        evidence,
        tuple(findings),
    )


def _run_schedule_check(
    root: Path,
    spec: AssuranceCheck,
    path: Path,
    *,
    seed: int,
    max_schedules: int | None,
    minimize: bool,
    minimize_budget: int,
) -> AssuranceCheckResult:
    started = time.perf_counter()
    from rifai.concurrency_assurance import ScheduleExplorationError, run_schedule_file

    artifact_root = root / ".rifai" / "assurance" / "schedules"
    report_path = artifact_root / f"{_slug(spec.name)}.json"
    try:
        result = run_schedule_file(
            path,
            seed=seed,
            max_schedules=max_schedules,
            minimize=minimize,
            minimize_budget=minimize_budget,
        )
        report = dict(result.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except (ScheduleExplorationError, OSError, ValueError) as exc:
        finding = _failure(
            "schedule.invalid_or_unavailable",
            f"Schedule exploration could not complete: {exc}",
            spec.path,
        )
        return AssuranceCheckResult(
            spec.name, spec.kind, "FAIL", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            "Schedule scenario was invalid or could not be explored.",
            {}, (finding,),
        )

    summary = report.get("summary", {})
    findings: list[AssuranceFinding] = []
    for item in report.get("findings", []):
        kind = str(item.get("kind", "unknown"))
        findings.append(_failure(
            f"schedule.{kind}",
            str(item.get("message", "Concurrent schedule failure.")),
            spec.path,
            schedule=item.get("schedule", []),
            invariant=item.get("invariant"),
            operation=item.get("operation"),
            blocked_operations=item.get("blocked_operations", []),
            state=item.get("state", {}),
        ))
    blocked = summary.get("status") == "INCOMPLETE"
    if blocked:
        findings.append(AssuranceFinding(
            "schedule.exploration_incomplete",
            "blocked",
            "The configured state/schedule/depth budget was reached; incomplete exploration is not a pass.",
            spec.path,
            {
                "states_visited": summary.get("states_visited", 0),
                "schedules_explored": summary.get("schedules_explored", 0),
                "truncated": summary.get("truncated", False),
            },
        ))
    first_failure = report.get("first_failure")
    evidence = {
        "scenario_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "seed": seed,
        "summary": summary,
        "report_path": _relative(root, report_path),
        "first_failure": first_failure,
    }
    passed = summary.get("status") == "PASS" and not findings
    status = "PASS" if passed else "BLOCKED" if blocked and not any(
        item.severity == "error" for item in findings
    ) else "FAIL"
    return AssuranceCheckResult(
        spec.name,
        spec.kind,
        status,
        spec.path,
        max(0, round((time.perf_counter() - started) * 1000)),
        (
            f"{summary.get('schedules_explored', 0)} schedule(s), "
            f"{summary.get('states_visited', 0)} state(s), "
            f"{summary.get('pruned_branches', 0)} POR branch(es) pruned."
            if passed else "Concurrent schedule exploration found a failure or did not finish its configured bound."
        ),
        evidence,
        tuple(findings),
    )


def _run_record_replay_check(
    root: Path,
    spec: AssuranceCheck,
    path: Path,
) -> AssuranceCheckResult:
    """Execute a Rifa'i fixture, persist its VM trace, and replay it strictly."""
    started = time.perf_counter()
    trace_path = root / ".rifai" / "assurance" / "traces" / f"{_slug(spec.name)}.rtrace"
    policy = CapabilityPolicy.default()

    def failed(code: str, message: str, **details: Any) -> AssuranceCheckResult:
        finding = _failure(code, message, spec.path, **details)
        return AssuranceCheckResult(
            spec.name, spec.kind, "FAIL", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            message, {}, (finding,),
        )

    try:
        raw_source = path.read_bytes()
        source = raw_source.decode("utf-8")
        source_hash = hashlib.sha256(raw_source).hexdigest()
        compilation = Compiler(optimize=True).compile(source, source_name=str(path))
        if not compilation.is_success or compilation.module is None:
            return failed(
                "record_replay.compile_failed",
                "The Record & Replay acceptance fixture did not compile.",
                diagnostics=[item.format(str(path)) for item in compilation.diagnostics],
            )
        module = compilation.module
        verification = BytecodeVerifier().verify(module)
        if not verification.is_valid:
            return failed(
                "record_replay.bytecode_invalid",
                "The Record & Replay fixture emitted bytecode that failed verification.",
                diagnostics=[item.format(str(path)) for item in verification.diagnostics],
            )

        lock_path = next(
            (
                parent / "rifai.lock"
                for parent in path.resolve().parents
                if (parent / "rifai.lock").is_file()
            ),
            None,
        )
        package_lock_hash = (
            hashlib.sha256(lock_path.read_bytes()).hexdigest()
            if lock_path is not None else None
        )
        identity: dict[str, Any] = {
            "source_hash": source_hash,
            "package_lock_hash": package_lock_hash,
            "compiler_version": __version__,
            "runtime_version": __version__,
            "bytecode_version": module.format_version,
            "environment": RuntimeTraceSession.environment_fingerprint(),
            "optimized": True,
            "capability_grants": sorted(policy.grants),
            "file_read_root_hash": None,
            "file_write_root_hash": None,
        }
        program = {
            "filename": path.name,
            "kind": "source",
            "optimized": True,
            "backend": "python-vm",
        }
        recording = RuntimeTraceSession.record(identity, program, redact_sensitive=True)
        recorded_status, recorded_diagnostic, recorded_output = _execute_trace_fixture(
            module, policy, recording
        )
        recording.finish(recorded_status, recorded_diagnostic)
        recording.write(trace_path)
        document = RuntimeTraceSession.read_document(trace_path)

        replay_compilation = Compiler(optimize=True).compile(source, source_name=str(path))
        if not replay_compilation.is_success or replay_compilation.module is None:
            return failed(
                "record_replay.recompile_failed",
                "The Record & Replay fixture could not be recompiled for replay.",
            )
        replay_module = replay_compilation.module
        replay_verification = BytecodeVerifier().verify(replay_module)
        if not replay_verification.is_valid:
            return failed(
                "record_replay.replay_bytecode_invalid",
                "The recompiled replay bytecode failed verification.",
            )
        replay_identity = {**identity, "bytecode_version": replay_module.format_version}
        replay = RuntimeTraceSession.replay(document, replay_identity)
        replay_status, replay_diagnostic, replay_output = _execute_trace_fixture(
            replay_module, policy, replay
        )
        replay.finish(replay_status, replay_diagnostic)

        if (
            replay.divergence is not None
            or recorded_status != replay_status
            or recorded_diagnostic != replay_diagnostic
            or recorded_output != replay_output
        ):
            return failed(
                "record_replay.divergence",
                "Recorded and replayed VM executions did not produce identical output and termination.",
                recorded_status=recorded_status,
                replay_status=replay_status,
                recorded_output=recorded_output,
                replay_output=replay_output,
            )
        if recorded_status != "success":
            return failed(
                "record_replay.fixture_failed",
                "The acceptance fixture must terminate successfully after replay confirmation.",
                runtime_diagnostic=recorded_diagnostic,
            )

        verified_document = RuntimeTraceSession.read_document(trace_path)
        events = verified_document.get("events", [])
        event_kinds = sorted({
            item.get("kind")
            for item in events
            if isinstance(item, dict) and isinstance(item.get("kind"), str)
        })
        trace_bytes = trace_path.read_bytes()
        evidence = {
            "backend": "python-vm",
            "trace_version": verified_document["trace_version"],
            "trace_path": _relative(root, trace_path),
            "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
            "trace_checksum": verified_document["checksum"],
            "event_count": len(events),
            "event_kinds": event_kinds,
            "source_sha256": source_hash,
            "output_sha256": hashlib.sha256(
                json.dumps(recorded_output, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
            "execution_status": recorded_status,
            "replay_confirmed": True,
            "sensitive_data_redaction": True,
        }
        return AssuranceCheckResult(
            spec.name, spec.kind, "PASS", spec.path,
            max(0, round((time.perf_counter() - started) * 1000)),
            (
                f"VM execution replayed identically; {len(events)} logical event(s) "
                "verified with trace integrity and compatibility checks."
            ),
            evidence, (),
        )
    except (OSError, UnicodeDecodeError, ValueError, TraceError, BytecodeValidationError) as exc:
        return failed(
            "record_replay.unavailable_or_invalid",
            f"Record & Replay assurance could not complete: {exc}",
        )


def _execute_trace_fixture(
    module: Any,
    policy: CapabilityPolicy,
    trace: RuntimeTraceSession,
) -> tuple[str, dict[str, Any], list[str]]:
    """Run a verified VM fixture with a stable trace outcome representation."""
    try:
        result = VirtualMachine(capabilities=policy).execute(module, trace=trace)
        return "success", {}, list(result.output)
    except VMRuntimeError as exc:
        return "error", {
            "phase": exc.diagnostic.phase.value,
            "message": exc.diagnostic.message,
        }, []


def _check_result(
    root: Path,
    config: AssuranceConfig,
    spec: AssuranceCheck,
    *,
    targets_override: tuple[str, ...] | None,
    seed_override: int | None,
    cases_override: int | None,
    minimize_override: bool | None,
    compiler: str | None,
    compile_timeout: int,
    run_timeout: float,
    max_steps: int,
) -> AssuranceCheckResult:
    if not spec.enabled:
        return AssuranceCheckResult(
            spec.name, spec.kind, "SKIPPED", spec.path, 0,
            "Check is disabled in the assurance manifest.",
        )
    path = _validate_check_path(root, spec)
    if spec.kind == "language-tests":
        return _run_language_tests(root, spec, path)
    targets = targets_override or spec.targets or config.targets
    seed = seed_override if seed_override is not None else (spec.seed if spec.seed is not None else config.seed)
    cases = cases_override if cases_override is not None else (spec.cases if spec.cases is not None else config.cases)
    if spec.kind == "source":
        return _run_source_check(
            root, spec, path,
            targets=targets,
            compiler=compiler,
            compile_timeout=compile_timeout,
            run_timeout=run_timeout,
            max_steps=max_steps,
        )
    if spec.kind == "record-replay":
        return _run_record_replay_check(root, spec, path)
    if spec.kind == "schedule":
        return _run_schedule_check(
            root, spec, path,
            seed=seed,
            max_schedules=cases,
            minimize=minimize_override if minimize_override is not None else config.minimize,
            minimize_budget=config.minimize_budget,
        )
    return _run_twinspec_check(
        root, spec, path,
        seed=seed,
        cases=cases,
        targets=targets,
        minimize=minimize_override if minimize_override is not None else config.minimize,
        minimize_budget=config.minimize_budget,
        max_steps=max_steps,
        compile_timeout=compile_timeout,
        run_timeout=run_timeout,
        compiler=compiler,
    )


def _safe_environment_text(name: str, *, limit: int = 160) -> str | None:
    value = os.environ.get(name, "").strip()
    if not value or any(ord(character) < 32 for character in value):
        return None
    return value[:limit]


def _report_metadata(
    config: AssuranceConfig,
    *,
    generated_at: str,
    duration_ms: int,
    effective_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    manifest_sha256: str | None = None
    if config.manifest_path is not None:
        try:
            manifest_sha256 = hashlib.sha256(config.manifest_path.read_bytes()).hexdigest()
        except OSError:
            manifest_sha256 = None

    normalized_configuration = {
        "name": config.name,
        "seed": config.seed,
        "targets": list(config.targets),
        "cases": config.cases,
        "minimize": config.minimize,
        "minimize_budget": config.minimize_budget,
        "checks": [
            {
                "name": item.name,
                "kind": item.kind,
                "path": item.path,
                "targets": list(item.targets) if item.targets is not None else None,
                "seed": item.seed,
                "cases": item.cases,
                "enabled": item.enabled,
            }
            for item in config.checks
        ],
    }
    canonical = json.dumps(
        {
            "assurance": normalized_configuration,
            "effective_parameters": dict(effective_parameters),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    configuration_sha256 = hashlib.sha256(canonical).hexdigest()

    commit = _safe_environment_text("GITHUB_SHA", limit=64)
    if commit is not None and not re.fullmatch(r"[0-9a-fA-F]{7,64}", commit):
        commit = None
    git_repository = _safe_environment_text("GITHUB_REPOSITORY")
    if git_repository is not None and not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", git_repository
    ):
        git_repository = None
    git = {
        key: value
        for key, value in {
            "commit": commit,
            "ref": _safe_environment_text("GITHUB_REF_NAME"),
            "repository": git_repository,
        }.items()
        if value is not None
    }

    ci: dict[str, Any] | None = None
    run_id = _safe_environment_text("GITHUB_RUN_ID", limit=32)
    run_attempt = _safe_environment_text("GITHUB_RUN_ATTEMPT", limit=16) or "1"
    if os.environ.get("GITHUB_ACTIONS", "").strip().lower() == "true":
        ci = {
            "provider": "GitHub Actions",
            "run_id": run_id if run_id and run_id.isdigit() else None,
            "run_attempt": run_attempt if run_attempt.isdigit() else "1",
            "workflow": _safe_environment_text("GITHUB_WORKFLOW"),
            "job": _safe_environment_text("GITHUB_JOB"),
            "repository": git_repository,
        }
        server_url = _safe_environment_text("GITHUB_SERVER_URL", limit=200) or "https://github.com"
        if (
            ci["run_id"] is not None
            and git_repository is not None
            and re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", server_url)
        ):
            ci["run_url"] = (
                f"{server_url.rstrip('/')}/{git_repository}/actions/runs/{ci['run_id']}"
            )

    report_id = (
        f"github-actions:{run_id}:{run_attempt}"
        if ci is not None and run_id and run_id.isdigit()
        else uuid.uuid4().hex
    )
    return {
        "generated_at": generated_at,
        "duration_ms": max(0, int(duration_ms)),
        "report_id": report_id,
        "configuration_sha256": configuration_sha256,
        "manifest_sha256": manifest_sha256,
        "effective_parameters": dict(effective_parameters),
        "git": git,
        "ci": ci,
    }


def _report_document(
    config: AssuranceConfig,
    results: Sequence[AssuranceCheckResult],
    *,
    generated_at: str,
    duration_ms: int,
    effective_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    counts = {
        status.lower(): sum(1 for item in results if item.status == status)
        for status in ("PASS", "FAIL", "BLOCKED", "SKIPPED")
    }
    return {
        "format": REPORT_FORMAT,
        "tool": "Rifa'i Assurance Engine",
        "tool_version": __version__,
        "project": {
            "name": config.name,
            "root_name": config.root.name,
            "manifest": _relative(config.root, config.manifest_path),
        },
        "environment": {
            "python_version": platform.python_version(),
            "python_implementation": platform.python_implementation(),
            "platform": platform.platform(),
        },
        "configuration": {
            "seed": config.seed,
            "targets": list(config.targets),
            "cases_override": config.cases,
            "minimize": config.minimize,
            "minimize_budget": config.minimize_budget,
        },
        "metadata": _report_metadata(
            config,
            generated_at=generated_at,
            duration_ms=duration_ms,
            effective_parameters=effective_parameters,
        ),
        "summary": {
            "status": (
                "FAIL" if counts["fail"] > 0
                else "BLOCKED" if counts["blocked"] > 0
                else "SKIPPED" if results and counts["skipped"] == len(results)
                else "PASS"
            ),
            "total": len(results),
            **counts,
            "duration_ms": max(0, int(duration_ms)),
        },
        "checks": [
            {
                **asdict(item),
                "findings": [asdict(finding) for finding in item.findings],
            }
            for item in results
        ],
    }


def _markdown_escape(value: Any) -> str:
    text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    special = "\\" + chr(96) + "*_{}[]()#+-.!|"
    for character in special:
        text = text.replace(character, "\\" + character)
    return text.replace("\r", " ").replace("\n", " ")


def _markdown_cell(value: Any) -> str:
    return _markdown_escape(value)


def _json_code_block(value: Any) -> list[str]:
    rendered = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    longest = max((len(match.group(0)) for match in re.finditer(chr(96) + r"+", rendered)), default=0)
    fence = chr(96) * max(3, longest + 1)
    return [f"{fence}json", rendered, fence]


def validate_report_document(document: Any) -> tuple[str, ...]:
    """Validate the public report contract and its internally consistent totals."""
    errors: list[str] = []
    if not isinstance(document, Mapping):
        return ("The report root must be a JSON object.",)

    # Older reports produced before Phase 52 share the v1 identifier but do not
    # contain provenance metadata. Keep them readable while validating the
    # complete metadata contract whenever it is present.
    required = (
        "format", "tool", "tool_version", "project", "environment",
        "configuration", "summary", "checks",
    )
    for key in required:
        if key not in document:
            errors.append(f"Missing top-level field: {key}.")
    if errors:
        return tuple(errors)
    if document.get("format") != REPORT_FORMAT:
        errors.append(f"Unsupported report format: {document.get('format')!r}.")

    for key in ("project", "environment", "configuration", "summary"):
        if not isinstance(document.get(key), Mapping):
            errors.append(f"Field {key!r} must be a JSON object.")
    metadata = document.get("metadata")
    if metadata is not None and not isinstance(metadata, Mapping):
        errors.append("Field 'metadata' must be a JSON object when present.")
    checks = document.get("checks")
    if not isinstance(checks, list):
        errors.append("Field 'checks' must be a JSON array.")
        return tuple(errors)

    summary = document["summary"]
    statuses = {"PASS", "FAIL", "BLOCKED", "SKIPPED"}
    actual = {status: 0 for status in statuses}
    for index, check in enumerate(checks):
        if not isinstance(check, Mapping):
            errors.append(f"Check #{index + 1} must be a JSON object.")
            continue
        status = check.get("status")
        if not isinstance(status, str) or status not in statuses:
            errors.append(f"Check #{index + 1} has an unsupported status.")
        else:
            actual[status] += 1
        for key in ("name", "kind", "path", "summary"):
            if not isinstance(check.get(key), str):
                errors.append(f"Check #{index + 1} field {key!r} must be a string.")
        duration = check.get("duration_ms")
        if type(duration) is not int or duration < 0:
            errors.append(f"Check #{index + 1} has an invalid duration_ms.")
        if not isinstance(check.get("evidence", {}), Mapping):
            errors.append(f"Check #{index + 1} evidence must be a JSON object.")
        findings = check.get("findings")
        if not isinstance(findings, list):
            errors.append(f"Check #{index + 1} findings must be a JSON array.")
            continue
        for finding_index, finding in enumerate(findings):
            if not isinstance(finding, Mapping):
                errors.append(
                    f"Check #{index + 1} finding #{finding_index + 1} must be a JSON object."
                )
                continue
            for key in ("code", "severity", "message"):
                if not isinstance(finding.get(key), str) or not finding.get(key):
                    errors.append(
                        f"Check #{index + 1} finding #{finding_index + 1} has invalid {key!r}."
                    )

    if not isinstance(summary, Mapping):
        return tuple(errors)
    expected_counts = {
        "total": len(checks),
        "pass": actual["PASS"],
        "fail": actual["FAIL"],
        "blocked": actual["BLOCKED"],
        "skipped": actual["SKIPPED"],
    }
    for key, expected in expected_counts.items():
        if summary.get(key) != expected:
            errors.append(
                f"Summary count {key!r} is inconsistent: expected {expected}, got {summary.get(key)!r}."
            )
    expected_status = (
        "FAIL" if actual["FAIL"] > 0
        else "BLOCKED" if actual["BLOCKED"] > 0
        else "SKIPPED" if checks and actual["SKIPPED"] == len(checks)
        else "PASS"
    )
    if summary.get("status") != expected_status:
        errors.append(
            f"Summary status is inconsistent: expected {expected_status}, got {summary.get('status')!r}."
        )
    summary_duration = summary.get("duration_ms")
    if isinstance(metadata, Mapping):
        if type(summary_duration) is not int or summary_duration < 0:
            errors.append("Summary duration_ms must be a non-negative integer.")
        elif metadata.get("duration_ms") != summary_duration:
            errors.append("Metadata and summary duration_ms values must match.")
    elif summary_duration is not None and (type(summary_duration) is not int or summary_duration < 0):
        errors.append("Legacy summary duration_ms must be a non-negative integer when present.")

    if metadata is None:
        return tuple(errors)
    if not isinstance(metadata, Mapping):
        return tuple(errors)
    generated_at = metadata.get("generated_at")
    if not isinstance(generated_at, str):
        errors.append("Metadata generated_at must be an ISO-8601 string.")
    else:
        try:
            parsed = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timestamp has no timezone")
        except ValueError:
            errors.append("Metadata generated_at must include a valid timezone.")
    if type(metadata.get("duration_ms")) is not int or metadata.get("duration_ms", -1) < 0:
        errors.append("Metadata duration_ms must be a non-negative integer.")
    if not isinstance(metadata.get("report_id"), str) or not metadata.get("report_id"):
        errors.append("Metadata report_id must be a non-empty string.")
    digest = metadata.get("configuration_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        errors.append("Metadata configuration_sha256 must be a lowercase SHA-256 digest.")
    effective_parameters = metadata.get("effective_parameters")
    if not isinstance(effective_parameters, Mapping):
        errors.append("Metadata effective_parameters must be a JSON object.")
    else:
        expected_parameters = {
            "targets", "seed", "cases", "minimize", "compile_timeout_seconds",
            "run_timeout_seconds", "max_steps", "native_compiler_selection",
        }
        missing_parameters = sorted(expected_parameters - set(effective_parameters))
        if missing_parameters:
            errors.append(
                "Metadata effective_parameters is missing: " + ", ".join(missing_parameters) + "."
            )
        targets = effective_parameters.get("targets")
        if (
            not isinstance(targets, list)
            or not targets
            or any(not isinstance(target, str) or target not in SUPPORTED_TARGETS for target in targets)
            or len(set(targets)) != len(targets)
        ):
            errors.append("Metadata effective_parameters.targets must contain unique vm/native targets.")
        if type(effective_parameters.get("seed")) is not int or not 0 <= effective_parameters.get("seed", -1) <= 2**64 - 1:
            errors.append("Metadata effective_parameters.seed must be a valid unsigned 64-bit integer.")
        cases_value = effective_parameters.get("cases")
        if cases_value is not None and (type(cases_value) is not int or cases_value < 1):
            errors.append("Metadata effective_parameters.cases must be null or a positive integer.")
        if type(effective_parameters.get("minimize")) is not bool:
            errors.append("Metadata effective_parameters.minimize must be a boolean.")
        compile_limit = effective_parameters.get("compile_timeout_seconds")
        if type(compile_limit) is not int or compile_limit < 1:
            errors.append("Metadata effective_parameters.compile_timeout_seconds must be positive.")
        run_limit = effective_parameters.get("run_timeout_seconds")
        if isinstance(run_limit, bool) or not isinstance(run_limit, (int, float)) or run_limit <= 0:
            errors.append("Metadata effective_parameters.run_timeout_seconds must be positive.")
        max_steps_value = effective_parameters.get("max_steps")
        if type(max_steps_value) is not int or max_steps_value < 1:
            errors.append("Metadata effective_parameters.max_steps must be positive.")
        compiler_selection = effective_parameters.get("native_compiler_selection")
        if not isinstance(compiler_selection, str) or compiler_selection not in {"explicit", "environment", "auto-detect"}:
            errors.append("Metadata effective_parameters.native_compiler_selection is unsupported.")
        compiler_identity = effective_parameters.get("native_compiler_identity")
        if "native_compiler_identity" in effective_parameters and compiler_identity is not None and (
            not isinstance(compiler_identity, Mapping)
            or not isinstance(compiler_identity.get("executable"), str)
            or not compiler_identity.get("executable")
            or not isinstance(compiler_identity.get("resolved_path"), str)
            or not compiler_identity.get("resolved_path")
            or not isinstance(compiler_identity.get("version"), str)
            or not compiler_identity.get("version")
        ):
            errors.append(
                "Metadata effective_parameters.native_compiler_identity must be null or contain executable, resolved_path, and version."
            )

    manifest_digest = metadata.get("manifest_sha256")
    if manifest_digest is not None and (
        not isinstance(manifest_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", manifest_digest)
    ):
        errors.append("Metadata manifest_sha256 must be null or a lowercase SHA-256 digest.")
    if not isinstance(metadata.get("git"), Mapping):
        errors.append("Metadata git must be a JSON object.")
    if metadata.get("ci") is not None and not isinstance(metadata.get("ci"), Mapping):
        errors.append("Metadata ci must be null or a JSON object.")
    return tuple(errors)


def render_text(document: Mapping[str, Any]) -> str:
    project = document["project"]
    summary = document["summary"]
    metadata = document.get("metadata", {})
    lines = [
        f"Rifa'i Assurance — {summary['status']}",
        f"Project: {project['name']}",
        f"Checks: {summary['total']} total | {summary['pass']} passed | "
        f"{summary['fail']} failed | {summary['blocked']} blocked | {summary['skipped']} skipped",
    ]
    if "duration_ms" in summary:
        lines.append(f"Duration: {summary['duration_ms']} ms")
    if isinstance(metadata, Mapping):
        if metadata.get("generated_at"):
            lines.append(f"Generated: {metadata['generated_at']}")
        if metadata.get("report_id"):
            lines.append(f"Report ID: {metadata['report_id']}")
    lines.append("")
    for check in document["checks"]:
        lines.append(f"{check['status']:<7} {check['name']} ({check['kind']}) — {check['summary']}")
        if check["path"]:
            lines.append(f"        {check['path']}")
        for finding in check["findings"]:
            location = f" [{finding['path']}]" if finding.get("path") else ""
            lines.append(f"        {finding['severity'].upper()}: {finding['code']}{location}: {finding['message']}")
    return "\n".join(lines) + "\n"


def render_markdown(document: Mapping[str, Any]) -> str:
    project = document.get("project", {})
    summary = document.get("summary", {})
    configuration = document.get("configuration", {})
    environment = document.get("environment", {})
    metadata = document.get("metadata", {})
    counts = {
        "total": summary.get("total", 0),
        "pass": summary.get("pass", 0),
        "fail": summary.get("fail", 0),
        "blocked": summary.get("blocked", 0),
        "skipped": summary.get("skipped", 0),
    }
    tick = chr(96)
    lines = [
        f"# Rifa'i Assurance Report — {_markdown_escape(summary.get('status', 'UNKNOWN'))}",
        "",
        f"**Project:** {_markdown_escape(project.get('name', 'Unknown project'))}  ",
        f"**Tool version:** {_markdown_escape(document.get('tool_version', 'unknown'))}  ",
        f"**Checks:** {counts['total']} total · {counts['pass']} passed · "
        f"{counts['fail']} failed · {counts['blocked']} blocked · {counts['skipped']} skipped",
    ]
    if summary.get("duration_ms") is not None:
        lines.append(f"**Duration:** {summary['duration_ms']} ms")
    if isinstance(metadata, Mapping) and metadata.get("generated_at"):
        lines.append(f"**Generated:** {_markdown_escape(metadata['generated_at'])}")
    lines.extend(["", "## Checks", ""])
    lines.extend([
        "| Status | Check | Kind | Path | Duration | Summary |",
        "|---|---|---|---|---:|---|",
    ])
    for check in document.get("checks", []):
        lines.append(
            "| " + " | ".join(
                _markdown_cell(check.get(key, ""))
                for key in ("status", "name", "kind", "path")
            ) + f" | {check.get('duration_ms', 0)} ms | "
            + _markdown_cell(check.get("summary", "")) + " |"
        )

    for index, check in enumerate(document.get("checks", []), start=1):
        lines.extend([
            "",
            f"### {index}. {_markdown_escape(check.get('name', 'Unnamed check'))}",
            "",
            f"- **Status:** {_markdown_escape(check.get('status', 'UNKNOWN'))}",
            f"- **Kind:** {_markdown_escape(check.get('kind', 'unknown'))}",
            f"- **Path:** {_markdown_escape(check.get('path', ''))}",
            f"- **Duration:** {check.get('duration_ms', 0)} ms",
            f"- **Result:** {_markdown_escape(check.get('summary', ''))}",
        ])
        evidence = check.get("evidence", {})
        if evidence:
            lines.extend(["", "**Evidence**", ""])
            lines.extend(_json_code_block(evidence))
        findings = check.get("findings", [])
        if findings:
            lines.extend(["", "**Findings**", ""])
            for finding in findings:
                path = finding.get("path") or check.get("path", "")
                lines.append(
                    f"- **{_markdown_escape(finding.get('severity', 'unknown').upper())}** "
                    f"{tick}{_markdown_escape(finding.get('code', 'unknown'))}{tick} "
                    f"({_markdown_escape(path)}): {_markdown_escape(finding.get('message', ''))}"
                )
                details = finding.get("details")
                if details:
                    lines.extend(["", "  Details:", ""])
                    lines.extend("  " + item for item in _json_code_block(details))

    lines.extend(["", "## Reproducibility", ""])
    targets = configuration.get("targets", [])
    target_text = ", ".join(str(item) for item in targets) if isinstance(targets, list) else str(targets)
    lines.append(f"- Seed: {tick}{configuration.get('seed', 'unspecified')}{tick}; targets: {tick}{target_text}{tick}.")
    lines.append(
        f"- Python: {tick}{environment.get('python_version', 'unknown')}{tick} "
        f"({environment.get('python_implementation', 'unknown')}) on {tick}{environment.get('platform', 'unknown')}{tick}."
    )
    if isinstance(metadata, Mapping):
        if metadata.get("report_id"):
            lines.append(f"- Report ID: {tick}{metadata['report_id']}{tick}.")
        if metadata.get("configuration_sha256"):
            lines.append(f"- Configuration SHA-256: {tick}{metadata['configuration_sha256']}{tick}.")
        if metadata.get("manifest_sha256"):
            lines.append(f"- Manifest SHA-256: {tick}{metadata['manifest_sha256']}{tick}.")
        if metadata.get("git"):
            git = metadata["git"]
            lines.append(
                f"- Revision: {tick}{git.get('commit', 'unknown')}{tick} "
                f"({git.get('ref', 'unknown')}; {git.get('repository', 'unknown')})."
            )
        ci = metadata.get("ci")
        if isinstance(ci, Mapping):
            label = f"{ci.get('provider', 'CI')} run {ci.get('run_id', 'unknown')}"
            if ci.get("run_attempt"):
                label += f", attempt {ci['run_attempt']}"
            if ci.get("run_url"):
                label += f": {ci['run_url']}"
            lines.append(f"- CI: {_markdown_escape(label)}.")
    return "\n".join(lines) + "\n"


def _write_report(path: Path, content: str) -> None:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise


def run_assurance(
    target: str | Path = ".",
    *,
    manifest: str | Path | None = None,
    targets: str | Sequence[str] | None = None,
    seed: int | None = None,
    cases: int | None = None,
    minimize: bool | None = None,
    compiler: str | None = None,
    compile_timeout: int = 120,
    run_timeout: float = 10.0,
    max_steps: int = 1_000_000,
    output_format: str = "text",
    output_path: str | Path | None = None,
    output_fn: Callable[[str], None] = print,
) -> int:
    """Run all configured/discovered assurance checks and emit one report.

    Exit codes: 0 = pass, 1 = failed assurance check, 2 = invalid invocation
    or one or more explicitly requested checks blocked by the environment.
    """
    if output_format not in {"text", "json", "markdown"}:
        output_fn("Assurance configuration error: format must be text, json, or markdown.")
        return 2
    try:
        if seed is not None:
            _seed_value(seed)
        if cases is not None:
            _positive_int(cases, "case override", maximum=10_000)
        if type(compile_timeout) is not int or compile_timeout < 1:
            raise AssuranceError("compile_timeout must be a positive integer.")
        if isinstance(run_timeout, bool) or not isinstance(run_timeout, (int, float)) or run_timeout <= 0:
            raise AssuranceError("run_timeout must be a positive number.")
        if type(max_steps) is not int or max_steps < 1:
            raise AssuranceError("max_steps must be a positive integer.")
        config = load_assurance_config(target, manifest=manifest)
        target_override = parse_targets(targets) if targets is not None else None
    except AssuranceError as exc:
        output_fn(f"Assurance configuration error: {exc}")
        return 2

    run_started = time.perf_counter()
    results: list[AssuranceCheckResult] = []
    for spec in config.checks:
        try:
            result = _check_result(
                config.root,
                config,
                spec,
                targets_override=target_override,
                seed_override=seed,
                cases_override=cases,
                minimize_override=minimize,
                compiler=compiler,
                compile_timeout=compile_timeout,
                run_timeout=float(run_timeout),
                max_steps=max_steps,
            )
        except (AssuranceError, OSError, ValueError) as exc:
            result = AssuranceCheckResult(
                spec.name,
                spec.kind,
                "FAIL",
                spec.path,
                0,
                "Assurance check could not be completed.",
                {},
                (_failure("assurance.check_error", str(exc), spec.path),),
            )
        results.append(result)

    generated_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    duration_ms = max(0, round((time.perf_counter() - run_started) * 1000))
    selected_targets = target_override or config.targets
    native_compiler_identity: dict[str, str] | None = None
    if "native" in selected_targets:
        try:
            compiler_command = NativeCompiler._resolve_compiler(compiler)
            compiler_executable = compiler_command[0]
            resolved_executable = shutil.which(compiler_executable) or compiler_executable
            native_compiler_identity = {
                "executable": Path(compiler_executable).name,
                "resolved_path": str(Path(resolved_executable).resolve()),
                "version": NativeCompiler._compiler_version(compiler_command),
            }
        except (NativeBackendError, OSError, ValueError):
            # Backend checks will report BLOCKED/FAIL; provenance must not
            # conceal or replace their actionable findings.
            native_compiler_identity = None
    effective_parameters = {
        "targets": list(selected_targets),
        "seed": seed if seed is not None else config.seed,
        "cases": cases if cases is not None else config.cases,
        "minimize": minimize if minimize is not None else config.minimize,
        "compile_timeout_seconds": compile_timeout,
        "run_timeout_seconds": float(run_timeout),
        "max_steps": max_steps,
        "native_compiler_selection": (
            "explicit" if compiler else "environment" if os.environ.get("CC") else "auto-detect"
        ),
        "native_compiler_identity": native_compiler_identity,
    }
    document = _report_document(
        config,
        results,
        generated_at=generated_at,
        duration_ms=duration_ms,
        effective_parameters=effective_parameters,
    )
    if output_format == "json":
        rendered = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    elif output_format == "markdown":
        rendered = render_markdown(document)
    else:
        rendered = render_text(document)

    if output_path is None:
        output_fn(rendered.rstrip("\n"))
    else:
        try:
            _write_report(Path(output_path), rendered)
        except OSError as exc:
            output_fn(f"Could not write assurance report {output_path}: {exc}")
            return 2
        output_fn(render_text(document).rstrip("\n"))
        output_fn(f"Report written: {Path(output_path)}")

    summary = document["summary"]
    if summary["fail"] > 0:
        return 1
    if summary["blocked"] > 0 or summary["status"] == "SKIPPED":
        return 2
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Standalone entrypoint for the Rifa'i Assurance Engine."""
    parser = argparse.ArgumentParser(
        prog="rifai-assure",
        description="Run unified compiler, test, schedule, and record/replay assurance checks.",
    )
    parser.add_argument("path", nargs="?", type=Path, default=Path("."))
    parser.add_argument("--manifest", type=Path, help=f"Use a project-local {MANIFEST_NAME}.")
    parser.add_argument("--targets", help="Override execution targets: vm,native.")
    parser.add_argument("--seed", type=int, help="Override the deterministic property-test seed.")
    parser.add_argument("--cases", type=int, help="Override TwinSpec case counts.")
    parser.add_argument("--no-minimize", action="store_true", help="Disable failure shrinking.")
    parser.add_argument("--compiler", help="C compiler command for Native C11 checks.")
    parser.add_argument("--compile-timeout", type=int, default=120)
    parser.add_argument("--run-timeout", type=float, default=10.0)
    parser.add_argument("--max-steps", type=int, default=1_000_000)
    parser.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    parser.add_argument("-o", "--output", type=Path, help="Write the report to this path.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    return run_assurance(
        args.path,
        manifest=args.manifest,
        targets=args.targets,
        seed=args.seed,
        cases=args.cases,
        minimize=False if args.no_minimize else None,
        compiler=args.compiler,
        compile_timeout=args.compile_timeout,
        run_timeout=args.run_timeout,
        max_steps=args.max_steps,
        output_format=args.format,
        output_path=args.output,
    )


if __name__ == "__main__":
    raise SystemExit(main())
