from __future__ import annotations

import json
from pathlib import Path

import pytest

from rifai.assurance import (
    AssuranceError,
    load_assurance_config,
    parse_targets,
    render_markdown,
    render_text,
    run_assurance,
)
from rifai.cli import main
from rifai.bytecode.module import EFFECTS_FORMAT_VERSION


def _write_manifest(root: Path, checks: str) -> Path:
    manifest = root / "rifai-assurance.toml"
    manifest.write_text(
        '[assurance]\nversion = 1\nname = "Assurance test project"\n'
        'seed = 17\ntargets = ["vm"]\nminimize = true\n\n'
        + checks,
        encoding="utf-8",
    )
    return manifest


def test_target_parser_accepts_supported_targets_and_rejects_invalid_values() -> None:
    assert parse_targets("vm,native") == ("vm", "native")
    assert parse_targets(["native"]) == ("native",)
    with pytest.raises(AssuranceError):
        parse_targets("vm,vm")
    with pytest.raises(AssuranceError):
        parse_targets("vm,wasm")
    with pytest.raises(AssuranceError):
        parse_targets("")


def test_manifest_is_strict_and_rejects_parent_path_traversal(tmp_path: Path) -> None:
    (tmp_path / "outside.rif").write_text('print("outside");\n', encoding="utf-8")
    _write_manifest(
        tmp_path,
        '[[checks]]\nname = "escape"\nkind = "source"\npath = "../outside.rif"\n',
    )
    with pytest.raises(AssuranceError, match="project root"):
        load_assurance_config(tmp_path)

    _write_manifest(
        tmp_path,
        '[[checks]]\nname = "unknown"\nkind = "source"\npath = "inside.rif"\nextra = true\n',
    )
    with pytest.raises(AssuranceError, match="Unknown option"):
        load_assurance_config(tmp_path)


def test_manifest_rejects_unknown_version_and_duplicate_check_names(tmp_path: Path) -> None:
    source = tmp_path / "main.rif"
    source.write_text('print("ok");\n', encoding="utf-8")
    manifest = tmp_path / "rifai-assurance.toml"
    manifest.write_text(
        '[assurance]\nversion = 2\n\n'
        '[[checks]]\nname = "one"\nkind = "source"\npath = "main.rif"\n',
        encoding="utf-8",
    )
    with pytest.raises(AssuranceError, match="version"):
        load_assurance_config(tmp_path)

    _write_manifest(
        tmp_path,
        '[[checks]]\nname = "same"\nkind = "source"\npath = "main.rif"\n\n'
        '[[checks]]\nname = "same"\nkind = "source"\npath = "main.rif"\n',
    )
    with pytest.raises(AssuranceError, match="Duplicate"):
        load_assurance_config(tmp_path)


def test_source_assurance_compiles_verifies_executes_and_emits_json(tmp_path: Path) -> None:
    source = tmp_path / "main.rif"
    source.write_text(
        "fn square(value: int) -> int { return value * value; }\n"
        "print(square(7));\n",
        encoding="utf-8",
    )
    messages: list[str] = []
    code = run_assurance(
        source,
        output_format="json",
        output_fn=messages.append,
    )

    assert code == 0
    report = json.loads(messages[-1])
    assert report["format"] == "rifai.assurance.report.v1"
    assert report["summary"]["status"] == "PASS"
    assert report["summary"]["pass"] == 1
    check = report["checks"][0]
    assert check["status"] == "PASS"
    assert check["evidence"]["bytecode_version"] == EFFECTS_FORMAT_VERSION
    assert check["evidence"]["vm"]["output_lines"] == 1
    assert check["evidence"]["source_sha256"]


def test_assurance_discovers_and_runs_language_tests_and_twinspec(tmp_path: Path) -> None:
    language_dir = tmp_path / "tests" / "language"
    language_dir.mkdir(parents=True)
    (language_dir / "smoke.rif").write_text('print("language-ok");\n', encoding="utf-8")
    (language_dir / "smoke.rif.out").write_text("language-ok\n", encoding="utf-8")

    suite_dir = tmp_path / "tests" / "twinspec"
    suite_dir.mkdir(parents=True)
    (suite_dir / "arithmetic.rif").write_text(
        "fn add(a: int, b: int) -> int { return a + b; }\n",
        encoding="utf-8",
    )
    (suite_dir / "arithmetic.twinspec.toml").write_text(
        '[twinspec]\nversion = 1\nname = "small arithmetic"\n\n'
        '[[properties]]\nname = "commutative"\nsource_file = "arithmetic.rif"\n'
        'expression = "add({a}, {b}) == add({b}, {a})"\ncases = 9\n\n'
        '[[properties.generator]]\nname = "a"\nkind = "int"\nmin = -9\nmax = 9\n\n'
        '[[properties.generator]]\nname = "b"\nkind = "int"\nmin = -9\nmax = 9\n',
        encoding="utf-8",
    )

    messages: list[str] = []
    code = run_assurance(tmp_path, output_format="json", output_fn=messages.append)
    assert code == 0
    report = json.loads(messages[-1])
    assert report["summary"]["total"] == 2
    assert report["summary"]["pass"] == 2
    assert {item["kind"] for item in report["checks"]} == {"language-tests", "twinspec"}
    assert report["checks"][1]["evidence"]["total_cases"] == 9


def test_source_compile_errors_are_reported_as_findings(tmp_path: Path) -> None:
    source = tmp_path / "broken.rif"
    source.write_text('let answer: int = "wrong";\n', encoding="utf-8")
    messages: list[str] = []
    code = run_assurance(source, output_format="json", output_fn=messages.append)
    report = json.loads(messages[-1])

    assert code == 1
    assert report["summary"]["status"] == "FAIL"
    finding_codes = {
        finding["code"]
        for check in report["checks"]
        for finding in check["findings"]
    }
    assert "source.compile_failed" in finding_codes


def test_native_target_is_reported_as_blocked_when_no_compiler_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rifai.assurance as assurance

    source = tmp_path / "main.rif"
    source.write_text('print("vm-only");\n', encoding="utf-8")
    monkeypatch.setattr(assurance, "_native_available", lambda _compiler: False)
    messages: list[str] = []

    code = run_assurance(
        source,
        targets="native",
        output_format="json",
        output_fn=messages.append,
    )
    report = json.loads(messages[-1])

    assert code == 2
    assert report["summary"]["blocked"] == 1
    assert report["checks"][0]["status"] == "BLOCKED"


def test_report_renderers_include_check_and_reproducibility_metadata() -> None:
    document = {
        "tool_version": "0.48.0",
        "project": {"name": "sample", "root_name": "sample", "manifest": None},
        "configuration": {"seed": 4, "targets": ["vm"]},
        "environment": {"python_version": "3.14.0", "platform": "test-platform"},
        "summary": {"status": "PASS", "total": 1, "pass": 1, "fail": 0, "blocked": 0, "skipped": 0},
        "checks": [{
            "name": "source smoke",
            "kind": "source",
            "status": "PASS",
            "path": "src/main.rif",
            "summary": "source verified",
            "findings": [],
        }],
    }
    assert "source smoke" in render_text(document)
    markdown = render_markdown(document)
    assert "Reproducibility" in markdown
    assert "Seed:" in markdown


def test_cli_assure_writes_markdown_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "main.rif"
    source.write_text('print("cli-ok");\n', encoding="utf-8")
    report_path = tmp_path / "build" / "assurance.md"

    code = main(["assure", str(source), "--format", "markdown", "--output", str(report_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert "Rifa'i Assurance — PASS" in captured.out
    assert report_path.is_file()
    assert "# Rifa'i Assurance Report — PASS" in report_path.read_text(encoding="utf-8")
