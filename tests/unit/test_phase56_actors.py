from __future__ import annotations

import pytest

from rifai.vm.actors import (
    ActorBackpressureError,
    ActorExecutionError,
    ActorFuture,
    ActorIsolationError,
    ActorLimitError,
    ActorRef,
    ActorRuntimeError,
    ActorStatus,
    ActorSystem,
    Sendability,
    ActorTerminatedError,
    ActorTransition,
)
from rifai.vm.runtime import ArrayValue, ClosureValue, EnumValue, StructValue, TaskHandle


def test_actor_request_reply_and_private_state_transition() -> None:
    def counter(state: dict[str, int], message: int) -> ActorTransition:
        updated = {"value": state["value"] + message}
        return ActorTransition(updated, updated["value"])

    system = ActorSystem()
    actor = system.spawn(counter, state={"value": 0}, name="counter")

    assert system.ask(actor, 4) == 4
    assert system.ask(actor, 7) == 11
    assert system.status(actor) is ActorStatus.RUNNING
    assert system.statistics.messages_processed == 2


def test_messages_are_copied_before_the_sender_can_mutate_them() -> None:
    def collect(state: list[int], message: list[int]) -> object:
        state.append(message[0])
        return ActorTransition(state, list(state))

    system = ActorSystem()
    actor = system.spawn(collect, state=[])
    source = [13]
    future = system.request(actor, source)
    source[0] = 99

    assert system.await_result(future) == [13]
    assert future.done


def test_responses_are_copied_so_callers_cannot_mutate_actor_state() -> None:
    def handler(state: list[int], message: str) -> ActorTransition:
        if message == "add":
            state.append(1)
        return ActorTransition(state, state)

    system = ActorSystem()
    actor = system.spawn(handler, state=[])
    response = system.ask(actor, "add")
    response.append(99)

    assert system.ask(actor, "snapshot") == [1]


def test_array_struct_and_enum_values_are_transferred_by_value() -> None:
    system = ActorSystem()
    values = (
        ArrayValue("int", [1, 2]),
        StructValue("Point", {"x": "int"}, {"x": 3}),
        EnumValue("Outcome", "Value", (ArrayValue("int", [4]),)),
    )
    for value in values:
        copied = system.copy_for_transfer(value)
        assert copied == value
        assert copied is not value


def test_actor_references_are_transferable_only_inside_their_system() -> None:
    first = ActorSystem()
    second = ActorSystem()
    target = first.spawn(lambda state, message: message)
    owner = first.spawn(lambda state, message: target)
    assert first.copy_for_transfer(target) is target
    assert first.ask(owner, "reference") is target

    forged_name = ActorRef(
        target._system_token, target.actor_id, "forged-name", target.actor_type
    )
    with pytest.raises(ActorIsolationError, match="identity or declared actor type"):
        first.copy_for_transfer(forged_name)

    forged_type = ActorRef(
        target._system_token, target.actor_id, target.name, "ForeignWorker"
    )
    with pytest.raises(ActorIsolationError, match="identity or declared actor type"):
        first.copy_for_transfer(forged_type)

    foreign = second.spawn(lambda state, message: message)
    assert not first.is_sendable(foreign)
    with pytest.raises(ActorIsolationError, match="foreign system reference"):
        first.send(owner, foreign)


def test_actor_references_inside_sendable_arrays_and_structs_are_type_checked() -> None:
    first = ActorSystem()
    second = ActorSystem()
    worker = first.spawn(lambda state, message: message, actor_type="Worker")
    foreign = second.spawn(lambda state, message: message, actor_type="Worker")

    array = ArrayValue("Actor<Worker>", [worker])
    copied_array = first.copy_for_transfer(array)
    assert copied_array == array
    assert copied_array is not array
    assert copied_array.items[0] is worker

    envelope = StructValue(
        "Envelope",
        {"target": "Actor<Worker>", "workers": "Actor<Worker>[]"},
        {"target": worker, "workers": array},
    )
    copied_envelope = first.copy_for_transfer(envelope)
    assert copied_envelope == envelope
    assert copied_envelope is not envelope
    assert copied_envelope.fields["target"] is worker
    assert copied_envelope.fields["workers"] is not array
    assert copied_envelope.fields["workers"].items[0] is worker

    with pytest.raises(ActorIsolationError):
        first.copy_for_transfer(ArrayValue("Actor<Worker>", [foreign]))
    with pytest.raises(ActorIsolationError):
        first.copy_for_transfer(
            StructValue(
                "Envelope",
                {"target": "Actor<Worker>"},
                {"target": foreign},
            )
        )


def test_task_handles_closures_and_futures_are_not_sendable() -> None:
    system = ActorSystem()
    actor = system.spawn(lambda state, message: None)
    values = (
        ClosureValue("callback", "fn()->void"),
        TaskHandle(1, "child", (), "void", (), 1),
        ActorFuture(object(), 1, 1),
    )
    for value in values:
        assert not system.is_sendable(value)
        with pytest.raises(ActorIsolationError):
            system.send(actor, value)


def test_unknown_host_objects_and_non_finite_numbers_are_rejected() -> None:
    system = ActorSystem()
    actor = system.spawn(lambda state, message: None)
    for value in (object(), float("nan"), float("inf"), {"bad": object()}):
        with pytest.raises(ActorIsolationError):
            system.send(actor, value)


def test_cyclic_values_and_excessive_nesting_are_rejected() -> None:
    system = ActorSystem(max_transfer_depth=3)
    actor = system.spawn(lambda state, message: None)
    cyclic: list[object] = []
    cyclic.append(cyclic)

    with pytest.raises(ActorIsolationError, match="Cyclic"):
        system.send(actor, cyclic)
    with pytest.raises(ActorIsolationError, match="nesting limit"):
        system.send(actor, [[[[1]]]])


def test_mailboxes_are_fifo_and_round_robin_scheduler_is_fair() -> None:
    events: list[str] = []

    def record(state: str, message: str) -> str:
        events.append(message)
        return message

    system = ActorSystem()
    first = system.spawn(record, state="first", name="first")
    second = system.spawn(record, state="second", name="second")

    first_a = system.request(first, "first-1")
    first_b = system.request(first, "first-2")
    second_a = system.request(second, "second-1")

    assert system.run_one()
    assert system.run_one()
    assert system.run_one()
    assert events == ["first-1", "second-1", "first-2"]
    assert [first_a.result(), first_b.result(), second_a.result()] == [
        "first-1", "first-2", "second-1"
    ]


def test_mailbox_and_global_queue_backpressure_are_enforced() -> None:
    mailbox_system = ActorSystem(max_mailbox_size=1, max_queued_messages=2)
    mailbox_actor = mailbox_system.spawn(lambda state, message: message)

    pending = mailbox_system.request(mailbox_actor, 1)
    with pytest.raises(ActorBackpressureError, match="Actor mailbox"):
        mailbox_system.send(mailbox_actor, 2)
    assert mailbox_system.await_result(pending) == 1

    queue_system = ActorSystem(max_mailbox_size=2, max_queued_messages=2)
    first_actor = queue_system.spawn(lambda state, message: message)
    second_actor = queue_system.spawn(lambda state, message: message)
    first = queue_system.request(first_actor, 3)
    second = queue_system.request(second_actor, 4)
    with pytest.raises(ActorBackpressureError, match="message budget"):
        queue_system.send(first_actor, 5)
    queue_system.run_until_idle()
    assert first.result() == 3
    assert second.result() == 4


def test_actor_limit_counts_only_live_actors() -> None:
    system = ActorSystem(max_actors=1)
    first = system.spawn(lambda state, message: message)
    with pytest.raises(ActorLimitError, match="Actor limit"):
        system.spawn(lambda state, message: message)
    system.stop(first)
    second = system.spawn(lambda state, message: message)
    assert system.status(second) is ActorStatus.RUNNING


def test_graceful_stop_drains_accepted_messages_and_rejects_new_ones() -> None:
    seen: list[int] = []
    system = ActorSystem()
    actor = system.spawn(lambda state, message: seen.append(message))
    future = system.request(actor, 5)

    system.stop(actor, graceful=True)
    assert system.status(actor) is ActorStatus.STOPPING
    with pytest.raises(ActorTerminatedError):
        system.send(actor, 6)

    assert system.await_result(future) is None
    assert seen == [5]
    assert system.status(actor) is ActorStatus.STOPPED


def test_immediate_stop_cancels_queued_requests() -> None:
    system = ActorSystem()
    actor = system.spawn(lambda state, message: message)
    future = system.request(actor, 1)

    system.stop(actor, graceful=False)
    assert system.status(actor) is ActorStatus.STOPPED
    with pytest.raises(ActorTerminatedError):
        future.result()
    assert system.statistics.queued_messages == 0


def test_handler_failure_fails_current_and_pending_requests_and_actor() -> None:
    def fail(state: object, message: object) -> object:
        raise ValueError("handler exploded")

    system = ActorSystem()
    actor = system.spawn(fail, name="broken")
    current = system.request(actor, "now")
    queued = system.request(actor, "later")

    with pytest.raises(ActorExecutionError, match="handler exploded"):
        system.await_result(current)
    with pytest.raises(ActorExecutionError, match="handler exploded"):
        queued.result()
    assert system.status(actor) is ActorStatus.FAILED
    assert system.statistics.messages_failed == 1
    with pytest.raises(ActorTerminatedError):
        system.send(actor, "after-failure")


def test_actor_join_and_context_manager_shutdown() -> None:
    seen: list[str] = []
    with ActorSystem() as system:
        actor = system.spawn(lambda state, message: seen.append(message))
        system.send(actor, "finish")
        assert system.status(actor) is ActorStatus.RUNNING
        system.stop(actor)
        assert system.join(actor) is ActorStatus.STOPPED
    assert seen == ["finish"]
    with pytest.raises(ActorTerminatedError):
        system.spawn(lambda state, message: message)


def test_actor_handler_cannot_reenter_or_block_the_scheduler() -> None:
    holder: dict[str, ActorSystem] = {}
    nested_errors: list[str] = []

    def handler(state: object, message: object) -> object:
        with pytest.raises(ActorRuntimeError, match="re-entry"):
            holder["system"].run_one()
        with pytest.raises(ActorRuntimeError, match="synchronously wait"):
            holder["system"].ask(holder["actor"], "nested")
        assert holder["system"].mailbox_size(holder["actor"]) == 0
        nested_errors.append("guarded")
        return "ok"

    system = ActorSystem()
    actor = system.spawn(handler)
    holder["system"] = system
    holder["actor"] = actor

    assert system.ask(actor, "outer") == "ok"
    assert nested_errors == ["guarded"]


def test_foreign_actor_refs_and_futures_cannot_be_used_with_another_system() -> None:
    first = ActorSystem()
    second = ActorSystem()
    actor = first.spawn(lambda state, message: message)
    future = first.request(actor, "pending")

    with pytest.raises(ActorIsolationError, match="different ActorSystem"):
        second.send(actor, "forged")
    with pytest.raises(ActorIsolationError, match="different ActorSystem"):
        second.await_result(future)


def test_sendability_classification_uses_transfer_policy() -> None:
    system = ActorSystem()
    actor = system.spawn(lambda state, message: message)
    assert system.classify_sendability(42) is Sendability.IMMUTABLE
    assert system.classify_sendability([1, 2]) is Sendability.COPIED
    assert system.classify_sendability(actor) is Sendability.ACTOR_REFERENCE
    assert system.classify_sendability(object()) is Sendability.UNSENDABLE


def test_malformed_typed_arrays_and_structs_are_rejected() -> None:
    system = ActorSystem()
    actor = system.spawn(lambda state, message: message)
    malformed_array = ArrayValue("int", [1, "not-an-int"])
    malformed_struct = StructValue("Point", {"x": "int"}, {"x": 1, "extra": 2})
    wrong_struct_field = StructValue("Point", {"x": "int"}, {"x": "not-an-int"})

    for value in (malformed_array, malformed_struct, wrong_struct_field):
        with pytest.raises(ActorIsolationError):
            system.send(actor, value)


def test_transfer_limits_cover_bytes_and_tuple_width() -> None:
    system = ActorSystem(max_bytes_length=2, max_transfer_items=3)
    actor = system.spawn(lambda state, message: message)
    with pytest.raises(ActorIsolationError, match="Byte string"):
        system.send(actor, b"too long")
    with pytest.raises(ActorIsolationError, match="Tuple"):
        system.send(actor, (1, 2, 3, 4))


def test_state_transition_is_not_committed_when_reply_transfer_fails() -> None:
    from rifai.vm.actors import ActorExecutionError

    def bad_reply(state: int, message: int) -> ActorTransition:
        return ActorTransition(state + message, object())

    system = ActorSystem()
    actor = system.spawn(bad_reply, state=10)

    with pytest.raises(ActorExecutionError, match="Actor"):
        system.ask(actor, 5)

    # The actor has failed, but its last committed state is still the original.
    assert system._cells[actor.actor_id].state == 10
    assert system.status(actor) is ActorStatus.FAILED


def test_failed_handler_cannot_leak_in_place_mutation_to_committed_state() -> None:
    from rifai.vm.actors import ActorExecutionError

    def mutate_then_fail(state: list[int], message: int) -> None:
        state.append(message)
        raise ValueError("simulated actor failure")

    system = ActorSystem()
    actor = system.spawn(mutate_then_fail, state=[10])

    with pytest.raises(ActorExecutionError, match="simulated actor failure"):
        system.ask(actor, 5)

    assert system._cells[actor.actor_id].state == [10]
    assert system.status(actor) is ActorStatus.FAILED



def test_actor_lifetime_creation_limit_bounds_retained_identity_records() -> None:
    system = ActorSystem(max_actors=1, max_total_actors=2)
    first = system.spawn(lambda state, message: message, name="first")
    system.stop(first, graceful=True)

    assert system.status(first) is ActorStatus.STOPPED
    assert first.actor_id not in system._order
    assert system.statistics.active_actors == 0

    second = system.spawn(lambda state, message: message, name="second")
    system.stop(second, graceful=True)
    assert system.status(second) is ActorStatus.STOPPED
    assert second.actor_id not in system._order

    with pytest.raises(ActorLimitError, match="lifetime creation limit"):
        system.spawn(lambda state, message: message, name="third")
    assert system.statistics.actors_created == 2
    assert system.statistics.active_actors == 0


def test_actor_limit_configuration_rejects_impossible_lifetime_budget() -> None:
    with pytest.raises(ValueError, match="greater than or equal"):
        ActorSystem(max_actors=3, max_total_actors=2)


def test_failed_actor_is_removed_from_scheduler_but_remains_inspectable() -> None:
    system = ActorSystem()
    actor = system.spawn(
        lambda state, message: (_ for _ in ()).throw(ValueError("failure")),
        name="broken",
    )
    future = system.request(actor, "fail")
    with pytest.raises(ActorExecutionError):
        system.await_result(future)

    assert system.status(actor) is ActorStatus.FAILED
    assert actor.actor_id not in system._order
    assert system.statistics.active_actors == 0
