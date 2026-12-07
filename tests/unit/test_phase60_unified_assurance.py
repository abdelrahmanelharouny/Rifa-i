from __future__ import annotations

import json
from pathlib import Path
import shutil

import pytest

from rifai.assurance import (
    AssuranceCheck,
    _run_record_replay_check,
    _validate_check_path,
    run_assurance,
)
from rifai.vm.recording import RuntimeTraceSession
from scripts.production_acceptance import validate_assurance_report


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "examples/assurance/phase60_trace_acceptance.rif"
SCENARIO = ROOT / "examples/concurrency/message-pipeline.schedule.json"


def test_optimized_bytecode_preserves_task_and_actor_descriptors() -> None:
    from rifai import Compiler
    from rifai.bytecode.verifier import BytecodeVerifier

    compiled = Compiler(optimize=True).compile(
        FIXTURE.read_text(encoding="utf-8"),
        source_name=str(FIXTURE),
    )
    assert compiled.is_success and compiled.module is not None, compiled.diagnostics
    assert any(item.name == "calculate" and item.is_task for item in compiled.module.functions)
    assert any(item.name == "Counter" for item in compiled.module.actor_definitions)
    assert BytecodeVerifier().verify(compiled.module).is_valid


def test_record_replay_assurance_captures_task_and_actor_events(tmp_path: Path) -> None:
    source = tmp_path / "phase60_trace_acceptance.rif"
    source.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    spec = AssuranceCheck(
        name="Phase 60 VM record-replay acceptance",
        kind="record-replay",
        path="phase60_trace_acceptance.rif",
    )

    result = _run_record_replay_check(tmp_path, spec, source)

    assert result.status == "PASS", result.findings
    assert result.evidence["replay_confirmed"] is True
    assert result.evidence["execution_status"] == "success"
    assert result.evidence["sensitive_data_redaction"] is True
    assert {"task.schedule", "actor.schedule"}.issubset(result.evidence["event_kinds"])
    trace_path = tmp_path / result.evidence["trace_path"]
    document = RuntimeTraceSession.read_document(trace_path)
    assert document["outcome"]["status"] == "success"
    assert document["checksum"] == result.evidence["trace_checksum"]


def test_record_replay_manifest_check_requires_a_rif_file(tmp_path: Path) -> None:
    invalid = tmp_path / "fixture.txt"
    invalid.write_text("not a Rifa'i source file", encoding="utf-8")
    spec = AssuranceCheck(
        name="invalid replay input",
        kind="record-replay",
        path="fixture.txt",
    )

    with pytest.raises(ValueError, match="record-replay"):
        _validate_check_path(tmp_path, spec)


def test_release_acceptance_validates_report_manifest_trace_and_schedule(
    tmp_path: Path,
) -> None:
    source_dir = tmp_path / "examples" / "assurance"
    scenario_dir = tmp_path / "examples" / "concurrency"
    source_dir.mkdir(parents=True)
    scenario_dir.mkdir(parents=True)
    shutil.copyfile(FIXTURE, source_dir / FIXTURE.name)
    shutil.copyfile(SCENARIO, scenario_dir / SCENARIO.name)
    (tmp_path / "rifai-assurance.toml").write_text(
        '[assurance]\n'
        'version = 1\n'
        'name = "Phase 60 release acceptance test"\n'
        'seed = 42\n'
        'targets = ["vm"]\n'
        'minimize = true\n'
        'minimize_budget = 32\n\n'
        '[[checks]]\n'
        'name = "VM record-replay"\n'
        'kind = "record-replay"\n'
        'path = "examples/assurance/phase60_trace_acceptance.rif"\n\n'
        '[[checks]]\n'
        'name = "bounded schedule"\n'
        'kind = "schedule"\n'
        'path = "examples/concurrency/message-pipeline.schedule.json"\n'
        'seed = 42\n'
        'cases = 256\n',
        encoding="utf-8",
    )

    report_path = tmp_path / ".rifai" / "assurance" / "release-candidate.json"
    exit_code = run_assurance(
        tmp_path,
        output_format="json",
        output_path=report_path,
        output_fn=lambda _message: None,
    )
    assert exit_code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["status"] == "PASS"

    finding = validate_assurance_report(
        tmp_path,
        Path(".rifai/assurance/release-candidate.json"),
        env={},
    )
    assert finding.status == "PASS", finding.detail

    replay_check = next(item for item in report["checks"] if item["kind"] == "record-replay")
    trace_path = tmp_path / replay_check["evidence"]["trace_path"]
    trace_path.write_bytes(trace_path.read_bytes() + b"tampered")
    tampered = validate_assurance_report(
        tmp_path,
        Path(".rifai/assurance/release-candidate.json"),
        env={},
    )
    assert tampered.status == "FAIL"
    assert "SHA-256" in tampered.detail


def test_release_acceptance_binds_report_to_github_commit(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"format": "rifai.assurance.report.v1"}), encoding="utf-8")
    finding = validate_assurance_report(
        tmp_path,
        report,
        env={"GITHUB_SHA": "a" * 40},
    )
    assert finding.status == "FAIL"
    assert "contract" in finding.detail.lower()
