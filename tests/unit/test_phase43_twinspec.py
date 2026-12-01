from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from rifai.cli import build_parser
from rifai.twinspec import (
    TwinSpecError,
    ExecutionOutcome,
    _find_failures,
    _PASS_MARKER,
    generate_inputs,
    load_suite,
    parse_targets,
    render_expression,
    run_twinspec,
)


ROOT = Path(__file__).resolve().parents[2]


def _write_suite(path: Path, *, expression: str, minimum: int = -20, maximum: int = 20) -> Path:
    path.write_text(
        f'''[twinspec]
version = 1
name = "TwinSpec unit test"

[[properties]]
name = "generated property"
program = """
fn add(left: int, right: int) -> int {{
    return left + right;
}}
"""
expression = "{expression}"
cases = 24

[[properties.generator]]
name = "left"
kind = "int"
min = {minimum}
max = {maximum}

[[properties.generator]]
name = "right"
kind = "int"
min = {minimum}
max = {maximum}
''',
        encoding="utf-8",
    )
    return path


def test_target_parser_rejects_unknown_or_repeated_targets() -> None:
    assert parse_targets("vm,native") == ("vm", "native")
    assert parse_targets(("native",)) == ("native",)
    with pytest.raises(TwinSpecError):
        parse_targets("vm,vm")
    with pytest.raises(TwinSpecError):
        parse_targets("vm,python")


def test_example_suite_generation_is_reproducible() -> None:
    suite = load_suite(ROOT / "examples" / "twinspec" / "arithmetic.twinspec.toml")
    first = generate_inputs(suite.properties[0], seed=123456)
    second = generate_inputs(suite.properties[0], seed=123456)
    changed = generate_inputs(suite.properties[0], seed=123457)

    assert first == second
    assert first != changed
    assert len(first) == 250
    assert all(-10000 <= item["left"] <= 10000 for item in first)
    assert all(-10000 <= item["right"] <= 10000 for item in first)


def test_vm_only_twin_spec_passes_and_writes_machine_report(tmp_path: Path) -> None:
    suite_path = _write_suite(
        tmp_path / "pass.twinspec.toml",
        expression="add({left}, {right}) == add({right}, {left})",
    )
    report_path = tmp_path / "reports" / "twinspec.json"
    messages: list[str] = []

    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=42,
        failures_dir=tmp_path / "failures",
        json_output=report_path,
        output_fn=messages.append,
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert code == 0
    assert report["passed"] is True
    assert report["targets"] == ["vm"]
    assert report["properties"][0]["cases"] == 24
    assert report["properties"][0]["backend_results"][0]["backend"] == "vm"
    assert not (tmp_path / "failures").exists()
    assert any("24 case(s)" in line for line in messages)



def test_user_program_output_is_ignored_by_property_assertion_parser(tmp_path: Path) -> None:
    suite_path = _write_suite(
        tmp_path / "program-output.twinspec.toml",
        expression="add({left}, {right}) == add({right}, {left})",
    )
    text = suite_path.read_text(encoding="utf-8")
    text = text.replace(
        'fn add(left: int, right: int) -> int {',
        'print("program prelude");\nfn add(left: int, right: int) -> int {',
    )
    suite_path.write_text(text, encoding="utf-8")

    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=15,
        minimize=False,
        failures_dir=tmp_path / "failures",
        output_fn=lambda _: None,
    )
    assert code == 0


def test_full_backend_output_divergence_is_reported_at_property_boundary() -> None:
    outcomes = (
        ExecutionOutcome("vm", True, ("vm prelude", _PASS_MARKER)),
        ExecutionOutcome("native", True, ("native prelude", _PASS_MARKER)),
    )
    failures = _find_failures(outcomes, 1)
    assert len(failures) == 1
    assert failures[0]["index"] == 0
    assert "backend outputs differ" in failures[0]["reason"]


def test_failed_property_is_shrunk_and_saved_as_reproducer(tmp_path: Path) -> None:
    suite_path = tmp_path / "failure.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1

[[properties]]
name = "deliberately false"
program = """
fn identity(value: int) -> int {
    return value;
}
"""
expression = "identity({value}) == 1"
cases = 1

[[properties.generator]]
name = "value"
kind = "int"
min = 12
max = 12
''',
        encoding="utf-8",
    )
    failure_dir = tmp_path / "failure-artifacts"
    report_path = tmp_path / "failure-report.json"

    code = run_twinspec(
        suite_path,
        targets=("vm",),
        seed=9,
        minimize=True,
        minimize_budget=8,
        failures_dir=failure_dir,
        json_output=report_path,
        output_fn=lambda _: None,
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    property_report = report["properties"][0]
    assert code == 1
    assert report["passed"] is False
    assert property_report["failed_cases"][0]["index"] == 0
    assert property_report["minimized_inputs"] == {"value": 0}
    assert Path(property_report["failure_artifact"]).is_file()
    reproducer = Path(property_report["minimized_source"])
    assert reproducer.is_file()
    assert "identity(0)" in reproducer.read_text(encoding="utf-8")
    failure_json = json.loads(Path(property_report["failure_artifact"]).read_text(encoding="utf-8"))
    assert failure_json["minimized_inputs"] == {"value": 0}
    assert failure_json["seed"] == 9


def test_string_generator_and_literal_escaping_are_supported(tmp_path: Path) -> None:
    suite_path = tmp_path / "strings.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1

[[properties]]
name = "string identity"
program = """
fn identity(value: string) -> string {
    return value;
}
"""
expression = 'identity({text}) == {text}'
cases = 25

[[properties.generator]]
name = "text"
kind = "string"
min_length = 0
max_length = 8
alphabet = 'ab"\\\\'
''',
        encoding="utf-8",
    )
    suite = load_suite(suite_path)
    cases = generate_inputs(suite.properties[0], seed=7)
    assert len(cases) == 25
    expression = render_expression(suite.properties[0], {"text": 'a"b\\c'})
    assert expression == r'identity("a\"b\\c") == "a\"b\\c"'



def test_float_generator_preserves_narrow_ranges_and_decimal_precision(tmp_path: Path) -> None:
    suite_path = tmp_path / "floats.twinspec.toml"
    suite_path.write_text(
        """[twinspec]
version = 1

[[properties]]
name = "narrow float identity"
program = \"\"\"
fn identity(value: float) -> float {
    return value;
}
\"\"\"
expression = "identity({value}) == {value}"
cases = 64

[[properties.generator]]
name = "value"
kind = "float"
min = 0.000000009
max = 0.00000001
""",
        encoding="utf-8",
    )
    suite = load_suite(suite_path)
    generated = generate_inputs(suite.properties[0], seed=20261201)
    assert all(0.000000009 <= item["value"] <= 0.00000001 for item in generated)

    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=20261201,
        minimize=False,
        failures_dir=tmp_path / "failures",
        output_fn=lambda _: None,
    )
    assert code == 0

def test_cli_parser_exposes_twinspec_options() -> None:
    args = build_parser().parse_args([
        "twinspec",
        "suite.twinspec.toml",
        "--targets", "vm",
        "--seed", "123",
        "--cases", "15",
        "--no-minimize",
    ])
    assert args.command == "twinspec"
    assert args.targets == "vm"
    assert args.seed == 123
    assert args.cases == 15
    assert args.no_minimize is True


@pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="A C11 compiler is not installed",
)
def test_vm_and_native_targets_agree_on_generated_properties(tmp_path: Path) -> None:
    suite_path = _write_suite(
        tmp_path / "differential.twinspec.toml",
        expression="add({left}, {right}) == add({right}, {left})",
    )
    code = run_twinspec(
        suite_path,
        targets="vm,native",
        seed=2026,
        minimize=False,
        failures_dir=tmp_path / "failures",
        output_fn=lambda _: None,
    )
    assert code == 0
    assert not (tmp_path / "failures").exists()


def test_invalid_suite_returns_configuration_exit_code(tmp_path: Path) -> None:
    path = tmp_path / "invalid.toml"
    path.write_text("[twinspec]\nversion = 2\n", encoding="utf-8")
    messages: list[str] = []
    code = run_twinspec(path, output_fn=messages.append)
    assert code == 2
    assert "version must be 1" in messages[0]
