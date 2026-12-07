from __future__ import annotations

from pathlib import Path
import tomllib

from scripts.production_acceptance import (
    Finding,
    _is_attested,
    _license_is_declared,
    _tag_matches,
    collect_findings,
    release_ready,
)

ROOT = Path(__file__).resolve().parents[2]


def test_repository_audit_has_no_internal_integrity_failures() -> None:
    findings = collect_findings(ROOT, env={})
    failures = [item for item in findings if item.status == "FAIL"]
    assert not failures, failures
    statuses = {item.key: item.status for item in findings}
    assert statuses["quality.phase53_consolidation"] == "PASS"
    assert statuses["quality.phase54_effects_capabilities"] == "PASS"
    assert statuses["quality.phase55_structured_concurrency"] == "PASS"
    assert statuses["quality.phase56_actor_runtime_isolation"] == "PASS"
    assert statuses["quality.phase59_concurrency_assurance"] == "PASS"
    assert statuses["quality.phase60_unified_assurance"] == "PASS"
    assert statuses["compatibility.feature_freeze"] == "PASS"
    assert statuses["quality.regression_suites"] == "PASS"


def test_repository_audit_exposes_unresolved_owner_gates() -> None:
    findings = collect_findings(ROOT, env={})
    statuses = {item.key: item.status for item in findings}

    assert statuses["release.license"] == "PASS"
    assert statuses["owner.pypi_project_ownership"] == "PENDING"
    assert statuses["owner.pypi_trusted_publisher"] == "PENDING"
    assert statuses["owner.vscode_marketplace"] == "PENDING"
    assert statuses["owner.main_branch_protection"] == "PENDING"
    assert statuses["owner.local_acceptance"] == "PENDING"
    assert not release_ready(findings)


def test_release_tag_must_match_the_exact_package_version() -> None:
    assert _tag_matches("0.48.0", "v0.48.0")
    assert not _tag_matches("0.48.0", "0.48.0")
    assert not _tag_matches("0.48.0", "v1.0.0")
    assert _tag_matches("0.48.0", None)


def test_distribution_license_requires_pep639_metadata_and_matching_file(tmp_path: Path) -> None:
    (tmp_path / "LICENSE").write_text("Selected license text", encoding="utf-8")

    assert not _license_is_declared({}, tmp_path)
    assert not _license_is_declared({"license": "MIT"}, tmp_path)
    assert _license_is_declared(
        {"license": "MIT", "license-files": ["LICENSE"]},
        tmp_path,
    )
    assert not _license_is_declared(
        {"license": "MIT", "license-files": ["COPYING"]},
        tmp_path,
    )
    assert not _license_is_declared(
        {"license": "MIT", "license-files": ["../LICENSE"]},
        tmp_path,
    )
    assert not _license_is_declared(
        {"license": "MIT", "license-files": ["LICENSE"]},
        tmp_path / "missing",
    )


def test_python_package_declares_mit_using_pep639() -> None:
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = metadata["project"]
    build_system = metadata["build-system"]

    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert "setuptools>=77.0.3" in build_system["requires"]

    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License")
    assert "Copyright (c) 2026 Abdelrahman El-Harouny" in license_text


def test_external_attestation_requires_explicit_true_value() -> None:
    assert _is_attested({"RIFAI_MAIN_PROTECTION_ENABLED": "true"}, "RIFAI_MAIN_PROTECTION_ENABLED")
    assert _is_attested({"RIFAI_MAIN_PROTECTION_ENABLED": " TRUE "}, "RIFAI_MAIN_PROTECTION_ENABLED")
    assert not _is_attested({"RIFAI_MAIN_PROTECTION_ENABLED": "yes"}, "RIFAI_MAIN_PROTECTION_ENABLED")
    assert not _is_attested({}, "RIFAI_MAIN_PROTECTION_ENABLED")


def test_release_readiness_requires_every_gate_to_pass() -> None:
    assert release_ready([Finding("metadata", "PASS", "repository", "ok")])
    assert not release_ready(
        [
            Finding("metadata", "PASS", "repository", "ok"),
            Finding("license", "BLOCKED", "owner", "pending"),
        ]
    )
