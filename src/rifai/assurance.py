"""Unified project assurance runner for the Rifa'i language toolchain.

The assurance layer composes existing compiler, bytecode, VM, native, golden
language-test, and TwinSpec facilities. It deliberately does not change source
syntax, bytecode, runtime semantics, or package formats.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from rifai import __version__
from rifai.bytecode.verifier import BytecodeVerifier
from rifai.compiler import Compiler
from rifai.native import NativeBackendError, NativeCompiler
from rifai.testing import discover_tests, run_language_test
from rifai.vm.machine import VirtualMachine
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


MANIFEST_NAME = "rifai-assurance.toml"
REPORT_FORMAT = "rifai.assurance.report.v1"
SUPPORTED_CHECKS = frozenset({"language-tests", "source", "twinspec"})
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
            if kind == "language-tests":
                raise AssuranceError(f"Check {check_name!r}: targets are not valid for language-tests.")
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


def _discover_config(root: Path, requested: Path) -> AssuranceConfig:
    checks: list[AssuranceCheck] = []
    if requested.is_file():
        if requested.name.endswith(".twinspec.toml"):
            checks.append(AssuranceCheck(requested.name, "twinspec", requested.relative_to(root).as_posix()))
        elif requested.suffix.lower() == ".rif":
            checks.append(AssuranceCheck(requested.name, "source", requested.relative_to(root).as_posix()))
        else:
            raise AssuranceError("Assurance target must be a project directory, .rif file, or *.twinspec.toml file.")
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
            "a tests/language directory, a TwinSpec suite, or pass a .rif file."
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


def _report_document(
    config: AssuranceConfig,
    results: Sequence[AssuranceCheckResult],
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
        "summary": {
            "status": (
                "FAIL" if counts["fail"] > 0
                else "BLOCKED" if counts["blocked"] > 0
                else "SKIPPED" if results and counts["skipped"] == len(results)
                else "PASS"
            ),
            "total": len(results),
            **counts,
        },
        "checks": [
            {
                **asdict(item),
                "findings": [asdict(finding) for finding in item.findings],
            }
            for item in results
        ],
    }


def render_text(document: Mapping[str, Any]) -> str:
    project = document["project"]
    summary = document["summary"]
    lines = [
        f"Rifa'i Assurance — {summary['status']}",
        f"Project: {project['name']}",
        f"Checks: {summary['total']} total | {summary['pass']} passed | "
        f"{summary['fail']} failed | {summary['blocked']} blocked | {summary['skipped']} skipped",
        "",
    ]
    for check in document["checks"]:
        lines.append(f"{check['status']:<7} {check['name']} ({check['kind']}) — {check['summary']}")
        if check["path"]:
            lines.append(f"        {check['path']}")
        for finding in check["findings"]:
            location = f" [{finding['path']}]" if finding["path"] else ""
            lines.append(f"        {finding['severity'].upper()}: {finding['code']}{location}: {finding['message']}")
    return "\n".join(lines) + "\n"


def render_markdown(document: Mapping[str, Any]) -> str:
    project = document["project"]
    summary = document["summary"]
    lines = [
        f"# Rifa'i Assurance Report — {summary['status']}",
        "",
        f"**Project:** {project['name']}  ",
        f"**Tool:** {document['tool_version']}  ",
        f"**Checks:** {summary['total']} total · {summary['pass']} passed · "
        f"{summary['fail']} failed · {summary['blocked']} blocked · {summary['skipped']} skipped",
        "",
        "## Checks",
        "",
        "| Status | Check | Kind | Path | Summary |",
        "|---|---|---|---|---|",
    ]
    for check in document["checks"]:
        summary_text = str(check["summary"]).replace("|", "\\|")
        lines.append(
            f"| {check['status']} | {check['name']} | {check['kind']} | "
            f"{check['path']} | {summary_text} |"
        )
    findings = [
        (check, finding)
        for check in document["checks"]
        for finding in check["findings"]
    ]
    if findings:
        lines.extend(["", "## Findings", ""])
        for check, finding in findings:
            lines.append(
                f"- **{finding['severity'].upper()} \`{finding['code']}\`** "
                f"in \`{finding['path'] or check['path']}\`: {finding['message']}"
            )
    lines.extend(["", "## Reproducibility", ""])
    configuration = document["configuration"]
    lines.append(
        f"- Seed: \`{configuration['seed']}\`; targets: \`{', '.join(configuration['targets'])}\`."
    )
    lines.append(f"- Python: \`{document['environment']['python_version']}\` on \`{document['environment']['platform']}\`.")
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

    document = _report_document(config, results)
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
        description="Run unified compiler, language-test, and TwinSpec assurance checks.",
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
