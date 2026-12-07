from __future__ import annotations

import json
from pathlib import Path

import pytest

from rifai import (
    CapabilityPolicy,
    Compiler,
    ReplayDivergenceError,
    RuntimeTraceSession,
    TraceCompatibilityError,
    TraceIntegrityError,
    TraceRedactedDataError,
    VirtualMachine,
)
from rifai.cli import main


def _compile(source: str):
    result = Compiler(optimize=False).compile(source, source_name="replay-test.rif")
    assert result.is_success and result.module is not None, result.diagnostics
    return result.module


def _session() -> RuntimeTraceSession:
    return RuntimeTraceSession.record(
        {
            "source_hash": "a" * 64,
            "package_lock_hash": None,
            "compiler_version": "0.58.0",
            "runtime_version": "0.58.0",
            "bytecode_version": 11,
            "environment": {
                "python_implementation": "CPython",
                "python_minor": "3.12",
                "platform": "linux",
                "machine": "x86_64",
            },
            "optimized": False,
            "capability_grants": ["ConsoleWrite", "State"],
            "file_read_root_hash": None,
            "file_write_root_hash": None,
        },
        {
            "filename": "replay-test.rif",
            "kind": "source",
            "optimized": False,
            "backend": "python-vm",
        },
    )


def test_trace_round_trip_preserves_order_and_checksums(tmp_path: Path) -> None:
    trace = _session()
    trace.observe("console.write", {"value": "first"})
    trace.observe("task.spawn", {"task_id": 1, "function": "work"})
    trace.finish("success", {})

    path = tmp_path / "run.rtrace"
    trace.write(path)
    document = RuntimeTraceSession.read_document(path)
    assert document["trace_version"] == 1
    assert [item["sequence"] for item in document["events"]] == [1, 2]

    replay = RuntimeTraceSession.replay(document, trace.identity)
    replay.observe("console.write", {"value": "first"})
    replay.observe("task.spawn", {"task_id": 1, "function": "work"})
    replay.finish("success", {})


def test_trace_verification_rejects_event_and_root_tampering() -> None:
    trace = _session()
    trace.observe("effect.read", {"request": "config", "value": "stable"})
    trace.finish("success", {})
    document = trace.to_document()

    mutated = json.loads(json.dumps(document))
    mutated["events"][0]["payload"]["value"] = "modified"
    with pytest.raises(TraceIntegrityError, match="checksum"):
        RuntimeTraceSession.verify_document(mutated)

    mutated = json.loads(json.dumps(document))
    mutated["identity"]["runtime_version"] = "attacker"
    with pytest.raises(TraceIntegrityError, match="root checksum"):
        RuntimeTraceSession.verify_document(mutated)


def test_replay_reports_first_divergent_event() -> None:
    trace = _session()
    trace.observe("console.write", {"value": "one"})
    trace.observe("console.write", {"value": "two"})
    trace.finish("success", {})

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    replay.observe("console.write", {"value": "one"})
    with pytest.raises(ReplayDivergenceError, match="event #2"):
        replay.observe("console.write", {"value": "different"})
    assert replay.divergence is not None
    assert replay.divergence.sequence == 2


def test_replay_rejects_missing_or_unconsumed_events() -> None:
    trace = _session()
    trace.observe("effect.input", {"prompt": "name"})
    trace.observe("console.write", {"value": "hello"})
    trace.finish("success", {})

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    replay.observe("effect.input", {"prompt": "name"})
    with pytest.raises(ReplayDivergenceError, match="ended before"):
        replay.finish("success", {})


def test_replay_checks_runtime_and_source_compatibility() -> None:
    trace = _session()
    trace.finish("success", {})
    with pytest.raises(TraceCompatibilityError, match="runtime_version"):
        RuntimeTraceSession.replay(
            trace.to_document(),
            {**trace.identity, "runtime_version": "different-runtime"},
        )


def test_sensitive_values_are_redacted_and_fail_closed_on_replay() -> None:
    trace = _session()
    trace.observe(
        "host.request",
        {"authorization": "Bearer very-secret-credential-value"},
    )
    trace.finish("success", {})
    document = trace.to_document()
    assert "$rifai_redacted" in json.dumps(document)

    replay = RuntimeTraceSession.replay(document, trace.identity)
    with pytest.raises(TraceRedactedDataError, match="redacted"):
        replay.observe(
            "host.request",
            {"authorization": "Bearer very-secret-credential-value"},
        )


def test_external_effect_results_are_reused_without_calling_host_again() -> None:
    trace = _session()
    calls = 0

    def produce() -> object:
        nonlocal calls
        calls += 1
        return {"sample": 0.125}

    recorded = trace.external_effect("random", {"algorithm": "test"}, produce)
    trace.finish("success", {})
    assert recorded == {"sample": 0.125}
    assert calls == 1

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)

    def forbidden() -> object:
        raise AssertionError("Replay must not call the external effect producer.")

    assert replay.external_effect("random", {"algorithm": "test"}, forbidden) == {
        "sample": 0.125
    }
    replay.finish("success", {})


def test_vm_record_and_replay_matches_observable_output() -> None:
    module = _compile('print("deterministic");')
    trace = _session()
    first = VirtualMachine().execute(module, trace=trace)
    trace.finish("success", {})

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    second = VirtualMachine().execute(module, trace=replay)
    replay.finish("success", {})

    assert first.output == second.output == ("deterministic",)
    assert trace.event_count == 1


def test_file_read_replay_uses_recorded_result_not_current_disk(tmp_path: Path) -> None:
    module = _compile('print(read_text("input.txt"));')
    file_path = tmp_path / "input.txt"
    file_path.write_text("original", encoding="utf-8")
    policy = CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileRead"}),
        file_read_root=tmp_path,
    )
    trace = _session()
    first = VirtualMachine(capabilities=policy).execute(module, trace=trace)
    trace.finish("success", {})

    file_path.unlink()
    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    second = VirtualMachine(capabilities=policy).execute(module, trace=replay)
    replay.finish("success", {})

    assert first.output == second.output == ("original",)
    assert not file_path.exists()


def test_file_write_replay_does_not_repeat_external_write(tmp_path: Path) -> None:
    module = _compile('print(write_text("output.txt", "recorded"));')
    policy = CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileWrite"}),
        file_write_root=tmp_path,
    )
    trace = _session()
    first = VirtualMachine(capabilities=policy).execute(module, trace=trace)
    trace.finish("success", {})
    output_file = tmp_path / "output.txt"
    assert output_file.read_text(encoding="utf-8") == "recorded"

    output_file.unlink()
    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    second = VirtualMachine(capabilities=policy).execute(module, trace=replay)
    replay.finish("success", {})

    assert first.output == second.output == ("true",)
    assert not output_file.exists()


def test_task_scheduler_events_are_recorded_and_replayed() -> None:
    module = _compile(
        """
task fn calculate(value: int) -> int {
    return value * 2;
}
scope {
    let pending: Task<int> = spawn calculate(21);
    print(await pending);
}
"""
    )
    trace = _session()
    first = VirtualMachine().execute(module, trace=trace)
    trace.finish("success", {})
    kinds = [event["kind"] for event in trace.to_document()["events"]]
    assert {
        "task.scope.enter", "task.spawn", "task.await",
        "task.schedule", "task.complete", "task.scope.exit",
    }.issubset(kinds)

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    second = VirtualMachine().execute(module, trace=replay)
    replay.finish("success", {})
    assert first.output == second.output == ("42",)
    # Task payloads affect scheduling count, but raw user arguments are not
    # copied into the trace event stream by default.
    assert '"arguments"' not in json.dumps(trace.to_document())


def test_actor_scheduler_events_are_recorded_and_replayed() -> None:
    module = _compile(
        """
actor Counter {
    state value: int = 0;
    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }
}
let counter: Actor<Counter> = spawn Counter();
print(ask counter.add(7));
"""
    )
    trace = _session()
    first = VirtualMachine().execute(module, trace=trace)
    trace.finish("success", {})
    kinds = [event["kind"] for event in trace.to_document()["events"]]
    assert {"actor.create", "actor.dispatch", "actor.schedule"}.issubset(kinds)

    replay = RuntimeTraceSession.replay(trace.to_document(), trace.identity)
    second = VirtualMachine().execute(module, trace=replay)
    replay.finish("success", {})
    assert first.output == second.output == ("7",)


def test_cli_record_and_replay_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "app.rif"
    trace = tmp_path / "failure.rtrace"
    source.write_text('print("cli replay");\n', encoding="utf-8")

    assert main(["record", str(source), "-o", str(trace)]) == 0
    recorded_output = capsys.readouterr().out
    assert "cli replay" in recorded_output
    assert trace.is_file()

    assert main(["replay", str(trace)]) == 0
    replay_output = capsys.readouterr().out
    assert "cli replay" in replay_output
    assert "output and termination outcome match" in replay_output


def test_trace_cli_captures_and_reproduces_runtime_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "broken.rif"
    trace = tmp_path / "broken.rtrace"
    source.write_text("let denominator: int = 0;\nprint(1 / denominator);\n", encoding="utf-8")

    assert main(["record", str(source), "-o", str(trace)]) == 1
    assert trace.is_file()
    capsys.readouterr()

    assert main(["replay", str(trace)]) == 0
    output = capsys.readouterr()
    assert "Division by zero" in output.err
    assert "recorded runtime failure was reproduced" in output.out


def test_debug_parser_accepts_replay_without_positional_program() -> None:
    from rifai.cli import build_parser

    args = build_parser().parse_args(["debug", "--replay", "failure.rtrace"])
    assert args.command == "debug"
    assert args.file is None
    assert args.replay == Path("failure.rtrace")


def test_trace_reader_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.rtrace"
    path.write_text('{"format":"rifai-event-trace","format":"tampered"}', encoding="utf-8")
    with pytest.raises(TraceIntegrityError, match="duplicate object key"):
        RuntimeTraceSession.read_document(path)


def test_debug_command_can_step_through_verified_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "debug.rif"
    trace = tmp_path / "debug.rtrace"
    source.write_text('print("debug replay");\n', encoding="utf-8")

    assert main(["record", str(source), "-o", str(trace)]) == 0
    capsys.readouterr()
    monkeypatch.setattr("builtins.input", lambda _prompt="": "continue")

    assert main(["debug", "--replay", str(trace)]) == 0
    output = capsys.readouterr()
    assert "debug replay" in output.out
    assert "debugger followed the recorded execution" in output.out


def test_cli_replay_restores_file_effects_using_root_fingerprint(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "file-effect.rif"
    trace = tmp_path / "file-effect.rtrace"
    input_file = tmp_path / "payload.txt"
    input_file.write_text("recorded payload", encoding="utf-8")
    source.write_text('print(read_text("payload.txt"));\n', encoding="utf-8")

    assert main([
        "record", str(source), "-o", str(trace),
        "--file-read-root", str(tmp_path),
    ]) == 0
    capsys.readouterr()
    input_file.unlink()

    assert main([
        "replay", str(trace),
        "--file-read-root", str(tmp_path),
    ]) == 0
    output = capsys.readouterr().out
    assert "recorded payload" in output
    assert "output and termination outcome match" in output


def test_trace_identity_does_not_persist_absolute_capability_roots(
    tmp_path: Path,
) -> None:
    from rifai.cli import _trace_identity
    module = _compile('print("ok");')
    policy = CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileRead"}),
        file_read_root=tmp_path,
    )
    program = tmp_path / "program.rif"
    program.write_text('print("ok");\n', encoding="utf-8")
    identity = _trace_identity(
        program,
        module,
        optimize=False,
        capabilities=policy,
    )
    assert identity["file_read_root_hash"]
    assert "file_read_root" not in identity
    assert "file_write_root" not in identity



def test_compact_trace_serialization_reduces_size_without_changing_events(
    tmp_path: Path,
) -> None:
    trace = _session()
    for index in range(25):
        trace.observe("console.write", {"value": f"message-{index}-" + ("x" * 80)})
    trace.finish("success", {})

    pretty_path = tmp_path / "pretty.rtrace"
    compact_path = tmp_path / "compact.rtrace"
    trace.write(pretty_path)
    trace.write(compact_path, compact=True)

    pretty = RuntimeTraceSession.read_document(pretty_path)
    compact = RuntimeTraceSession.read_document(compact_path)
    assert compact_path.stat().st_size < pretty_path.stat().st_size
    assert compact["events"] == pretty["events"]
    assert compact["checksum"] == pretty["checksum"]



def test_trace_document_conforms_to_published_json_schema(tmp_path: Path) -> None:
    import jsonschema

    trace = RuntimeTraceSession.record(
        {
            "source_hash": "a" * 64,
            "package_lock_hash": None,
            "compiler_version": "0.58.0",
            "runtime_version": "0.58.0",
            "bytecode_version": 11,
            "environment": {
                "python_implementation": "CPython",
                "python_minor": "3.12",
                "platform": "linux",
                "machine": "x86_64",
            },
            "optimized": True,
            "capability_grants": ["ConsoleWrite", "State"],
            "file_read_root_hash": None,
            "file_write_root_hash": None,
        },
        {
            "filename": "app.rif",
            "kind": "source",
            "optimized": True,
            "backend": "python-vm",
        },
    )
    trace.observe("console.write", {"value": "schema"})
    trace.finish("success", {})
    schema_path = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "schemas"
        / "runtime-trace.v1.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.validate(trace.to_document(), schema)



def test_trace_document_rejects_unknown_top_level_and_event_fields() -> None:
    trace = _session()
    trace.observe("console.write", {"value": "safe"})
    trace.finish("success", {})
    document = trace.to_document()

    mutated = json.loads(json.dumps(document))
    mutated["unrecognized"] = True
    with pytest.raises(TraceIntegrityError, match="missing or unknown"):
        RuntimeTraceSession.verify_document(mutated)

    mutated = json.loads(json.dumps(document))
    mutated["events"][0]["unrecognized"] = True
    with pytest.raises(TraceIntegrityError, match="unknown fields"):
        RuntimeTraceSession.verify_document(mutated)


def test_program_lookup_rejects_trace_path_traversal() -> None:
    from rifai.cli import _load_trace_program

    document = {
        "program": {
            "filename": "../../outside.rif",
            "kind": "source",
            "optimized": False,
        }
    }
    with pytest.raises(TraceIntegrityError, match="plain basename"):
        _load_trace_program(Path("failure.rtrace"), document, None)



def test_replay_rejects_source_and_package_lock_changes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    source = project / "app.rif"
    lock = project / "rifai.lock"
    trace = project / "failure.rtrace"
    source.write_text('print("locked");\n', encoding="utf-8")
    lock.write_text('{"lock_version":1}\n', encoding="utf-8")

    assert main(["record", str(source), "-o", str(trace)]) == 0
    capsys.readouterr()

    lock.write_text('{"lock_version":2}\n', encoding="utf-8")
    assert main(["replay", str(trace)]) == 1
    lock_mismatch = capsys.readouterr().err
    assert "package_lock_hash" in lock_mismatch

    lock.write_text('{"lock_version":1}\n', encoding="utf-8")
    source.write_text('print("changed");\n', encoding="utf-8")
    assert main(["replay", str(trace)]) == 1
    source_mismatch = capsys.readouterr().err
    assert "source_hash" in source_mismatch


def test_record_refuses_to_overwrite_its_own_input(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "app.rif"
    source.write_text('print("safe");\n', encoding="utf-8")
    original = source.read_text(encoding="utf-8")

    assert main(["record", str(source), "-o", str(source)]) == 2
    assert source.read_text(encoding="utf-8") == original
    assert "must not overwrite" in capsys.readouterr().err


def test_cli_replay_rejects_a_different_file_capability_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "rooted.rif"
    trace = tmp_path / "rooted.rtrace"
    original_root = tmp_path / "original"
    different_root = tmp_path / "different"
    original_root.mkdir()
    different_root.mkdir()
    source.write_text('print(read_text("input.txt"));\n', encoding="utf-8")
    (original_root / "input.txt").write_text("payload", encoding="utf-8")

    assert main([
        "record", str(source), "-o", str(trace),
        "--file-read-root", str(original_root),
    ]) == 0
    capsys.readouterr()

    assert main([
        "replay", str(trace),
        "--file-read-root", str(different_root),
    ]) == 1
    assert "does not match the recorded root fingerprint" in capsys.readouterr().err
