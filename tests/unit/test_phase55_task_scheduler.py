from __future__ import annotations

import pytest

from rifai.vm.tasks import (
    TaskCancelled,
    TaskDeadlockError,
    TaskGroupError,
    TaskLimitError,
    TaskScheduler,
    TaskSchedulerError,
    TaskState,
)


def test_spawn_is_deferred_and_fifo_interleaving_is_deterministic() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def worker(name: str):
        events.append(f"{name}:start")
        yield scope.yield_now()
        events.append(f"{name}:end")
        return name

    with scheduler.scope() as scope:
        first = scope.spawn(worker, "first")
        second = scope.spawn(worker, "second")
        assert events == []
        assert first.state is TaskState.READY
        assert scope.await_result(first) == "first"
        assert events == ["first:start", "second:start", "first:end"]
        assert scope.await_result(second) == "second"
    assert scheduler.snapshot.completed_tasks == 2
    assert scheduler.snapshot.total_steps == 4


def test_scope_exit_joins_unawaited_children() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def child():
        events.append("started")
        yield scope.yield_now()
        events.append("finished")
        return 42

    with scheduler.scope() as scope:
        handle = scope.spawn(child)
        assert not handle.done
    assert handle.result() == 42
    assert events == ["started", "finished"]


def test_parent_completion_waits_for_its_owned_children() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def child():
        yield scope.yield_now()
        events.append("child done")
        return 7

    def parent():
        scope.spawn(child)
        events.append("parent body done")
        return 3

    with scheduler.scope() as scope:
        parent_handle = scope.spawn(parent)
        scope.join()
        assert parent_handle.result() == 3
    assert events == ["parent body done", "child done"]


def test_generator_task_can_await_child_result() -> None:
    scheduler = TaskScheduler()
    seen: list[int] = []

    def child():
        yield scope.yield_now()
        return 21

    def parent():
        handle = scope.spawn(child)
        value = yield scope.await_task(handle)
        seen.append(value)
        return value * 2

    with scheduler.scope() as scope:
        handle = scope.spawn(parent)
        assert scope.await_result(handle) == 42
    assert seen == [21]


def test_awaited_failure_reaches_parent_and_remains_a_scope_failure() -> None:
    scheduler = TaskScheduler()
    seen: list[str] = []

    def child():
        yield scope.yield_now()
        raise ValueError("child failed")

    def parent():
        handle = scope.spawn(child)
        try:
            yield scope.await_task(handle)
        except ValueError as error:
            seen.append(str(error))
        return "handled"

    with pytest.raises(TaskGroupError, match="child failed"):
        with scheduler.scope() as scope:
            parent_handle = scope.spawn(parent)
            assert scope.await_result(parent_handle) == "handled"
    assert seen == ["child failed"]


def test_failure_cancels_siblings_and_runs_finally_blocks() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def fails():
        yield scope.yield_now()
        raise RuntimeError("boom")

    def sibling():
        try:
            while True:
                events.append("sibling step")
                yield scope.yield_now()
        finally:
            events.append("sibling cleanup")

    with pytest.raises(TaskGroupError, match="boom"):
        with scheduler.scope() as scope:
            scope.spawn(fails)
            scope.spawn(sibling)
            scope.join()
    assert events == ["sibling step", "sibling cleanup"]


def test_explicit_cancellation_runs_cleanup_before_scope_exit() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def worker():
        try:
            while True:
                yield scope.yield_now()
        finally:
            events.append("closed")

    with scheduler.scope() as scope:
        handle = scope.spawn(worker)
        assert scope.run_one()
        assert handle.cancel()
        scope.join()
    assert handle.state is TaskState.CANCELLED
    assert events == ["closed"]


def test_cancellation_before_first_dispatch_never_starts_task_body() -> None:
    scheduler = TaskScheduler()
    calls: list[str] = []

    with scheduler.scope() as scope:
        handle = scope.spawn(lambda: calls.append("started"))
        handle.cancel()
        with pytest.raises(TaskCancelled):
            scope.await_result(handle)
    assert calls == []
    assert handle.state is TaskState.CANCELLED
    assert scope.failures == ()


def test_scope_exit_after_outer_exception_cancels_children() -> None:
    scheduler = TaskScheduler()
    events: list[str] = []

    def worker():
        try:
            yield scope.yield_now()
        finally:
            events.append("cleanup")

    with pytest.raises(LookupError, match="outer"):
        with scheduler.scope() as scope:
            handle = scope.spawn(worker)
            assert scope.run_one()
            raise LookupError("outer")
    assert handle.state is TaskState.CANCELLED
    assert events == ["cleanup"]


def test_cross_scope_await_is_rejected() -> None:
    scheduler = TaskScheduler()
    with scheduler.scope() as first:
        handle = first.spawn(lambda: 1)
        with scheduler.scope() as second:
            with pytest.raises(TaskSchedulerError, match="not owned"):
                second.await_task(handle)


def test_self_await_is_reported_as_a_task_failure() -> None:
    scheduler = TaskScheduler()

    def self_wait():
        yield scope.await_task(own_handle)

    with pytest.raises(TaskGroupError, match="cannot await itself"):
        with scheduler.scope() as scope:
            own_handle = scope.spawn(self_wait)
            scope.join()
    assert own_handle.state is TaskState.FAILED


def test_wait_cycle_is_reported_and_tasks_are_cancelled() -> None:
    scheduler = TaskScheduler()
    handles = {}

    def waits_for(other: str):
        yield scope.yield_now()
        yield scope.await_task(handles[other])

    with pytest.raises(TaskDeadlockError, match="No task can make progress"):
        with scheduler.scope() as scope:
            handles["a"] = scope.spawn(waits_for, "b")
            handles["b"] = scope.spawn(waits_for, "a")
            scope.join()
    assert all(handle.state is TaskState.CANCELLED for handle in handles.values())


def test_task_limit_is_enforced_before_registration() -> None:
    scheduler = TaskScheduler(max_tasks_per_scope=1)
    with pytest.raises(TaskLimitError, match="Task scope limit"):
        with scheduler.scope() as scope:
            scope.spawn(lambda: 1)
            scope.spawn(lambda: 2)


def test_step_limit_bounds_cooperative_generators() -> None:
    scheduler = TaskScheduler(max_steps_per_scope=3)

    def busy():
        while True:
            yield scope.yield_now()

    with pytest.raises(TaskLimitError, match="step limit"):
        with scheduler.scope() as scope:
            handle = scope.spawn(busy)
            scope.join()
    assert handle.state is TaskState.CANCELLED


def test_plain_callables_run_atomically_on_their_scheduler_turn() -> None:
    scheduler = TaskScheduler()
    calls: list[str] = []

    def work(value: int) -> int:
        calls.append("called")
        return value * 2

    with scheduler.scope() as scope:
        handle = scope.spawn(work, 21)
        assert calls == []
        assert scope.await_result(handle) == 42
    assert calls == ["called"]
