from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from rifai.assurance import run_assurance
from rifai.cli import main as rifai_main
from rifai.concurrency_assurance import (
    ScheduleExplorationError,
    ScheduleScenario,
    _replay_terminal_state,
    explore_schedules,
    load_scenario,
    run_schedule_file,
)


ROOT = Path(__file__).resolve().parents[2]


def _race_scenario() -> ScheduleScenario:
    return ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "two-task lost update",
        "initial_state": {"counter": 0, "a_local": None, "b_local": None, "unused": 0},
        "operations": [
            {"id": "a.read", "task": "task_a", "kind": "copy", "target": "a_local", "source": "counter"},
            {"id": "a.increment", "task": "task_a", "kind": "add", "target": "a_local", "value": 1},
            {"id": "a.write", "task": "task_a", "kind": "copy", "target": "counter", "source": "a_local"},
            {"id": "b.read", "task": "task_b", "kind": "copy", "target": "b_local", "source": "counter"},
            {"id": "b.increment", "task": "task_b", "kind": "add", "target": "b_local", "value": 1},
            {"id": "b.write", "task": "task_b", "kind": "copy", "target": "counter", "source": "b_local"},
            {"id": "noise.set", "task": "noise_task", "kind": "set", "target": "unused", "value": 99},
            {"id": "noise.identity", "task": "identity_task", "kind": "add", "target": "counter", "value": 0},
        ],
        "invariants": [
            {"name": "both_updates_visible", "expression": "counter == 2", "terminal_only": True},
        ],
        "options": {
            "max_depth": 16,
            "max_states": 10000,
            "max_schedules": 1000,
            "partial_order_reduction": False,
        },
    })


def test_committed_lost_update_scenario_contains_a_minimal_race_reproducer() -> None:
    scenario = load_scenario(ROOT / "examples" / "concurrency" / "lost-update.schedule.json")
    result = explore_schedules(scenario, seed=19, minimize=True, minimize_budget=128)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "invariant_violation"
    assert failure["invariant"] == "both_increments_are_visible"
    assert failure["minimized_reproduced"] is True
    assert "noise.set" not in failure["minimized_schedule"]


def test_committed_blocked_consumer_scenario_is_shrunk() -> None:
    scenario = load_scenario(ROOT / "examples" / "concurrency" / "blocked-consumer.schedule.json")
    result = explore_schedules(scenario, seed=3)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "deadlock"
    assert failure["minimized_schedule"] == []
    assert failure["minimized_blocked_operations"] == ["consumer.receive"]
    assert failure["minimized_reproduced"] is True


def test_message_pipeline_explores_schedules_without_losing_fifo_messages() -> None:
    scenario = load_scenario(ROOT / "examples" / "concurrency" / "message-pipeline.schedule.json")
    first = explore_schedules(scenario, seed=73)
    second = explore_schedules(scenario, seed=73)

    assert first.passed
    assert first.report == second.report
    assert first.report["summary"]["schedules_explored"] >= 1
    assert first.report["summary"]["terminal_states"] == 1
    assert first.report["summary"]["deadlocks"] == 0


def test_lost_update_is_found_with_a_reproducible_minimized_schedule() -> None:
    result = explore_schedules(_race_scenario(), seed=19, minimize=True, minimize_budget=128)

    assert not result.passed
    failure = result.report["first_failure"]
    assert failure["kind"] == "invariant_violation"
    assert failure["invariant"] == "both_updates_visible"
    assert failure["schedule"]
    assert failure["minimized_schedule"]
    assert failure["minimized_reproduced"] is True
    assert "noise.set" not in failure["minimized_schedule"]
    assert "noise.identity" not in failure["minimized_schedule"]
    assert len(failure["minimized_schedule"]) < len(failure["schedule"])
    assert result.report["summary"]["schedules_explored"] > 1


def test_inconsistent_terminal_results_include_a_minimized_schedule_pair() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "order-dependent final value",
        "initial_state": {"value": 0, "unrelated": 0},
        "operations": [
            {"id": "write.one", "task": "task_one", "kind": "set", "target": "value", "value": 1},
            {"id": "write.two", "task": "task_two", "kind": "set", "target": "value", "value": 2},
            {"id": "noise.set", "task": "noise", "kind": "set", "target": "unrelated", "value": 99},
        ],
        "options": {
            "partial_order_reduction": False,
            "require_consistent_results": True,
            "max_schedules": 64,
        },
    })
    result = explore_schedules(scenario, seed=14, minimize=True, minimize_budget=128)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "inconsistent_terminal_state"
    assert len(failure["witnesses"]) == 2
    assert failure["minimized_schedules"] is not None
    assert len(failure["minimized_schedules"]) == 2
    assert all("noise.set" not in schedule for schedule in failure["minimized_schedules"])
    assert failure["minimized_reproduced"] is True


def test_terminal_witness_replay_rejects_candidates_violating_invariants() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "terminal witness must preserve its invariant",
        "initial_state": {"value": 0},
        "operations": [
            {"id": "write.negative", "task": "writer", "kind": "set", "target": "value", "value": -1}
        ],
        "invariants": [
            {"name": "nonnegative", "expression": "value >= 0", "terminal_only": True}
        ],
    })

    assert _replay_terminal_state(scenario, ["write.negative"]) is None


def test_operation_errors_are_replayed_and_shrunk() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "invalid numeric state",
        "initial_state": {"count": "not-a-number", "ready": False, "unrelated": 0},
        "operations": [
            {"id": "prepare", "task": "setup", "kind": "set", "target": "ready", "value": True},
            {"id": "increase", "task": "worker", "kind": "add", "target": "count", "value": 1, "after": ["prepare"]},
            {"id": "noise.set", "task": "noise", "kind": "set", "target": "unrelated", "value": 99},
        ],
    })
    result = explore_schedules(scenario, seed=8, minimize=True)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "operation_error"
    assert failure["operation"] == "increase"
    assert failure["minimized_schedule"] == ["prepare", "increase"]
    assert failure["minimized_reproduced"] is True


def test_transition_invariants_disable_unsound_partial_order_reduction() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "intermediate invariant depends on order",
        "initial_state": {"x": 0, "y": 0},
        "operations": [
            {"id": "set_x", "task": "task_x", "kind": "set", "target": "x", "value": 1},
            {"id": "set_y", "task": "task_y", "kind": "set", "target": "y", "value": 1},
        ],
        "invariants": [
            {"name": "x_never_exceeds_y", "expression": "x <= y"}
        ],
        "options": {"partial_order_reduction": True},
    })
    result = explore_schedules(scenario, seed=11)

    assert result.report["summary"]["partial_order_reduction"] is False
    assert result.report["summary"]["status"] == "FAIL"
    assert result.report["first_failure"]["invariant"] == "x_never_exceeds_y"


def test_partial_order_reduction_prunes_only_commuting_enabled_operations() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "independent writes",
        "initial_state": {"left": 0, "right": 0},
        "operations": [
            {"id": "left.set", "task": "left_task", "kind": "set", "target": "left", "value": 1},
            {"id": "right.set", "task": "right_task", "kind": "set", "target": "right", "value": 1},
        ],
        "invariants": [{"name": "values", "expression": "left == 1 and right == 1", "terminal_only": True}],
    })
    reduced = explore_schedules(scenario, seed=1, partial_order_reduction=True)
    exhaustive = explore_schedules(scenario, seed=1, partial_order_reduction=False)

    assert reduced.passed and exhaustive.passed
    assert reduced.report["summary"]["pruned_branches"] == 1
    assert reduced.report["summary"]["states_visited"] < exhaustive.report["summary"]["states_visited"]


def test_partial_order_reduction_respects_guard_dependencies() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "guard dependency race",
        "initial_state": {"enabled": True, "value": 0},
        "operations": [
            {"id": "disable", "task": "controller", "kind": "set", "target": "enabled", "value": False},
            {"id": "consume", "task": "worker", "kind": "set", "target": "value", "value": 1, "when": "enabled == true"},
        ],
        "invariants": [
            {"name": "enabled_work_was_committed", "expression": "value == 1", "terminal_only": True}
        ],
    })
    result = explore_schedules(scenario, seed=7, partial_order_reduction=True)

    assert result.report["summary"]["partial_order_reduction"] is True
    assert result.report["summary"]["pruned_branches"] == 0
    assert result.report["summary"]["deadlocks"] == 1
    assert result.report["summary"]["status"] == "FAIL"


def test_blocked_operations_are_reported_as_deadlock_not_success() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "consumer without producer",
        "initial_state": {"mailbox": [], "value": None, "unrelated": 0},
        "operations": [
            {"id": "noise.set", "task": "noise", "kind": "set", "target": "unrelated", "value": 1},
            {"id": "consumer.receive", "task": "consumer", "kind": "receive", "queue": "mailbox", "target": "value"}
        ],
    })
    result = explore_schedules(scenario)
    assert result.report["summary"]["status"] == "FAIL"
    assert result.report["first_failure"]["kind"] == "deadlock"
    assert result.report["first_failure"]["blocked_operations"] == ["consumer.receive"]
    assert result.report["first_failure"]["minimized_schedule"] == []
    assert result.report["first_failure"]["minimized_blocked_operations"] == ["consumer.receive"]
    assert result.report["first_failure"]["minimized_reproduced"] is True
    assert result.report["first_failure"]["shrink_attempts"] > 0


def test_copy_operations_do_not_create_hidden_mutable_aliases() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "copy isolation",
        "initial_state": {"source": [1]},
        "operations": [
            {"id": "copy", "task": "worker", "kind": "copy", "target": "copied", "source": "source"},
            {"id": "append", "task": "worker", "kind": "append", "target": "copied", "value": 2},
        ],
        "invariants": [
            {"name": "source_unchanged", "expression": "len(source) == 1", "terminal_only": True},
            {"name": "copy_updated", "expression": "len(copied) == 2", "terminal_only": True},
        ],
    })
    result = explore_schedules(scenario)

    assert result.passed
    assert result.report["summary"]["terminal_states"] == 1


def test_schedule_budget_is_reported_as_incomplete_not_pass() -> None:
    result = explore_schedules(_race_scenario(), max_states=1)
    assert result.report["summary"]["status"] == "INCOMPLETE"
    assert result.report["summary"]["truncated"] is True
    assert not result.passed


def test_committed_scenarios_validate_against_the_versioned_json_schema() -> None:
    schema = json.loads(
        (ROOT / "docs" / "schemas" / "concurrent-scenario.v1.schema.json").read_text(encoding="utf-8")
    )
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    for name in (
        "message-pipeline.schedule.json",
        "lost-update.schedule.json",
        "blocked-consumer.schedule.json",
    ):
        document = json.loads(
            (ROOT / "examples" / "concurrency" / name).read_text(encoding="utf-8")
        )
        validator.validate(document)


def test_numeric_overflow_is_reported_as_a_replayable_operation_error() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "floating point overflow",
        "initial_state": {"amount": 1.7e308},
        "operations": [
            {"id": "overflow", "task": "worker", "kind": "add", "target": "amount", "value": 1.7e308}
        ],
    })
    result = explore_schedules(scenario, seed=4)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "operation_error"
    assert failure["operation"] == "overflow"
    assert failure["minimized_schedule"] == ["overflow"]
    assert failure["minimized_reproduced"] is True


def test_invariant_evaluation_errors_are_reported_and_replayed() -> None:
    scenario = ScheduleScenario.from_document({
        "format": "rifai.concurrent-scenario.v1",
        "name": "missing state in terminal invariant",
        "initial_state": {"unrelated": 0},
        "operations": [
            {"id": "noise", "task": "noise", "kind": "set", "target": "unrelated", "value": 1}
        ],
        "invariants": [
            {"name": "missing_value", "expression": "missing > 0", "terminal_only": True}
        ],
    })
    result = explore_schedules(scenario, seed=5)

    assert result.report["summary"]["status"] == "FAIL"
    failure = result.report["first_failure"]
    assert failure["kind"] == "invariant_error"
    assert failure["invariant"] == "missing_value"
    assert failure["minimized_schedule"] == ["noise"]
    assert failure["minimized_reproduced"] is True


def test_scenario_rejects_unsafe_expression_and_dependency_cycle() -> None:
    base = {
        "format": "rifai.concurrent-scenario.v1",
        "name": "invalid scenario",
        "initial_state": {"value": 0},
        "operations": [{"id": "a", "task": "one", "kind": "set", "target": "value", "value": 1}],
    }
    malicious = {**base, "invariants": [{"name": "bad", "expression": "__import__('os').system('id')"}]}
    with pytest.raises(ScheduleExplorationError, match="only permits len"):
        ScheduleScenario.from_document(malicious)

    cyclic = {
        **base,
        "operations": [
            {"id": "a", "task": "one", "kind": "set", "target": "value", "value": 1, "after": ["b"]},
            {"id": "b", "task": "two", "kind": "set", "target": "value", "value": 2, "after": ["a"]},
        ],
    }
    with pytest.raises(ScheduleExplorationError, match="cycle"):
        ScheduleScenario.from_document(cyclic)


def test_direct_scenario_api_rejects_unhashable_field_types_cleanly() -> None:
    base = {
        "format": "rifai.concurrent-scenario.v1",
        "name": "malformed direct input",
        "initial_state": {},
        "operations": [{"id": "op", "task": "worker", "kind": [], "target": "value", "value": 1}],
    }
    with pytest.raises(ScheduleExplorationError, match="unsupported kind"):
        ScheduleScenario.from_document(base)

    with pytest.raises(ScheduleExplorationError, match="keys must be strings"):
        ScheduleScenario.from_document({**base, 7: "unexpected"})


def test_scenario_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    path = tmp_path / "duplicate.schedule.json"
    path.write_text(
        '{"format":"rifai.concurrent-scenario.v1","format":"other","name":"x","initial_state":{},"operations":[]}',
        encoding="utf-8",
    )
    with pytest.raises(ScheduleExplorationError, match="Duplicate JSON key"):
        load_scenario(path)


def test_assurance_manifest_executes_schedule_checks_and_writes_evidence(tmp_path: Path) -> None:
    scenario = ROOT / "examples" / "concurrency" / "message-pipeline.schedule.json"
    (tmp_path / "message-pipeline.schedule.json").write_text(
        scenario.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "rifai-assurance.toml").write_text(
        '[assurance]\nversion = 1\nname = "schedule assurance test"\nseed = 42\n'
        '[[checks]]\nname = "message pipeline"\nkind = "schedule"\n'
        'path = "message-pipeline.schedule.json"\n',
        encoding="utf-8",
    )
    report_path = tmp_path / "assurance.json"
    exit_code = run_assurance(
        tmp_path,
        output_format="json",
        output_path=report_path,
        output_fn=lambda _message: None,
    )

    assert exit_code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["status"] == "PASS"
    assert report["checks"][0]["kind"] == "schedule"
    evidence_path = tmp_path / report["checks"][0]["evidence"]["report_path"]
    assert evidence_path.is_file()


def test_schedule_explore_is_available_through_the_main_cli(capsys: pytest.CaptureFixture[str]) -> None:
    scenario = ROOT / "examples" / "concurrency" / "message-pipeline.schedule.json"
    exit_code = rifai_main([
        "schedule-explore", str(scenario), "--seed", "12", "--format", "json"
    ])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out)["summary"]["status"] == "PASS"


def test_schedule_file_api_loads_versioned_scenario() -> None:
    source = ROOT / "examples" / "concurrency" / "message-pipeline.schedule.json"
    result = run_schedule_file(source, seed=5)
    assert result.passed
    assert result.report["format"] == "rifai.schedule-exploration.report.v1"
