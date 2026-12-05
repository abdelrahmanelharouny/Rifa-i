from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine
from rifai.twinspec import (
    MAX_GENERATOR_DEPTH,
    TwinSpecError,
    _parse_generator,
    generate_inputs,
    generate_sequences,
    load_suite,
    run_twinspec,
)


ROOT = Path(__file__).resolve().parents[2]


def _write_nested_suite(path: Path) -> Path:
    path.write_text(
        '''[twinspec]
version = 1
name = "phase53 nested composite value generators"

[[properties]]
name = "recursive array struct and enum domains"
program = """
struct Point { x: int }
struct Node { labels: string[], point: Point }
enum Selection<T: Display> { Some(T), None }
fn inspect(nodes: Node[], selected: Selection<Point>) -> bool {
    return len(nodes) >= 1;
}
"""
expression = "inspect({nodes}, {selected})"
cases = 24

[[properties.generator]]
name = "nodes"
kind = "array"
min_items = 1
max_items = 3
element = { kind = "struct", type = "Node", fields = [{ name = "labels", kind = "array", min_items = 0, max_items = 3, element = { kind = "string", min_length = 1, max_length = 5, alphabet = "abc" } }, { name = "point", kind = "struct", type = "Point", fields = [{ name = "x", kind = "int", min = -5, max = 5 }] }] }

[[properties.generator]]
name = "selected"
kind = "enum"
type = "Selection<Point>"
variants = [
    { name = "Some", fields = [{ kind = "struct", type = "Point", fields = [{ name = "x", kind = "int", min = -5, max = 5 }] }] },
    { name = "None" }
]
''',
        encoding="utf-8",
    )
    return path


def test_nested_generators_support_arrays_structs_and_enum_payloads(tmp_path: Path) -> None:
    suite_path = _write_nested_suite(tmp_path / "nested.twinspec.toml")
    suite = load_suite(suite_path)
    generated = generate_inputs(suite.properties[0], seed=5301)
    assert len(generated) == 24
    assert generated == generate_inputs(suite.properties[0], seed=5301)
    first_node = generated[0]["nodes"][0]
    assert first_node.type_name == "Node"
    assert first_node.arguments[0] is not None
    assert first_node.arguments[1].type_name == "Point"
    assert generated[0]["selected"].type_name == "Selection<Point>"
    result = run_twinspec(
        suite_path, targets="vm", seed=5301, minimize=False,
        failures_dir=tmp_path / "failures", output_fn=lambda _: None,
    )
    assert result == 0


def test_nested_generator_depth_limit_is_enforced() -> None:
    nested = {"name": "leaf", "kind": "int"}
    for _ in range(MAX_GENERATOR_DEPTH + 1):
        nested = {"name": "items", "kind": "array", "element": nested}
    with pytest.raises(TwinSpecError, match="nesting exceeds"):
        _parse_generator(nested, "depth guard")


def test_structured_state_model_tracks_multiple_fields_and_contracts(tmp_path: Path) -> None:
    path = tmp_path / "multi-state.twinspec.toml"
    path.write_text(
        '''[twinspec]
version = 1
name = "multi field reference model"

[[properties]]
name = "account balance and revision stay in sync"
mode = "stateful"
state_initial = { balance = 20, revision = 0 }
state_transition = { balance = "state_balance - amount", revision = "state_revision + 1" }
min_steps = 2
max_steps = 4
program = """
struct Account { balance: int, revision: int }
let account = Account(20, 0);
fn debit(amount: int) -> int {
    account.balance = account.balance - amount;
    account.revision = account.revision + 1;
    return account.balance;
}
"""
expression = "debit({amount}) == {model_balance} and account.revision == {model_revision}"
cases = 18

[[properties.generator]]
name = "amount"
kind = "int"
min = 0
max = 7

[[properties.contracts]]
name = "sufficient_balance"
kind = "precondition"
expression = "{state_balance} >= {amount}"

[[properties.contracts]]
name = "balance_nonnegative"
kind = "invariant"
expression = "{model_balance} >= 0"

[[properties.contracts]]
name = "revision_advances"
kind = "postcondition"
expression = "{model_revision} > {state_revision}"
''',
        encoding="utf-8",
    )
    suite = load_suite(path)
    sequences = generate_sequences(suite.properties[0], seed=53)
    assert len(sequences) == 18
    assert {"state_balance", "state_revision", "model_balance", "model_revision"} <= set(sequences[0][0])
    assert all(
        step["model_revision"] == step["state_revision"] + (0 if step["_twinspec_skipped"] else 1)
        for sequence in sequences for step in sequence
    )
    assert run_twinspec(
        path, targets="vm", seed=53, minimize=False,
        failures_dir=tmp_path / "failures", output_fn=lambda _: None,
    ) == 0


def test_failure_artifact_contains_self_contained_replay_bundle(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='replay-fixture'\n", encoding="utf-8")
    suite_path = tmp_path / "failure.twinspec.toml"
    suite_path.write_text(
        '''[twinspec]
version = 1

[[properties]]
name = "stable replay failure"
program = """
fn identity(value: int) -> int { return value; }
"""
expression = "identity({value}) == 999"
cases = 1

[[properties.generator]]
name = "value"
kind = "int"
min = 7
max = 7
''',
        encoding="utf-8",
    )
    out = tmp_path / ".rifai" / "twinspec"
    report_path = tmp_path / "twinspec.json"
    assert run_twinspec(
        suite_path, targets="vm", seed=53, minimize=False,
        failures_dir=out, json_output=report_path, output_fn=lambda _: None,
    ) == 1
    payload = json.loads(Path(json.loads(report_path.read_text())["properties"][0]["failure_artifact"]).read_text())
    bundle_path = out / payload["replay_bundle"]
    assert bundle_path.is_file()
    with zipfile.ZipFile(bundle_path) as archive:
        names = set(archive.namelist())
        assert "REPLAY.txt" in names
        assert "project/failure.twinspec.toml" in names
        assert any(name.startswith("project/") and name.endswith(".rif") for name in names)
        assert any(name.endswith(".json") for name in names)


def test_native_profile_contains_function_line_and_resource_evidence(tmp_path: Path) -> None:
    if not any(shutil.which(name) for name in ("clang", "gcc", "cc")):
        pytest.skip("A C11 compiler is not installed")
    source = tmp_path / "profile.rif"
    source.write_text(
        'fn twice(value: int) -> int { return value * 2; }\nprint(twice(21));\n',
        encoding="utf-8",
    )
    compilation = Compiler().compile(source.read_text(encoding="utf-8"), source_name=str(source))
    assert compilation.is_success and compilation.ir_module is not None
    executable = tmp_path / ("profile.exe" if os.name == "nt" else "profile")
    profile_path = tmp_path / "native-profile.json"
    NativeCompiler(profile_runtime=True).compile(compilation.ir_module, executable)
    environment = os.environ.copy()
    environment["RIFAI_NATIVE_PROFILE"] = str(profile_path)
    process = subprocess.run(
        [str(executable)], env=environment, cwd=tmp_path,
        capture_output=True, text=True, timeout=30,
    )
    assert process.returncode == 0, process.stderr
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    assert profile["schema"] == "rifai.native.profile.v1"
    assert profile["summary"]["executed_steps"] > 0
    assert profile["summary"]["max_call_depth"] >= 1
    assert profile["summary"]["peak_allocated_bytes"] >= profile["summary"]["live_allocated_bytes"]
    assert any(item["name"] == "twice" and item["calls"] == 1 for item in profile["functions"])
    assert any(item["line"] == 2 for item in profile["source_lines"])


def test_native_profile_cli_is_explicit_and_default_profile_remains_vm() -> None:
    from rifai.cli import build_parser

    vm_args = build_parser().parse_args(["profile", "program.rif"])
    native_args = build_parser().parse_args(["profile", "program.rif", "--backend", "native", "--compiler", "gcc"])
    assert vm_args.backend == "vm"
    assert native_args.backend == "native"
    assert native_args.compiler == "gcc"



def test_legacy_scalar_model_preserves_generator_names_with_state_prefixes(tmp_path: Path) -> None:
    path = tmp_path / "scalar-prefix-generators.twinspec.toml"
    path.write_text(
        '''[twinspec]
version = 1
name = "scalar prefix compatibility"

[[properties]]
name = "legacy scalar state keeps all generator values"
mode = "stateful"
state_initial = 0
state_transition = "state + state_delta"
min_steps = 1
max_steps = 1
program = """
let total: int = 0;
fn advance(delta: int) -> int {
    total = total + delta;
    return total;
}
"""
expression = "advance({state_delta}) == {model} and {model_delta} >= 0"
cases = 4

[[properties.generator]]
name = "state_delta"
kind = "int"
min = 1
max = 4

[[properties.generator]]
name = "model_delta"
kind = "int"
min = 0
max = 5
''',
        encoding="utf-8",
    )
    suite = load_suite(path)
    sequences = generate_sequences(suite.properties[0], seed=5302)
    first = sequences[0][0]
    assert "state_delta" in first
    assert "model_delta" in first
    assert first["model"] == first["state"] + first["state_delta"]
    assert run_twinspec(
        path, targets="vm", seed=5302, minimize=False,
        failures_dir=tmp_path / "failures", output_fn=lambda _: None,
    ) == 0
