from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from scripts.validate_assurance_report import main as validate_report_main
from rifai.assurance import REPORT_FORMAT, render_markdown, run_assurance, validate_report_document


ROOT = Path(__file__).resolve().parents[2]


def _write_project(root: Path) -> None:
    (root / "main.rif").write_text('print("report-ready");\n', encoding="utf-8")
    (root / "rifai-assurance.toml").write_text(
        '[assurance]\nversion = 1\nname = "Phase 52 report test"\n'
        'seed = 73\ntargets = ["vm"]\n\n'
        '[[checks]]\nname = "source report smoke"\nkind = "source"\npath = "main.rif"\n',
        encoding="utf-8",
    )


def _run_report(root: Path, **options) -> dict:
    messages: list[str] = []
    code = run_assurance(root, output_format="json", output_fn=messages.append, **options)
    assert code == 0
    return json.loads(messages[-1])


def test_report_contains_reproducible_provenance_and_ci_metadata(
    tmp_path: Path, monkeypatch
) -> None:
    _write_project(tmp_path)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REF_NAME", "phase52-assurance-ci-project-reports")
    monkeypatch.setenv("GITHUB_REPOSITORY", "abdelrahmanelharouny/Rifa-i")
    monkeypatch.setenv("GITHUB_RUN_ID", "123456789")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Rifa'i CI")
    monkeypatch.setenv("GITHUB_JOB", "assurance")

    report = _run_report(tmp_path)
    metadata = report["metadata"]

    assert report["format"] == REPORT_FORMAT == "rifai.assurance.report.v1"
    assert metadata["generated_at"].endswith("Z")
    assert datetime.fromisoformat(metadata["generated_at"].replace("Z", "+00:00")).tzinfo
    assert metadata["duration_ms"] >= 0
    assert metadata["report_id"] == "github-actions:123456789:2"
    assert len(metadata["configuration_sha256"]) == 64
    assert len(metadata["manifest_sha256"]) == 64
    assert metadata["git"]["commit"] == "a" * 40
    assert metadata["git"]["ref"] == "phase52-assurance-ci-project-reports"
    assert metadata["ci"]["provider"] == "GitHub Actions"
    assert metadata["ci"]["run_url"].endswith("/actions/runs/123456789")
    assert report["summary"]["duration_ms"] == metadata["duration_ms"]
    assert metadata["effective_parameters"]["seed"] == 73
    assert metadata["effective_parameters"]["targets"] == ["vm"]
    assert validate_report_document(report) == ()

    second = _run_report(tmp_path)
    assert second["metadata"]["configuration_sha256"] == metadata["configuration_sha256"]
    assert second["metadata"]["manifest_sha256"] == metadata["manifest_sha256"]
    overridden = _run_report(tmp_path, seed=74)
    assert overridden["metadata"]["configuration_sha256"] != metadata["configuration_sha256"]


def test_markdown_report_includes_per_check_evidence_and_reproducibility() -> None:
    document = {
        "tool_version": "0.53.0",
        "project": {"name": "sample | project", "root_name": "sample", "manifest": "rifai-assurance.toml"},
        "environment": {"python_version": "3.14.0", "python_implementation": "CPython", "platform": "test-platform"},
        "configuration": {"seed": 4, "targets": ["vm"]},
        "metadata": {
            "generated_at": "2026-12-05T12:00:00.000Z",
            "duration_ms": 17,
            "report_id": "local-run",
            "configuration_sha256": "a" * 64,
            "manifest_sha256": "b" * 64,
            "git": {"commit": "c" * 40, "ref": "main", "repository": "owner/repo"},
            "ci": None,
        },
        "summary": {"status": "PASS", "total": 1, "pass": 1, "fail": 0, "blocked": 0, "skipped": 0, "duration_ms": 17},
        "checks": [{
            "name": "source | smoke",
            "kind": "source",
            "status": "PASS",
            "path": "src/main.rif",
            "duration_ms": 12,
            "summary": "source verified",
            "evidence": {"source_sha256": "d" * 64, "bytecode_version": 8, "vm": {"output_lines": 1}},
            "findings": [],
        }],
    }

    markdown = render_markdown(document)
    assert "## Reproducibility" in markdown
    assert "Seed:" in markdown
    assert "source_sha256" in markdown
    assert "bytecode_version" in markdown
    assert "\n**Project:**" in markdown
    assert "\\n" not in markdown
    assert r"sample \| project" in markdown
    assert r"source \| smoke" in markdown


def test_report_validator_detects_inconsistent_summary_counts(tmp_path: Path) -> None:
    _write_project(tmp_path)
    report = _run_report(tmp_path)
    report["summary"]["pass"] = 99

    errors = validate_report_document(report)
    assert any("inconsistent" in item for item in errors)


def test_report_validator_rejects_non_string_status_without_raising(tmp_path: Path) -> None:
    _write_project(tmp_path)
    report = _run_report(tmp_path)
    report["checks"][0]["status"] = {"unexpected": "object"}

    errors = validate_report_document(report)
    assert any("unsupported status" in item for item in errors)


def test_report_validation_script_writes_markdown_from_the_same_json_run(
    tmp_path: Path
) -> None:
    _write_project(tmp_path)
    report_path = tmp_path / "project-report.json"
    markdown_path = tmp_path / "project-report.md"
    summary_path = tmp_path / "github-summary.md"

    code = run_assurance(
        tmp_path,
        output_format="json",
        output_path=report_path,
    )
    assert code == 0
    assert validate_report_main([
        str(report_path),
        "--markdown-output", str(markdown_path),
        "--github-step-summary", str(summary_path),
    ]) == 0
    assert "# Rifa'i Assurance Report — PASS" in markdown_path.read_text(encoding="utf-8")
    assert summary_path.read_text(encoding="utf-8") == markdown_path.read_text(encoding="utf-8")


def test_report_schema_documents_the_versioned_contract() -> None:
    schema_path = ROOT / "docs" / "schemas" / "assurance-report.v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    assert schema["$schema"].endswith("2020-12/schema")
    assert schema["properties"]["format"]["const"] == REPORT_FORMAT
    assert "metadata" not in schema["required"]
    assert "metadata" in schema["properties"]
    assert "checks" in schema["required"]



def test_phase52_v1_report_without_provenance_metadata_remains_readable(tmp_path: Path) -> None:
    _write_project(tmp_path)
    report = _run_report(tmp_path)
    report.pop("metadata")
    report["summary"].pop("duration_ms")
    assert validate_report_document(report) == ()


def test_emitted_report_conforms_to_the_published_json_schema(tmp_path: Path) -> None:
    from jsonschema import Draft202012Validator

    _write_project(tmp_path)
    report = _run_report(tmp_path)
    schema_path = ROOT / "docs" / "schemas" / "assurance-report.v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(report)
    assert "native_compiler_identity" in report["metadata"]["effective_parameters"]


def test_report_validator_accepts_every_documented_check_status(tmp_path: Path) -> None:
    _write_project(tmp_path)
    original = _run_report(tmp_path)
    cases = {
        "PASS": {"status": "PASS", "pass": 1, "fail": 0, "blocked": 0, "skipped": 0},
        "FAIL": {"status": "FAIL", "pass": 0, "fail": 1, "blocked": 0, "skipped": 0},
        "BLOCKED": {"status": "BLOCKED", "pass": 0, "fail": 0, "blocked": 1, "skipped": 0},
        "SKIPPED": {"status": "SKIPPED", "pass": 0, "fail": 0, "blocked": 0, "skipped": 1},
    }
    for status, counts in cases.items():
        report = json.loads(json.dumps(original))
        report["checks"][0]["status"] = status
        report["summary"].update(counts)
        assert validate_report_document(report) == (), status


def test_configuration_fingerprint_includes_native_compiler_identity(
    tmp_path: Path, monkeypatch
) -> None:
    import rifai.assurance as assurance

    _write_project(tmp_path)
    monkeypatch.setattr(assurance.NativeCompiler, "_resolve_compiler", staticmethod(lambda _: ["/opt/toolchain/gcc"]))
    monkeypatch.setattr(assurance.NativeCompiler, "_compiler_version", staticmethod(lambda _: "gcc version 99"))
    monkeypatch.setattr(
        assurance,
        "_check_result",
        lambda root, config, spec, **kwargs: assurance.AssuranceCheckResult(
            spec.name, spec.kind, "PASS", spec.path, 0, "fixture", {}, ()
        ),
    )
    first_path = tmp_path / "native-report.json"
    assert assurance.run_assurance(
        tmp_path, targets="vm,native", compiler="gcc",
        output_format="json", output_path=first_path,
        output_fn=lambda _: None,
    ) == 0
    first = json.loads(first_path.read_text(encoding="utf-8"))
    identity = first["metadata"]["effective_parameters"]["native_compiler_identity"]
    assert identity["executable"] == "gcc"
    assert identity["version"] == "gcc version 99"

    monkeypatch.setattr(assurance.NativeCompiler, "_compiler_version", staticmethod(lambda _: "gcc version 100"))
    second_path = tmp_path / "native-report-2.json"
    assert assurance.run_assurance(
        tmp_path, targets="vm,native", compiler="gcc",
        output_format="json", output_path=second_path,
        output_fn=lambda _: None,
    ) == 0
    second = json.loads(second_path.read_text(encoding="utf-8"))
    assert second["metadata"]["configuration_sha256"] != first["metadata"]["configuration_sha256"]


def test_phase52_metadata_reports_without_phase53_compiler_identity_remain_valid(tmp_path: Path) -> None:
    _write_project(tmp_path)
    report = _run_report(tmp_path)
    report["metadata"]["effective_parameters"].pop("native_compiler_identity", None)
    assert validate_report_document(report) == ()
