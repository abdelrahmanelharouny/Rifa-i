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
    generate_sequences,
    minimize_stateful_sequence,
    render_stateful_program,
    ConstructorValue,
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
    assert property_report["minimized_inputs"] == {"value": 12}
    assert Path(property_report["failure_artifact"]).is_file()
    reproducer = Path(property_report["minimized_source"])
    assert reproducer.is_file()
    assert "identity(12)" in reproducer.read_text(encoding="utf-8")
    failure_json = json.loads(Path(property_report["failure_artifact"]).read_text(encoding="utf-8"))
    assert failure_json["minimized_inputs"] == {"value": 12}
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
def test_composite_generators_cover_arrays_structs_and_generic_enum_values(tmp_path: Path) -> None:
    suite_path = tmp_path / "composite.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1
name = "composite values"

[[properties]]
name = "composite values remain well typed"
program = """
struct Point { x: int, y: int }
enum GeneratedOption<T: Display> { Some(T), None }
fn score(values: int[], point: Point, selected: GeneratedOption<int>) -> int {
    let selected_value = match (selected) {
        GeneratedOption.Some(value) => value,
        GeneratedOption.None => 0,
    };
    return len(values) + point.x + point.y + selected_value;
}
"""
expression = "score({values}, {point}, {selected}) >= 0"
cases = 32

[[properties.generator]]
name = "values"
kind = "array"
element_kind = "int"
min_items = 0
max_items = 8
min = 0
max = 50

[[properties.generator]]
name = "point"
kind = "struct"
type = "Point"
fields = [
    { name = "x", kind = "int", min = 0, max = 25 },
    { name = "y", kind = "int", min = 0, max = 25 },
]

[[properties.generator]]
name = "selected"
kind = "enum"
type = "GeneratedOption<int>"
variants = [
    { name = "Some", fields = [{ kind = "int", min = 0, max = 25 }] },
    { name = "None" },
]
''',
        encoding="utf-8",
    )

    suite = load_suite(suite_path)
    generated = generate_inputs(suite.properties[0], seed=901)
    assert len(generated) == 32
    assert isinstance(generated[0]["point"], ConstructorValue)
    assert generated[0]["point"].type_name == "Point"
    assert generated[0]["selected"].type_name == "GeneratedOption<int>"
    assert isinstance(generated[0]["values"], list)
    assert len(generate_inputs(suite.properties[0], seed=901)) == len(generated)

    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=901,
        failures_dir=tmp_path / "failures",
        json_output=tmp_path / "composite-report.json",
        output_fn=lambda _: None,
    )
    report = json.loads((tmp_path / "composite-report.json").read_text(encoding="utf-8"))
    assert code == 0
    assert report["passed"] is True
    assert report["properties"][0]["mode"] == "property"
    assert report["properties"][0]["cases"] == 32


def _write_stateful_suite(path: Path, *, increment: str, cases: int = 8) -> Path:
    path.write_text(
        f'''[twinspec]
version = 1
name = "stateful counter"

[[properties]]
name = "counter follows its reference model"
mode = "stateful"
state_initial = 0
state_transition = "state + delta"
min_steps = 3
max_steps = 5
program = """
struct Counter {{ value: int }}
let counter = Counter(0);
fn advance(delta: int) -> int {{
    counter.value = counter.value + {increment};
    return counter.value;
}}
"""
expression = "advance({{delta}}) == {{model}}"
cases = {cases}

[[properties.generator]]
name = "delta"
kind = "int"
min = 0
max = 5
''',
        encoding="utf-8",
    )
    return path


def test_stateful_sequences_are_reproducible_and_retain_model_state(tmp_path: Path) -> None:
    suite_path = _write_stateful_suite(
        tmp_path / "stateful.twinspec.toml",
        increment="delta",
        cases=12,
    )
    suite = load_suite(suite_path)
    spec = suite.properties[0]
    first = generate_sequences(spec, seed=2026)
    second = generate_sequences(spec, seed=2026)
    changed = generate_sequences(spec, seed=2027)

    assert first == second
    assert first != changed
    assert len(first) == 12
    assert all(spec.min_steps <= len(sequence) <= spec.max_steps for sequence in first)
    for sequence in first:
        expected = 0
        for step in sequence:
            expected += step["delta"]
            assert step["model"] == expected

    rendered = render_stateful_program(spec, first[0])
    assert rendered.count("__RIFAI_TWINSPEC_PROPERTY_PASS__") == len(first[0])
    assert rendered.count("Stateful sequence step") == len(first[0])
    assert "advance(" in rendered


def test_stateful_twinspec_runs_complete_sequences_against_reference_model(tmp_path: Path) -> None:
    suite_path = _write_stateful_suite(
        tmp_path / "stateful-pass.twinspec.toml",
        increment="delta",
        cases=10,
    )
    report_path = tmp_path / "stateful-report.json"
    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=77,
        failures_dir=tmp_path / "failures",
        json_output=report_path,
        output_fn=lambda _: None,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    property_report = report["properties"][0]

    assert code == 0
    assert report["passed"] is True
    assert property_report["mode"] == "stateful"
    assert property_report["sequences"] == 10
    assert property_report["total_steps"] >= 30
    assert property_report["failed_cases"] == []
    assert report["summary"]["stateful_sequences"] == 10
    assert report["summary"]["executed_steps"] == property_report["total_steps"]


def test_stateful_failure_shrinks_sequence_and_writes_reproducible_artifacts(tmp_path: Path) -> None:
    suite_path = _write_stateful_suite(
        tmp_path / "stateful-fail.twinspec.toml",
        increment="delta + 1",
        cases=1,
    )
    suite = load_suite(suite_path)
    spec = suite.properties[0]
    original = generate_sequences(spec, seed=42)[0]
    minimized = minimize_stateful_sequence(
        spec,
        original,
        ("vm",),
        budget=16,
    )
    assert spec.min_steps <= len(minimized) <= len(original)

    report_path = tmp_path / "stateful-failure-report.json"
    artifact_dir = tmp_path / "artifacts"
    code = run_twinspec(
        suite_path,
        targets="vm",
        seed=42,
        minimize=True,
        minimize_budget=16,
        failures_dir=artifact_dir,
        json_output=report_path,
        output_fn=lambda _: None,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    failure = report["properties"][0]["failed_cases"][0]
    artifact_path = Path(failure["failure_artifact"])
    reproducer_path = Path(failure["minimized_source"])
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))

    assert code == 1
    assert failure["sequence_index"] == 0
    assert failure["failed_steps"]
    assert artifact["mode"] == "stateful"
    assert artifact["initial_sequence"]
    assert len(artifact["minimized_sequence"]) >= spec.min_steps
    assert reproducer_path.is_file()
    assert "Stateful sequence step" in reproducer_path.read_text(encoding="utf-8")


def test_stateful_manifest_rejects_unsafe_transition_expressions(tmp_path: Path) -> None:
    suite_path = tmp_path / "unsafe.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1

[[properties]]
name = "unsafe model"
mode = "stateful"
state_initial = 0
state_transition = "__import__('os').system('whoami')"
program = "fn advance(delta: int) -> int { return delta; }"
expression = "advance({delta}) == {model}"
cases = 1

[[properties.generator]]
name = "delta"
kind = "int"
''',
        encoding="utf-8",
    )
    with pytest.raises(TwinSpecError, match="state_transition"):
        load_suite(suite_path)


def test_phase50_stateful_contracts_guard_commands_and_check_invariants(tmp_path: Path) -> None:
    suite_path = ROOT / "examples" / "twinspec" / "model-contracts.twinspec.toml"
    suite = load_suite(suite_path)
    spec = suite.properties[0]

    generated = generate_sequences(spec, seed=42)
    assert len(generated) == spec.cases
    assert any(step["_twinspec_skipped"] for sequence in generated for step in sequence)
    for sequence in generated:
        for step in sequence:
            assert step["model"] == (
                step["state"] if step["_twinspec_skipped"]
                else step["state"] - step["amount"]
            )

    report_path = tmp_path / "model-contracts.json"
    code = run_twinspec(
        suite_path,
        targets=("vm",),
        seed=42,
        minimize=False,
        json_output=report_path,
        failures_dir=tmp_path / "contract-failures",
        output_fn=lambda _: None,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    result = report["properties"][0]

    assert code == 0
    assert report["passed"] is True
    assert result["sequences"] == 24
    assert result["skipped_steps"] > 0
    assert result["executed_steps"] + result["skipped_steps"] == result["total_steps"]
    assert {item["kind"] for item in result["contracts"]} == {
        "precondition", "postcondition", "invariant"
    }
    assert report["summary"]["contract_checks"] == result["contract_checks"]
    assert report["summary"]["contract_failures"] == 0
    assert "__RIFAI_TWINSPEC_PROPERTY_SKIP__" in render_stateful_program(
        spec, generated[0]
    )


def test_phase50_contract_failures_identify_the_named_postcondition(tmp_path: Path) -> None:
    suite_path = tmp_path / "broken-contract.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1
name = "named contract failure"

[[properties]]
name = "withdrawal postcondition is enforced"
mode = "stateful"
state_initial = 100
state_transition = "state - amount"
min_steps = 1
max_steps = 1
program = """
struct Account { balance: int }
let account = Account(100);
fn withdraw(amount: int) -> int {
    account.balance = account.balance - amount - 1;
    return account.balance + 1;
}
"""
expression = "withdraw({amount}) == {model}"
cases = 1

[[properties.generator]]
name = "amount"
kind = "int"
min = 10
max = 10

[[properties.contracts]]
name = "balance_matches_model"
kind = "postcondition"
expression = "account.balance == {model}"
''',
        encoding="utf-8",
    )
    report_path = tmp_path / "broken-contract.json"
    code = run_twinspec(
        suite_path,
        targets=("vm",),
        seed=11,
        minimize=False,
        json_output=report_path,
        failures_dir=tmp_path / "contract-failures",
        output_fn=lambda _: None,
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    failure = report["properties"][0]["failed_cases"][0]
    failed_contracts = {
        item["check"]
        for step in failure["step_failures"]
        for item in step.get("contract_failures", [])
    }

    assert code == 1
    assert report["passed"] is False
    assert "postcondition:balance_matches_model" in failed_contracts
    assert "postcondition balance_matches_model failed" in failure["reason"]


def test_phase50_preconditions_reject_unsafe_python_expressions(tmp_path: Path) -> None:
    suite_path = tmp_path / "unsafe-precondition.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1

[[properties]]
name = "unsafe guard"
mode = "stateful"
state_initial = 0
state_transition = "state + delta"
program = "fn advance(delta: int) -> int { return delta; }"
expression = "advance({delta}) == {model}"
cases = 1

[[properties.generator]]
name = "delta"
kind = "int"
min = 0
max = 1

[[properties.contracts]]
name = "unsafe_guard"
kind = "precondition"
expression = "__import__('os').system('whoami') == 0"
''',
        encoding="utf-8",
    )

    with pytest.raises(TwinSpecError, match="Preconditions support"):
        load_suite(suite_path)
