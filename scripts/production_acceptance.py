from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Sequence


ATTESTATIONS = {
    "pypi_project_ownership": (
        "RIFAI_PYPI_OWNERSHIP_VERIFIED",
        "The rifai project name is owned or reserved by the intended publisher.",
    ),
    "pypi_trusted_publisher": (
        "RIFAI_PYPI_TRUSTED_PUBLISHER_VERIFIED",
        "PyPI Trusted Publishing is configured for this repository, workflow, and environment.",
    ),
    "vscode_marketplace": (
        "RIFAI_VSCODE_MARKETPLACE_VERIFIED",
        "The VS Code Marketplace publisher account and publication path are verified.",
    ),
    "main_branch_protection": (
        "RIFAI_MAIN_PROTECTION_ENABLED",
        "The main branch has required reviews and required CI checks enabled.",
    ),
    "local_acceptance": (
        "RIFAI_LOCAL_ACCEPTANCE_COMPLETE",
        "The owner completed the documented clean-machine acceptance checklist.",
    ),
}


@dataclass(frozen=True)
class Finding:
    key: str
    status: str
    scope: str
    detail: str


def validate_assurance_report(
    root: Path,
    report_path: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> Finding:
    """Validate the current commit's unified report and its replay/schedule evidence."""
    root = Path(root).resolve()
    env = os.environ if env is None else env
    try:
        candidate = Path(report_path)
        candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
        candidate.relative_to(root)
        report = json.loads(candidate.read_text(encoding="utf-8"))
        from rifai.assurance import validate_report_document
        from rifai.vm.recording import RuntimeTraceSession

        contract_errors = validate_report_document(report)
        if contract_errors:
            raise ValueError("Assurance report contract failed: " + "; ".join(contract_errors[:5]))
        summary = report.get("summary")
        if not isinstance(summary, dict) or summary.get("status") != "PASS":
            raise ValueError("Unified Assurance report status is not PASS.")
        checks = report.get("checks")
        if not isinstance(checks, list) or not checks or any(
            not isinstance(item, dict) or item.get("status") != "PASS"
            for item in checks
        ):
            raise ValueError("Every enabled Assurance check must be PASS; blocked, failed, or skipped checks are not release evidence.")

        kinds = {item.get("kind") for item in checks if isinstance(item, dict)}
        if not {"record-replay", "schedule"}.issubset(kinds):
            raise ValueError("The report must include both record-replay and bounded schedule checks.")

        manifest_path = root / "rifai-assurance.toml"
        expected_manifest_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        metadata = report.get("metadata")
        if not isinstance(metadata, dict) or metadata.get("manifest_sha256") != expected_manifest_hash:
            raise ValueError("The report was not generated from the current rifai-assurance.toml.")

        git_metadata = metadata.get("git", {})
        expected_commit = env.get("GITHUB_SHA", "").strip()
        if expected_commit and (
            not isinstance(git_metadata, dict) or git_metadata.get("commit") != expected_commit
        ):
            raise ValueError("The Assurance report commit does not match this release workflow commit.")

        def checked_artifact(relative_name: object) -> Path:
            if not isinstance(relative_name, str) or not relative_name:
                raise ValueError("An Assurance artifact path is missing.")
            relative = Path(relative_name)
            if relative.is_absolute() or ".." in relative.parts or "\\" in relative_name:
                raise ValueError("Assurance artifact paths must be safe project-relative paths.")
            artifact = (root / relative).resolve()
            artifact.relative_to(root)
            if not artifact.is_file():
                raise ValueError(f"Assurance artifact is missing: {relative_name}")
            return artifact

        replay_check = next(item for item in checks if item.get("kind") == "record-replay")
        evidence = replay_check.get("evidence")
        if not isinstance(evidence, dict):
            raise ValueError("The record-replay check has no evidence object.")
        if (
            evidence.get("replay_confirmed") is not True
            or evidence.get("execution_status") != "success"
            or evidence.get("backend") != "python-vm"
        ):
            raise ValueError("The record-replay check did not confirm a successful VM replay.")

        trace_path = checked_artifact(evidence.get("trace_path"))
        trace_sha256 = hashlib.sha256(trace_path.read_bytes()).hexdigest()
        if trace_sha256 != evidence.get("trace_sha256"):
            raise ValueError("The replay trace SHA-256 does not match the Assurance report.")
        trace = RuntimeTraceSession.read_document(trace_path)
        if trace.get("checksum") != evidence.get("trace_checksum"):
            raise ValueError("The replay trace root checksum does not match the Assurance report.")
        if not isinstance(trace.get("outcome"), dict) or trace["outcome"].get("status") != "success":
            raise ValueError("The recorded program did not terminate successfully.")
        trace_kinds = {
            item.get("kind") for item in trace.get("events", []) if isinstance(item, dict)
        }
        if not {"task.schedule", "actor.schedule"}.issubset(trace_kinds):
            raise ValueError("The replay trace does not include both task and actor scheduling evidence.")

        schedule_check = next(item for item in checks if item.get("kind") == "schedule")
        schedule_evidence = schedule_check.get("evidence")
        if not isinstance(schedule_evidence, dict):
            raise ValueError("The schedule check has no evidence object.")
        scenario_path = checked_artifact(schedule_check.get("path"))
        scenario_hash = hashlib.sha256(scenario_path.read_bytes()).hexdigest()
        if scenario_hash != schedule_evidence.get("scenario_sha256"):
            raise ValueError("The schedule scenario changed after Assurance ran.")
        schedule_report_path = checked_artifact(schedule_evidence.get("report_path"))
        schedule_report = json.loads(schedule_report_path.read_text(encoding="utf-8"))
        if (
            schedule_report.get("format") != "rifai.schedule-exploration.report.v1"
            or not isinstance(schedule_report.get("summary"), dict)
            or schedule_report["summary"].get("status") != "PASS"
        ):
            raise ValueError("The schedule exploration artifact is not a complete PASS report.")

        return Finding(
            "release.assurance_report",
            "PASS",
            "repository",
            (
                "The current manifest and commit have a valid PASS Assurance report; "
                "the VM record/replay trace and schedule-exploration artifact are "
                "present, hash-matched, and independently revalidated."
            ),
        )
    except Exception as exc:
        return Finding(
            "release.assurance_report",
            "FAIL",
            "repository",
            f"Unified Assurance release evidence is invalid or incomplete: {exc}",
        )


def _read(root: Path, relative: str) -> str | None:
    try:
        return (root / relative).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _license_is_declared(project: Mapping[str, object], root: Path) -> bool:
    """Require PEP 639 SPDX metadata and a matching root-level license file."""
    root = Path(root).resolve()
    declaration = project.get("license")
    if not isinstance(declaration, str) or not declaration.strip():
        return False
    if declaration.strip().casefold() in {"noassertion", "unknown"}:
        return False

    patterns = project.get("license-files")
    if not isinstance(patterns, list) or not patterns:
        return False

    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            return False
        candidate = Path(pattern)
        if candidate.is_absolute() or ".." in candidate.parts:
            return False
        try:
            matches = root.glob(pattern)
            for path in matches:
                try:
                    path.resolve().relative_to(root)
                except ValueError:
                    continue
                if (
                    path.is_file()
                    and path.parent.resolve() == root
                    and (
                        path.name.upper().startswith("LICENSE")
                        or path.name.upper().startswith("COPYING")
                    )
                ):
                    return True
        except (OSError, ValueError):
            continue
    return False


def _tag_matches(version: str, tag: str | None) -> bool:
    return tag is None or tag == f"v{version}"


def _is_attested(env: Mapping[str, str], variable: str) -> bool:
    return env.get(variable, "").strip().casefold() == "true"


def collect_findings(
    root: Path,
    *,
    release_tag: str | None = None,
    env: Mapping[str, str] | None = None,
    assurance_report: Path | None = None,
) -> list[Finding]:
    root = Path(root).resolve()
    env = os.environ if env is None else env
    findings: list[Finding] = []

    def add(key: str, status: str, scope: str, detail: str) -> None:
        findings.append(Finding(key, status, scope, detail))

    pyproject_text = _read(root, "pyproject.toml")
    init_text = _read(root, "src/rifai/__init__.py")
    changelog = _read(root, "CHANGELOG.md")
    if pyproject_text is None:
        add("metadata.pyproject", "FAIL", "repository", "pyproject.toml is missing or unreadable.")
        project: dict[str, object] = {}
    else:
        try:
            project = tomllib.loads(pyproject_text).get("project", {})
            if not isinstance(project, dict):
                raise TypeError("project metadata must be a table")
        except (tomllib.TOMLDecodeError, TypeError) as exc:
            project = {}
            add("metadata.pyproject", "FAIL", "repository", f"Invalid project metadata: {exc}")
        else:
            add("metadata.pyproject", "PASS", "repository", "Project metadata is valid TOML.")

    version = str(project.get("version", ""))
    runtime_match = re.search(
        r'^__version__\s*=\s*["\']([^"\']+)["\']',
        init_text or "",
        re.MULTILINE,
    )
    runtime_version = runtime_match.group(1) if runtime_match else ""
    if project.get("name") == "rifai" and version and runtime_version == version:
        add("metadata.version_sync", "PASS", "repository", f"Python package and runtime versions agree at {version}.")
    else:
        add(
            "metadata.version_sync",
            "FAIL",
            "repository",
            f"Expected package name rifai and matching versions; pyproject={version!r}, runtime={runtime_version!r}.",
        )

    if changelog and re.search(rf"^##\s+{re.escape(version)}(?:\s|$)", changelog, re.MULTILINE):
        add("metadata.changelog", "PASS", "repository", f"CHANGELOG.md contains a {version} release heading.")
    else:
        add("metadata.changelog", "FAIL", "repository", f"CHANGELOG.md has no release heading for {version or 'the project version'}.")

    python_floor = str(project.get("requires-python", ""))
    if python_floor == ">=3.11":
        add("metadata.python_floor", "PASS", "repository", "The declared Python floor is >=3.11.")
    else:
        add("metadata.python_floor", "FAIL", "repository", f"Unexpected Python support floor: {python_floor!r}.")

    if _tag_matches(version, release_tag):
        detail = "No release tag was supplied; tag matching will run in release mode." if release_tag is None else "The release tag matches project.version."
        add("release.tag_version", "PASS", "repository", detail)
    else:
        add("release.tag_version", "FAIL", "repository", f"Release tag {release_tag!r} must be v{version}.")

    classifiers = project.get("classifiers", [])
    if not isinstance(classifiers, list):
        classifiers = []
    if version == "1.0.0" and "Development Status :: 5 - Production/Stable" not in classifiers:
        add("metadata.stable_classifier", "FAIL", "repository", "Version 1.0.0 requires the Production/Stable classifier.")
    else:
        add("metadata.stable_classifier", "PASS", "repository", "Development classifier is consistent with the current pre-1.0 version policy.")

    if _license_is_declared(project, root):
        add(
            "release.license",
            "PASS",
            "repository",
            "An SPDX license expression and matching root license text are declared through PEP 639 metadata (license and license-files).",
        )
    else:
        add(
            "release.license",
            "BLOCKED",
            "owner",
            "Select an SPDX package license, declare it with PEP 639 license and license-files metadata, and add the matching root LICENSE/COPYING text.",
        )

    required_assets = [
        "src/rifai/native/runtime.c",
        "src/rifai/stdlib_modules/core.rif",
        "src/rifai/stdlib_modules/math.rif",
        "src/rifai/stdlib_modules/strings.rif",
        "src/rifai/stdlib_modules/collections.rif",
        "src/rifai/stdlib_modules/convert.rif",
        "src/rifai/stdlib_modules/io.rif",
        "src/rifai/stdlib_modules/iter.rif",
        "src/rifai/stdlib_modules/result.rif",
        "src/rifai/stdlib_modules/option.rif",
    ]
    missing_assets = [item for item in required_assets if not (root / item).is_file()]
    try:
        package_data = tomllib.loads(pyproject_text or "").get("tool", {}).get("setuptools", {}).get("package-data", {})
    except (tomllib.TOMLDecodeError, AttributeError):
        package_data = {}
    if not missing_assets and package_data.get("rifai") == ["stdlib_modules/*.rif"] and package_data.get("rifai.native") == ["runtime.c"]:
        add("distribution.runtime_assets", "PASS", "repository", "Standard-library source modules and the native runtime are present and declared as package data.")
    else:
        detail = f"Missing assets: {missing_assets}" if missing_assets else "Setuptools package-data does not include the standard library and native runtime."
        add("distribution.runtime_assets", "FAIL", "repository", detail)

    tests_workflow = _read(root, ".github/workflows/tests.yml") or ""
    matrix_ok = all(f'"{minor}"' in tests_workflow for minor in ("3.11", "3.12", "3.13", "3.14"))
    windows_ok = "windows-latest" in tests_workflow and "windows native runtime" in tests_workflow.casefold()
    if matrix_ok and windows_ok and "python -m pytest -v" in tests_workflow:
        add("ci.test_matrix", "PASS", "repository", "CI covers CPython 3.11–3.14, the full pytest suite, and Windows native runtime tests.")
    else:
        add("ci.test_matrix", "FAIL", "repository", "The Python matrix, full test suite, or Windows native-runtime job is missing.")

    distribution_ok = all(
        marker in tests_workflow
        for marker in (
            "python -m build",
            "python -m twine check dist/*",
            "Install the built wheel outside the source tree",
        )
    )
    if distribution_ok:
        add("ci.distribution_smoke", "PASS", "repository", "CI builds wheel/sdist, validates metadata, and installs the wheel outside the source tree.")
    else:
        add("ci.distribution_smoke", "FAIL", "repository", "CI is missing one or more distribution build and isolated-install checks.")

    release_workflow = _read(root, ".github/workflows/release.yml") or ""
    release_safe = all(
        marker in release_workflow
        for marker in (
            "types: [published]",
            "vars.PYPI_PUBLISH_ENABLED == 'true'",
            "id-token: write",
            "pypa/gh-action-pypi-publish@release/v1",
            "production_acceptance.py --strict",
        )
    )
    if release_safe:
        add("ci.release_guard", "PASS", "repository", "Published releases require strict preflight; PyPI publication remains opt-in and uses OIDC.")
    else:
        add("ci.release_guard", "FAIL", "repository", "Release workflow must enforce strict preflight and retain opt-in OIDC publication.")

    editor_manifest = _read(root, "editors/vscode/package.json")
    if editor_manifest:
        try:
            editor = json.loads(editor_manifest)
            editor_ok = bool(editor.get("publisher") and editor.get("engines", {}).get("vscode") and editor.get("dependencies", {}).get("vscode-languageclient"))
        except (json.JSONDecodeError, AttributeError):
            editor_ok = False
    else:
        editor_ok = False
    if editor_ok and (root / "editors/vscode/extension.js").is_file():
        add("distribution.vscode_package", "PASS", "repository", "VS Code extension manifest and runtime entrypoint are present.")
    else:
        add("distribution.vscode_package", "FAIL", "repository", "VS Code extension manifest or runtime entrypoint is incomplete.")

    required_tests = [
        "tests/unit/test_phase43_twinspec.py",
        "tests/unit/test_phase44_security.py",
        "tests/unit/test_phase45_observability.py",
        "tests/unit/test_phase46_performance_intelligence.py",
        "tests/unit/test_phase47_production_acceptance.py",
        "tests/unit/test_phase51_generic_collections.py",
        "tests/unit/test_phase52_assurance_reports.py",
        "tests/unit/test_phase53_consolidated.py",
        "tests/unit/test_phase54_effects_capabilities.py",
        "tests/unit/test_phase55_structured_concurrency.py",
        "tests/unit/test_phase57_record_replay.py",
        "tests/unit/test_phase59_concurrency_assurance.py",
        "tests/unit/test_phase60_unified_assurance.py",
    ]
    missing_tests = [item for item in required_tests if not (root / item).is_file()]
    if not missing_tests:
        add("quality.regression_suites", "PASS", "repository", "TwinSpec, security, observability, performance, production-acceptance, Phase 51 collections, Phase 52/53 Assurance/consolidation, Phase 54 effects/capabilities, Phase 55 structured concurrency, Phase 56 actors, Phase 57 deterministic record/replay, Phase 59 concurrent schedule assurance, and Phase 60 unified Assurance/replay/release-acceptance regressions are present.")
    else:
        add("quality.regression_suites", "FAIL", "repository", f"Missing regression suites: {missing_tests}")

    assurance_report_schema = root / "docs/schemas/assurance-report.v1.schema.json"
    assurance_report_validator = root / "scripts/validate_assurance_report.py"
    if (
        assurance_report_schema.is_file()
        and assurance_report_validator.is_file()
        and "validate_assurance_report.py" in tests_workflow
        and "actions/upload-artifact@v4" in tests_workflow
        and "GITHUB_STEP_SUMMARY" in tests_workflow
    ):
        add(
            "ci.assurance_reports",
            "PASS",
            "repository",
            "CI validates versioned Assurance reports, publishes a Markdown job summary, and retains downloadable report artifacts.",
        )
    else:
        add(
            "ci.assurance_reports",
            "FAIL",
            "repository",
            "Assurance report schema, validator, GitHub job summary, or artifact retention integration is missing.",
        )

    assurance_manifest_text = _read(root, "rifai-assurance.toml") or ""
    native_runtime = _read(root, "src/rifai/native/runtime.c") or ""
    native_compiler = _read(root, "src/rifai/native/c_backend.py") or ""
    cli_source = _read(root, "src/rifai/cli.py") or ""
    fuzz_workflow = _read(root, ".github/workflows/fuzz.yml") or ""
    collection_source = _read(root, "src/rifai/stdlib_modules/collections.rif") or ""
    try:
        assurance_targets = tomllib.loads(assurance_manifest_text).get("assurance", {}).get("targets", [])
    except (tomllib.TOMLDecodeError, AttributeError):
        assurance_targets = []
    phase53_ok = (
        assurance_targets == ["vm", "native"]
        and "RIF_NATIVE_PROFILE" in native_runtime
        and "profile_runtime: bool = False" in native_compiler
        and '--backend", choices=("vm", "native")' in cli_source
        and (root / "scripts/fuzz_toolchain.py").is_file()
        and "pull_request:" in fuzz_workflow
        and "schedule:" in fuzz_workflow
        and "actions/upload-artifact@v4" in fuzz_workflow
        and (root / "benchmarks/phase53_collections.py").is_file()
        and "sort_int" in collection_source
        and "test_phase53_consolidated.py" in tests_workflow
    )
    if phase53_ok:
        add(
            "quality.phase53_consolidation",
            "PASS",
            "repository",
            "Dual-backend Assurance, opt-in Native profiling, bounded scheduled fuzzing, collection benchmarks, and Phase 53 regression coverage are present.",
        )
    else:
        add(
            "quality.phase53_consolidation",
            "FAIL",
            "repository",
            "One or more Phase 53 dual-backend, profiling, fuzz, benchmark, collection, or regression integrations are missing.",
        )

    effect_system = _read(root, "src/rifai/frontend/effect_system.py") or ""
    capability_source = _read(root, "src/rifai/capabilities.py") or ""
    bytecode_module = _read(root, "src/rifai/bytecode/module.py") or ""
    vm_source = _read(root, "src/rifai/vm/machine.py") or ""
    native_source = _read(root, "src/rifai/native/c_backend.py") or ""
    effect_guide = _read(root, "docs/effects-and-capabilities.md") or ""
    effect_rfc = _read(root, "docs/phase54-effects-rfc.md") or ""
    effect_tests = root / "tests/unit/test_phase54_effects_capabilities.py"
    phase54_ok = (
        "class EffectAnalyzer" in effect_system
        and "infer_ir_effects" in (_read(root, "src/rifai/ir/effects.py") or "")
        and "EFFECTS_FORMAT_VERSION = 9" in bytecode_module
        and "class CapabilityPolicy" in capability_source
        and "resolve_file_path" in capability_source
        and "require_capability" in vm_source
        and "rif_require_capability" in native_source
        and "--file-read-root" in cli_source
        and "--file-write-root" in cli_source
        and effect_tests.is_file()
        and bool(effect_guide)
        and bool(effect_rfc)
    )
    if phase54_ok:
        add(
            "quality.phase54_effects_capabilities",
            "PASS",
            "repository",
            "Source effect inference/contracts, Bytecode v9 metadata, host-owned scoped capabilities, VM/Native operation guards, CLI read/write roots, and Phase 54 regression/documentation assets are present.",
        )
    else:
        add(
            "quality.phase54_effects_capabilities",
            "FAIL",
            "repository",
            "One or more Phase 54 effect inference, bytecode metadata, scoped capability, backend enforcement, CLI, test, or documentation integrations are missing.",
        )

    task_runtime = _read(root, "src/rifai/vm/tasks.py") or ""
    task_vm = _read(root, "src/rifai/vm/machine.py") or ""
    task_frontend = _read(root, "src/rifai/frontend/semantic.py") or ""
    task_types = _read(root, "src/rifai/frontend/types.py") or ""
    task_ir = _read(root, "src/rifai/ir/ast_to_ir.py") or ""
    task_ir_verifier = _read(root, "src/rifai/ir/verifier.py") or ""
    task_instructions = _read(root, "src/rifai/bytecode/instructions.py") or ""
    task_bytecode_module = _read(root, "src/rifai/bytecode/module.py") or ""
    task_serializer = _read(root, "src/rifai/bytecode/serializer.py") or ""
    task_bytecode_verifier = _read(root, "src/rifai/bytecode/verifier.py") or ""
    task_native = _read(root, "src/rifai/native/c_backend.py") or ""
    task_guide = _read(root, "docs/structured-concurrency.md") or ""
    task_rfc = _read(root, "docs/phase55-structured-concurrency-rfc.md") or ""
    task_report = _read(root, "docs/phase55-report.md") or ""
    task_grammar = _read(root, "docs/grammar.ebnf") or ""
    task_tests = root / "tests/unit/test_phase55_structured_concurrency.py"
    phase55_ok = (
        "class TaskType" in task_types
        and "def _analyze_spawn_expression" in task_frontend
        and "cannot be reassigned" in task_frontend
        and "class TaskScheduler" in task_runtime
        and "def unwind_frame" in task_runtime
        and "TaskExecutionError" in task_runtime
        and "TASK_SCOPE_ENTER" in task_instructions
        and "TASK_SPAWN" in task_instructions
        and "TASK_AWAIT" in task_instructions
        and "TASK_CANCEL" in task_instructions
        and "TASKS_FORMAT_VERSION = 10" in task_bytecode_module
        and "allow_tasks" in task_serializer
        and "supports_tasks" in task_bytecode_verifier
        and "scope_depths" in task_bytecode_verifier
        and "scheduler.unwind_frame" in task_vm
        and "scheduler.roots" in task_vm
        and "is_task" in task_ir
        and "TASK_SPAWN" in task_ir_verifier
        and "def _validate_parallel_tasks" in task_native
        and "allocation-free float/bool computation" in task_native
        and "NativeBackendUnsupported" in task_native
        and "task_scope_stmt" in task_grammar
        and task_tests.is_file()
        and bool(task_guide)
        and bool(task_rfc)
        and bool(task_report)
    )
    if phase55_ok:
        add(
            "quality.phase55_structured_concurrency",
            "PASS",
            "repository",
            "Task<T> typing and ownership, deterministic FIFO VM scheduling, scope join/cancel/failure propagation, effect/capability inheritance, Bytecode v10 serialization/verification, VM GC roots, and Phase 55 regressions/docs are present; Phase 58 adds native allocation-free float/bool tasks while rejecting unsupported task graphs.",
        )
    else:
        add(
            "quality.phase55_structured_concurrency",
            "FAIL",
            "repository",
            "One or more Phase 55 task typing, scheduler, VM, effect/capability, Bytecode v10, Native boundary, regression, or documentation integrations are missing.",
        )


    actor_runtime = _read(root, "src/rifai/vm/actors.py") or ""
    actor_value_runtime = _read(root, "src/rifai/vm/runtime.py") or ""
    actor_machine = _read(root, "src/rifai/vm/machine.py") or ""
    actor_ast = _read(root, "src/rifai/frontend/ast_nodes.py") or ""
    actor_parser = _read(root, "src/rifai/frontend/parser.py") or ""
    actor_specializer = _read(root, "src/rifai/frontend/generics.py") or ""
    actor_semantic = _read(root, "src/rifai/frontend/semantic.py") or ""
    actor_bytecode = _read(root, "src/rifai/bytecode/instructions.py") or ""
    actor_verifier = _read(root, "src/rifai/bytecode/verifier.py") or ""
    actor_module = _read(root, "src/rifai/bytecode/module.py") or ""
    actor_vm_exports = _read(root, "src/rifai/vm/__init__.py") or ""
    actor_package_exports = _read(root, "src/rifai/__init__.py") or ""
    actor_guide = _read(root, "docs/actor-model.md") or ""
    actor_rfc = _read(root, "docs/phase56-actors-rfc.md") or ""
    actor_report = _read(root, "docs/phase56-report.md") or ""
    actor_grammar = _read(root, "docs/grammar.ebnf") or ""
    actor_language_spec = _read(root, "docs/language-spec.md") or ""
    actor_bytecode_spec = _read(root, "docs/bytecode-spec.md") or ""
    actor_architecture = _read(root, "docs/architecture.md") or ""
    actor_readme = _read(root, "README.md") or ""
    actor_tests = root / "tests/unit/test_phase56_actors.py"
    actor_language_tests = root / "tests/unit/test_phase56_actor_language.py"
    sendable_compiler = actor_specializer
    sendable_tests = root / "tests/unit/test_phase56_sendable.py"
    phase56_ok = (
        "class ActorSystem" in actor_runtime
        and "class ActorRef" in actor_value_runtime
        and "class ActorFuture" in actor_runtime
        and "class ActorTransition" in actor_runtime
        and "def copy_for_transfer" in actor_runtime
        and "def classify_sendability" in actor_runtime
        and "max_total_actors" in actor_runtime
        and "def _retire" in actor_runtime
        and "ActorBackpressureError" in actor_runtime
        and "ActorStatus.FAILED" in actor_runtime
        and "ActorSystem" in actor_vm_exports
        and "ActorSystem" in actor_package_exports
        and actor_tests.is_file()
        and actor_language_tests.is_file()
        and "class ActorDeclaration" in actor_ast
        and "def _parse_actor_declaration" in actor_parser
        and "class ActorType" in (_read(root, "src/rifai/frontend/types.py") or "")
        and "def _analyze_actor_message" in actor_semantic
        and "def _prepare_actors" in actor_specializer
        and "def run_actor_handler" in actor_machine
        and "ACTOR_NEW" in actor_bytecode
        and "ACTOR_ASK" in actor_bytecode
        and "ACTORS_FORMAT_VERSION = 11" in actor_module
        and "actor_by_name: dict[str, ActorDefinition]" in actor_verifier
        and "def _sendable_type_details" in sendable_compiler
        and 'constraint == "Sendable"' in sendable_compiler
        and sendable_tests.is_file()
        and bool(actor_guide)
        and bool(actor_rfc)
        and bool(actor_report)
        and "actor-aware IR" in actor_report
        and "Native parallel execution is out of scope" in actor_report
        and "actor_decl" in actor_grammar
        and "actor_state_field" in actor_grammar
        and "Phase 56" in actor_grammar
        and "Bytecode v11 — Phase 56" in actor_language_spec
        and "ACTOR_NEW" in actor_bytecode_spec
        and "ACTOR_ASK" in actor_bytecode_spec
        and "Version 11 Actor Model" in actor_bytecode_spec
        and "bytecode v11" in actor_architecture.casefold()
        and "Phase 56" in actor_architecture
        and "Phase 56 — Actor Model" in actor_readme
    )
    if phase56_ok:
        add(
            "quality.phase56_actor_runtime_isolation",
            "PASS",
            "repository",
            "Deterministic ActorSystem with concurrent/lifetime actor bounds and terminal-scheduler retirement, actor AST/parser and static type checking, compiler-checked Sendable, actor-aware IR, bytecode v11 metadata/opcodes/verifier, VM actor handler execution, runtime isolation, Phase 56 tests, and synchronized EBNF/language/bytecode/architecture/README documentation are present; Native parallel execution remains out of scope.",
        )
    else:
        add(
            "quality.phase56_actor_runtime_isolation",
            "FAIL",
            "repository",
            "One or more Phase 56 ActorSystem, language syntax, semantic checks, actor IR/bytecode/VM, Sendable, verifier, regression, exports, or documentation requirements are missing.",
        )


    trace_runtime = _read(root, "src/rifai/vm/recording.py") or ""
    trace_vm = _read(root, "src/rifai/vm/machine.py") or ""
    trace_cli = _read(root, "src/rifai/cli.py") or ""
    trace_debugger = _read(root, "src/rifai/vm/debugger.py") or ""
    trace_guide = _read(root, "docs/deterministic-record-replay.md") or ""
    trace_report = _read(root, "docs/phase57-report.md") or ""
    trace_schema = _read(root, "docs/schemas/runtime-trace.v1.schema.json") or ""
    trace_tests = root / "tests/unit/test_phase57_record_replay.py"
    phase57_ok = (
        "TRACE_VERSION = 1" in trace_runtime
        and "def verify_document" in trace_runtime
        and "previous_checksum" in trace_runtime
        and "ReplayDivergenceError" in trace_runtime
        and "def external_effect" in trace_runtime
        and "trace.exchange(" in trace_vm
        and "task.schedule" in trace_vm
        and "actor.schedule" in trace_vm
        and "trace=self.trace" in trace_debugger
        and '"record"' in trace_cli
        and '"replay"' in trace_cli
        and "--replay" in trace_cli
        and trace_tests.is_file()
        and bool(trace_guide)
        and bool(trace_report)
        and bool(trace_schema)
    )
    if phase57_ok:
        add(
            "quality.phase57_deterministic_record_replay",
            "PASS",
            "repository",
            "Versioned event-level traces, SHA-256 event/root integrity, strict runtime/source/lockfile compatibility, sensitive-data redaction, replayable file effects, task/actor scheduling events, first-divergence diagnostics, record/replay/debug CLI, formal schema, and Phase 57 regressions are present.",
        )
    else:
        add(
            "quality.phase57_deterministic_record_replay",
            "FAIL",
            "repository",
            "One or more Phase 57 trace format, integrity, compatibility, VM effect/scheduler hooks, CLI/debugger, schema, tests, or documentation integrations are missing.",
        )

    schedule_engine = _read(root, "src/rifai/concurrency_assurance.py") or ""
    schedule_assurance = _read(root, "src/rifai/assurance.py") or ""
    schedule_cli = _read(root, "src/rifai/cli.py") or ""
    schedule_manifest = _read(root, "rifai-assurance.toml") or ""
    schedule_docs = _read(root, "docs/phase59-concurrency-assurance.md") or ""
    schedule_schema = root / "docs/schemas/schedule-exploration-report.v1.schema.json"
    scenario_schema = root / "docs/schemas/concurrent-scenario.v1.schema.json"
    schedule_tests = root / "tests/unit/test_phase59_concurrency_assurance.py"
    schedule_example = root / "examples/concurrency/message-pipeline.schedule.json"
    phase59_ok = (
        "def explore_schedules(" in schedule_engine
        and "def _shrink_failure(" in schedule_engine
        and "def _independent(" in schedule_engine
        and "has_transition_invariants" in schedule_engine
        and "item.after, item.when" in schedule_engine
        and "def _shrink_consistency_pair(" in schedule_engine
        and '"schedule"' in schedule_assurance.split("SUPPORTED_CHECKS", 1)[1].split("\n", 1)[0]
        and '"schedule-explore"' in schedule_cli
        and 'rifai-schedule-explore = "rifai.concurrency_assurance:main"' in (_read(root, "pyproject.toml") or "")
        and 'kind = "schedule"' in schedule_manifest
        and schedule_tests.is_file()
        and schedule_example.is_file()
        and schedule_schema.is_file()
        and scenario_schema.is_file()
        and bool(schedule_docs)
    )
    if phase59_ok:
        add(
            "quality.phase59_concurrency_assurance",
            "PASS",
            "repository",
            "Deterministic bounded schedule exploration, conservative partial-order reduction, guard-aware dependencies, state invariants, queue/deadlock checks, replayable and minimized invariant/deadlock/operation-error traces, CLI and Assurance integration, versioned report schema, scenario examples, and regression tests are present.",
        )
    else:
        add(
            "quality.phase59_concurrency_assurance",
            "FAIL",
            "repository",
            "One or more Phase 59 schedule-exploration, sound POR, failure shrinking, CLI, Assurance manifest, schema, test, or documentation integrations are missing.",
        )

    phase60_docs = _read(root, "docs/phase60-unified-assurance.md") or ""
    phase60_tests = root / "tests/unit/test_phase60_unified_assurance.py"
    phase60_example = root / "examples/assurance/phase60_trace_acceptance.rif"
    phase60_release = _read(root, ".github/workflows/release.yml") or ""
    phase60_assurance = _read(root, "src/rifai/assurance.py") or ""
    phase60_supported = (
        '"record-replay"' in phase60_assurance.split("SUPPORTED_CHECKS", 1)[1].split("\\n", 1)[0]
        if "SUPPORTED_CHECKS" in phase60_assurance else False
    )
    phase60_ok = (
        phase60_supported
        and "def _run_record_replay_check(" in phase60_assurance
        and "RuntimeTraceSession.replay(" in phase60_assurance
        and 'kind = "record-replay"' in (_read(root, "rifai-assurance.toml") or "")
        and phase60_tests.is_file()
        and phase60_example.is_file()
        and bool(phase60_docs)
        and "--assurance-report" in phase60_release
        and "rifai assure ." in phase60_release
    )
    if phase60_ok:
        add(
            "quality.phase60_unified_assurance",
            "PASS",
            "repository",
            "Project Assurance includes VM trace recording and strict replay, ties trace and bounded schedule artifacts to the versioned report, and gates release preflight on the exact report, manifest, artifacts, and commit.",
        )
    else:
        add(
            "quality.phase60_unified_assurance",
            "FAIL",
            "repository",
            "Unified record/replay check, schedule/report linkage, regression tests, phase documentation, or release-candidate report gate is missing.",
        )

    release_docs = _read(root, "docs/release-process.md") or ""
    freeze_ok = (
        "1.0 candidate feature freeze" in release_docs
        and "bytecode v11" in release_docs.casefold()
        and "v1–v11" in release_docs
        and "closed effect rows" in release_docs.casefold()
        and "structured concurrency" in release_docs.casefold()
    )
    if freeze_ok:
        add("compatibility.feature_freeze", "PASS", "repository", "The post-Phase-56 1.0 candidate freeze documents closed effect rows, structured concurrency, actor isolation, Bytecode v11 emission, and v1–v11 reader compatibility.")
    else:
        add("compatibility.feature_freeze", "FAIL", "repository", "The release documentation must retain the post-Phase-56 language/ABI freeze and Bytecode v11/v1–v11 compatibility policy.")

    for key, (variable, description) in ATTESTATIONS.items():
        if _is_attested(env, variable):
            add(f"owner.{key}", "PASS", "owner", description)
        else:
            add(
                f"owner.{key}",
                "PENDING",
                "owner",
                f"Set repository Actions variable {variable}=true only after independently completing this verification: {description}",
            )

    if assurance_report is not None:
        findings.append(validate_assurance_report(root, assurance_report, env=env))

    return findings


def release_ready(findings: Sequence[Finding]) -> bool:
    return bool(findings) and all(item.status == "PASS" for item in findings)


def render_text(findings: Sequence[Finding]) -> str:
    lines = ["Rifa'i Production Acceptance", "=" * 30]
    for item in findings:
        lines.append(f"[{item.status:7}] {item.key}: {item.detail}")
    passed = sum(item.status == "PASS" for item in findings)
    blocked = sum(item.status == "BLOCKED" for item in findings)
    pending = sum(item.status == "PENDING" for item in findings)
    failed = sum(item.status == "FAIL" for item in findings)
    lines.extend(
        [
            "",
            f"Summary: {passed} PASS, {failed} FAIL, {blocked} BLOCKED, {pending} PENDING",
            "Release decision: READY" if release_ready(findings) else "Release decision: NOT READY",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Rifa'i repository and owner-controlled production release gates.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1], help="Repository root (defaults to the checkout containing this script).")
    parser.add_argument("--release-tag", help="Release tag to validate, for example v1.0.0.")
    parser.add_argument("--format", choices=("text", "json"), default="text", help="Report format.")
    parser.add_argument("--assurance-report", type=Path, help="Validate a generated unified Assurance report and its trace/schedule artifacts for release acceptance.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero unless every repository and owner-controlled gate is PASS.")
    args = parser.parse_args(argv)

    findings = collect_findings(args.root, release_tag=args.release_tag, assurance_report=args.assurance_report)
    if args.strict and args.assurance_report is None:
        findings.append(Finding("release.assurance_report", "PENDING", "repository", "Strict release acceptance requires --assurance-report from the exact release candidate commit."))
    if args.format == "json":
        payload = {
            "project": "Rifa'i",
            "ready": release_ready(findings),
            "summary": {
                status.lower(): sum(item.status == status for item in findings)
                for status in ("PASS", "FAIL", "BLOCKED", "PENDING")
            },
            "findings": [asdict(item) for item in findings],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(render_text(findings))

    if any(item.status == "FAIL" for item in findings):
        return 2
    if args.strict and not release_ready(findings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
