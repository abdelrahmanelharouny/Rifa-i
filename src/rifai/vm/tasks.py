"""Deterministic cooperative task scheduling primitives for the Rifa'i VM.

The scheduler is single-threaded and cooperative. Tasks switch only at
explicit yield/await commands; every task belongs to one lexical TaskScope.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Generic, TypeVar

T = TypeVar("T")
_NO_VALUE = object()


class TaskState(str, Enum):
    """Lifecycle states observable through a TaskHandle."""

    READY = "ready"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (TaskState.SUCCEEDED, TaskState.FAILED, TaskState.CANCELLED)


class TaskSchedulerError(RuntimeError):
    """Base exception for structured task execution errors."""


class TaskCancelled(BaseException):
    """Cancellation signal raised when an awaited task was cancelled."""


class TaskDeadlockError(TaskSchedulerError):
    """No unfinished task is able to make progress."""


class TaskLimitError(TaskSchedulerError):
    """A configured task or scheduling-step budget was exceeded."""


@dataclass(frozen=True, slots=True)
class YieldNow:
    """Cooperatively give the next ready task a scheduling turn."""


@dataclass(frozen=True, slots=True)
class AwaitTask:
    """Suspend the current generator task until the referenced task completes."""

    handle: TaskHandle[Any]


TaskCommand = YieldNow | AwaitTask | None
TaskCoroutine = Generator[TaskCommand, Any, T]
TaskFactory = Callable[..., Any]


@dataclass(frozen=True, slots=True)
class TaskFailure:
    task_id: int
    parent_task_id: int | None
    error: BaseException


class TaskGroupError(TaskSchedulerError):
    """Aggregate task failures in deterministic task-creation order."""

    def __init__(self, failures: tuple[TaskFailure, ...]) -> None:
        self.failures = tuple(sorted(failures, key=lambda item: item.task_id))
        details = "; ".join(
            f"task #{item.task_id}: {type(item.error).__name__}: {item.error}"
            for item in self.failures
        )
        super().__init__(f"Task scope failed ({len(self.failures)} failure(s)): {details}")


@dataclass(frozen=True, slots=True)
class TaskSchedulerSnapshot:
    total_steps: int
    total_tasks: int
    ready_tasks: int
    waiting_tasks: int
    completed_tasks: int
    failed_tasks: int
    cancelled_tasks: int
    peak_ready_tasks: int


@dataclass(slots=True)
class _TaskRecord:
    handle: TaskHandle[Any]
    scope_id: int
    factory: TaskFactory
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    parent_task_id: int | None
    state: TaskState = TaskState.READY
    coroutine: TaskCoroutine[Any] | None = None
    started: bool = False
    result: Any = _NO_VALUE
    error: BaseException | None = None
    pending_value: Any = _NO_VALUE
    pending_error: BaseException | None = None
    waiting_on: int | None = None
    waiters: list[int] = field(default_factory=list)
    children: set[int] = field(default_factory=set)
    enqueued: bool = False
    cancelled_requested: bool = False
    pending_completion: tuple[TaskState, Any, BaseException | None] | None = None


@dataclass(slots=True)
class _ScopeRecord:
    scope_id: int
    task_ids: list[int] = field(default_factory=list)
    failures: list[TaskFailure] = field(default_factory=list)
    steps: int = 0
    closed: bool = False
    cancelled: bool = False


class TaskHandle(Generic[T]):
    """A non-detachable reference to a task owned by one TaskScope."""

    __slots__ = ("_scheduler", "_scope_id", "id")

    def __init__(self, scheduler: TaskScheduler, scope_id: int, task_id: int) -> None:
        self._scheduler = scheduler
        self._scope_id = scope_id
        self.id = task_id

    @property
    def state(self) -> TaskState:
        return self._scheduler._record_for_handle(self).state

    @property
    def done(self) -> bool:
        return self.state.is_terminal

    def result(self) -> T:
        return self._scheduler._result_for_handle(self)

    def cancel(self) -> bool:
        return self._scheduler._cancel_handle(self)

    def __repr__(self) -> str:
        return f"TaskHandle(id={self.id}, state={self.state.value!r})"


class TaskScheduler:
    """Bounded FIFO scheduler; no worker threads, timers, or preemption."""

    def __init__(
        self,
        *,
        max_tasks_per_scope: int = 10_000,
        max_steps_per_scope: int = 1_000_000,
    ) -> None:
        if type(max_tasks_per_scope) is not int or max_tasks_per_scope < 1:
            raise ValueError("max_tasks_per_scope must be a positive integer.")
        if type(max_steps_per_scope) is not int or max_steps_per_scope < 1:
            raise ValueError("max_steps_per_scope must be a positive integer.")
        self.max_tasks_per_scope = max_tasks_per_scope
        self.max_steps_per_scope = max_steps_per_scope
        self._next_scope_id = 1
        self._next_task_id = 1
        self._scopes: dict[int, _ScopeRecord] = {}
        self._tasks: dict[int, _TaskRecord] = {}
        self._ready: deque[int] = deque()
        self._current_task_id: int | None = None
        self._total_steps = 0
        self._peak_ready_tasks = 0

    def scope(self) -> TaskScope:
        """Create an isolated lexical task owner."""
        scope_id = self._next_scope_id
        self._next_scope_id += 1
        self._scopes[scope_id] = _ScopeRecord(scope_id)
        return TaskScope(self, scope_id)

    @staticmethod
    def yield_now() -> YieldNow:
        return YieldNow()

    @staticmethod
    def await_task(handle: TaskHandle[T]) -> AwaitTask:
        if not isinstance(handle, TaskHandle):
            raise TypeError("await_task expects a TaskHandle.")
        return AwaitTask(handle)

    @property
    def snapshot(self) -> TaskSchedulerSnapshot:
        states = [item.state for item in self._tasks.values()]
        return TaskSchedulerSnapshot(
            total_steps=self._total_steps,
            total_tasks=len(states),
            ready_tasks=sum(item is TaskState.READY for item in states),
            waiting_tasks=sum(item is TaskState.WAITING for item in states),
            completed_tasks=sum(item is TaskState.SUCCEEDED for item in states),
            failed_tasks=sum(item is TaskState.FAILED for item in states),
            cancelled_tasks=sum(item is TaskState.CANCELLED for item in states),
            peak_ready_tasks=self._peak_ready_tasks,
        )

    def _scope_record(self, scope_id: int) -> _ScopeRecord:
        scope = self._scopes.get(scope_id)
        if scope is None:
            raise ValueError("Task scope does not belong to this scheduler.")
        return scope

    def _record_for_handle(self, handle: TaskHandle[Any]) -> _TaskRecord:
        if not isinstance(handle, TaskHandle) or handle._scheduler is not self:
            raise ValueError("Task handle belongs to a different scheduler.")
        record = self._tasks.get(handle.id)
        if record is None or record.handle is not handle or record.scope_id != handle._scope_id:
            raise ValueError("Task handle is invalid.")
        return record

    def _result_for_handle(self, handle: TaskHandle[T]) -> T:
        record = self._record_for_handle(handle)
        if record.state is TaskState.SUCCEEDED:
            return record.result
        if record.state is TaskState.FAILED:
            assert record.error is not None
            raise record.error
        if record.state is TaskState.CANCELLED:
            raise TaskCancelled(f"Task #{handle.id} was cancelled.")
        raise TaskSchedulerError(f"Task #{handle.id} has not completed.")

    def _spawn(
        self,
        scope_id: int,
        factory: TaskFactory,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> TaskHandle[Any]:
        scope = self._scope_record(scope_id)
        if scope.closed or scope.cancelled:
            raise TaskSchedulerError("Cannot spawn into a closed or cancelled task scope.")
        if not callable(factory):
            raise TypeError("Task factory must be callable.")
        if len(scope.task_ids) >= self.max_tasks_per_scope:
            raise TaskLimitError(f"Task scope limit ({self.max_tasks_per_scope}) exceeded.")
        parent_id = self._current_task_id
        if parent_id is not None and self._tasks[parent_id].scope_id != scope_id:
            raise TaskSchedulerError("A task cannot transfer ownership into another scope.")

        task_id = self._next_task_id
        self._next_task_id += 1
        handle = TaskHandle(self, scope_id, task_id)
        record = _TaskRecord(
            handle=handle,
            scope_id=scope_id,
            factory=factory,
            args=tuple(args),
            kwargs=dict(kwargs),
            parent_task_id=parent_id,
        )
        self._tasks[task_id] = record
        scope.task_ids.append(task_id)
        if parent_id is not None:
            self._tasks[parent_id].children.add(task_id)
        self._enqueue(record)
        return handle

    def _enqueue(self, record: _TaskRecord) -> None:
        if record.state.is_terminal or record.enqueued:
            return
        record.state = TaskState.READY
        record.enqueued = True
        self._ready.append(record.handle.id)
        self._peak_ready_tasks = max(self._peak_ready_tasks, len(self._ready))

    def _next_ready(self, scope_id: int) -> _TaskRecord | None:
        for _ in range(len(self._ready)):
            task_id = self._ready.popleft()
            record = self._tasks.get(task_id)
            if record is None or not record.enqueued or record.state.is_terminal:
                continue
            if record.scope_id != scope_id:
                self._ready.append(task_id)
                continue
            record.enqueued = False
            return record
        return None

    def _run_one(self, scope_id: int) -> bool:
        scope = self._scope_record(scope_id)
        record = self._next_ready(scope_id)
        if record is None:
            return False
        if scope.steps >= self.max_steps_per_scope:
            raise TaskLimitError(
                f"Task scheduler step limit ({self.max_steps_per_scope}) exceeded."
            )
        scope.steps += 1
        self._total_steps += 1
        self._step(record)
        return True

    def _run_scope(self, scope_id: int, until_task_id: int | None = None) -> None:
        scope = self._scope_record(scope_id)

        def finished() -> bool:
            if until_task_id is not None:
                return self._tasks[until_task_id].state.is_terminal
            return all(self._tasks[item].state.is_terminal for item in scope.task_ids)

        while not finished():
            if self._run_one(scope_id):
                continue
            pending = [item for item in scope.task_ids if not self._tasks[item].state.is_terminal]
            if pending:
                raise TaskDeadlockError(
                    "No task can make progress; unfinished task(s): "
                    + ", ".join(f"#{item}" for item in pending)
                    + ". Check for cyclic awaits or a task that never yields."
                )

    def _step(self, record: _TaskRecord) -> None:
        previous_task = self._current_task_id
        self._current_task_id = record.handle.id
        try:
            if record.pending_completion is not None:
                self._try_finalize(record)
                return
            if record.cancelled_requested:
                cleanup_error = None
                if record.coroutine is not None:
                    try:
                        record.coroutine.close()
                    except BaseException as error:
                        cleanup_error = error
                if cleanup_error is None:
                    self._request_completion(record, TaskState.CANCELLED, _NO_VALUE, None)
                else:
                    self._request_completion(record, TaskState.FAILED, _NO_VALUE, cleanup_error)
                    self._cancel_after_failure(record)
                return
            if not record.started:
                record.started = True
                produced = record.factory(*record.args, **record.kwargs)
                if isinstance(produced, Generator):
                    record.coroutine = produced
                elif hasattr(produced, "__await__"):
                    raise TypeError("Use generator tasks with explicit cooperative commands.")
                else:
                    self._request_completion(record, TaskState.SUCCEEDED, produced, None)
                    return

            coroutine = record.coroutine
            if coroutine is None:
                raise RuntimeError("Task has no runnable coroutine.")
            record.state = TaskState.RUNNING
            if record.pending_error is not None:
                error = record.pending_error
                record.pending_error = None
                yielded = coroutine.throw(error)
            elif record.pending_value is not _NO_VALUE:
                value = record.pending_value
                record.pending_value = _NO_VALUE
                yielded = coroutine.send(value)
            else:
                yielded = next(coroutine)
        except StopIteration as completed:
            self._request_completion(record, TaskState.SUCCEEDED, completed.value, None)
            return
        except TaskCancelled as cancelled:
            self._request_completion(record, TaskState.CANCELLED, _NO_VALUE, cancelled)
            return
        except BaseException as error:
            self._request_completion(record, TaskState.FAILED, _NO_VALUE, error)
            self._cancel_after_failure(record)
            return
        finally:
            self._current_task_id = previous_task

        if yielded is None or isinstance(yielded, YieldNow):
            self._enqueue(record)
        elif isinstance(yielded, AwaitTask):
            self._suspend_on(record, yielded.handle)
        else:
            self._request_completion(
                record,
                TaskState.FAILED,
                _NO_VALUE,
                TypeError("Unsupported scheduler command; yield yield_now() or await_task(handle)."),
            )
            self._cancel_after_failure(record)

    def _suspend_on(self, waiter: _TaskRecord, handle: TaskHandle[Any]) -> None:
        target = self._record_for_handle(handle)
        if target.scope_id != waiter.scope_id:
            self._request_completion(
                waiter, TaskState.FAILED, _NO_VALUE,
                TaskSchedulerError("A task may await only tasks owned by the same scope."),
            )
            self._cancel_after_failure(waiter)
            return
        if target.handle.id == waiter.handle.id:
            self._request_completion(
                waiter, TaskState.FAILED, _NO_VALUE,
                TaskDeadlockError("A task cannot await itself."),
            )
            self._cancel_after_failure(waiter)
            return
        if target.state is TaskState.SUCCEEDED:
            waiter.pending_value = target.result
            self._enqueue(waiter)
        elif target.state is TaskState.FAILED:
            waiter.pending_error = target.error or TaskSchedulerError("Awaited task failed.")
            self._enqueue(waiter)
        elif target.state is TaskState.CANCELLED:
            waiter.pending_error = TaskCancelled(f"Awaited task #{target.handle.id} was cancelled.")
            self._enqueue(waiter)
        else:
            waiter.state = TaskState.WAITING
            waiter.waiting_on = target.handle.id
            target.waiters.append(waiter.handle.id)

    def _request_completion(
        self,
        record: _TaskRecord,
        state: TaskState,
        result: Any,
        error: BaseException | None,
    ) -> None:
        if record.state.is_terminal or record.pending_completion is not None:
            return
        record.pending_completion = (state, result, error)
        if state in (TaskState.FAILED, TaskState.CANCELLED):
            for child_id in sorted(record.children):
                self._request_cancel(self._tasks[child_id])
        self._try_finalize(record)

    def _try_finalize(self, record: _TaskRecord) -> None:
        if record.pending_completion is None or record.state.is_terminal:
            return
        if any(not self._tasks[item].state.is_terminal for item in record.children):
            record.state = TaskState.WAITING
            return
        state, result, error = record.pending_completion
        record.pending_completion = None
        record.result = result
        record.error = error
        record.state = state
        if state is TaskState.FAILED:
            assert error is not None
            self._scope_record(record.scope_id).failures.append(
                TaskFailure(record.handle.id, record.parent_task_id, error)
            )

        for waiter_id in tuple(record.waiters):
            waiter = self._tasks.get(waiter_id)
            if waiter is None or waiter.state is not TaskState.WAITING:
                continue
            if waiter.waiting_on != record.handle.id:
                continue
            waiter.waiting_on = None
            if state is TaskState.SUCCEEDED:
                waiter.pending_value = result
            elif state is TaskState.FAILED:
                waiter.pending_error = error or TaskSchedulerError("Awaited task failed.")
            else:
                waiter.pending_error = TaskCancelled(f"Awaited task #{record.handle.id} was cancelled.")
            self._enqueue(waiter)
        record.waiters.clear()

        if record.parent_task_id is not None:
            parent = self._tasks[record.parent_task_id]
            parent.children.discard(record.handle.id)
            self._try_finalize(parent)

    def _cancel_after_failure(self, failed: _TaskRecord) -> None:
        ancestors: set[int] = set()
        parent_id = failed.parent_task_id
        while parent_id is not None and parent_id not in ancestors:
            ancestors.add(parent_id)
            parent_id = self._tasks[parent_id].parent_task_id
        for task_id in sorted(self._scope_record(failed.scope_id).task_ids):
            if task_id == failed.handle.id or task_id in ancestors:
                continue
            sibling = self._tasks[task_id]
            if not sibling.state.is_terminal:
                self._request_cancel(sibling)

    def _request_cancel(self, record: _TaskRecord) -> bool:
        if record.state.is_terminal:
            return False
        if record.pending_completion is not None:
            # A parent whose body returned but is still joining children can
            # itself be cancelled; the pending success must not outlive its owner.
            state, result, error = record.pending_completion
            if state is TaskState.SUCCEEDED:
                record.pending_completion = (TaskState.CANCELLED, _NO_VALUE, None)
            for child_id in sorted(record.children):
                self._request_cancel(self._tasks[child_id])
            self._try_finalize(record)
            return True
        for child_id in sorted(record.children):
            self._request_cancel(self._tasks[child_id])
        record.cancelled_requested = True
        self._enqueue(record)
        return True

    def _cancel_handle(self, handle: TaskHandle[Any]) -> bool:
        return self._request_cancel(self._record_for_handle(handle))

    def _cancel_scope(self, scope_id: int) -> None:
        scope = self._scope_record(scope_id)
        scope.cancelled = True
        for task_id in reversed(scope.task_ids):
            record = self._tasks[task_id]
            if not record.state.is_terminal:
                self._request_cancel(record)
        for task_id in reversed(scope.task_ids):
            record = self._tasks[task_id]
            if not record.state.is_terminal:
                self._force_cancel(record)

    def _force_cancel(self, record: _TaskRecord) -> None:
        for child_id in sorted(record.children, reverse=True):
            child = self._tasks[child_id]
            if not child.state.is_terminal:
                self._force_cancel(child)
        if record.state.is_terminal:
            return
        cleanup_error = None
        if record.coroutine is not None:
            try:
                record.coroutine.close()
            except BaseException as error:
                cleanup_error = error
        if cleanup_error is not None:
            self._request_completion(record, TaskState.FAILED, _NO_VALUE, cleanup_error)
        else:
            self._request_completion(record, TaskState.CANCELLED, _NO_VALUE, None)


class TaskScope:
    """Lexical task owner; scope exit joins or cancels all work it owns."""

    __slots__ = ("_scheduler", "_scope_id", "_closed")

    def __init__(self, scheduler: TaskScheduler, scope_id: int) -> None:
        self._scheduler = scheduler
        self._scope_id = scope_id
        self._closed = False

    def __enter__(self) -> TaskScope:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            if exc_type is not None:
                self.cancel()
                return False
            self.join()
            return False
        finally:
            self._closed = True
            self._scheduler._scope_record(self._scope_id).closed = True

    def _ensure_open(self) -> None:
        if self._closed or self._scheduler._scope_record(self._scope_id).closed:
            raise TaskSchedulerError("Task scope is already closed.")

    def _validate_handle(self, handle: TaskHandle[T]) -> _TaskRecord:
        record = self._scheduler._record_for_handle(handle)
        if record.scope_id != self._scope_id:
            raise TaskSchedulerError("Task handle is not owned by this scope.")
        return record

    def spawn(self, factory: TaskFactory, /, *args: Any, **kwargs: Any) -> TaskHandle[Any]:
        """Create an owned task and enqueue it without running it immediately."""
        self._ensure_open()
        return self._scheduler._spawn(self._scope_id, factory, args, kwargs)

    def yield_now(self) -> YieldNow:
        self._ensure_open()
        return self._scheduler.yield_now()

    def await_task(self, handle: TaskHandle[T]) -> AwaitTask:
        self._ensure_open()
        self._validate_handle(handle)
        return self._scheduler.await_task(handle)

    def run_one(self) -> bool:
        """Run exactly one ready task turn; useful for deterministic stepping."""
        self._ensure_open()
        try:
            return self._scheduler._run_one(self._scope_id)
        except TaskLimitError:
            self._scheduler._cancel_scope(self._scope_id)
            raise

    def await_result(self, handle: TaskHandle[T]) -> T:
        """Drive the scope until one task finishes, then return or raise its outcome."""
        self._ensure_open()
        record = self._validate_handle(handle)
        if not record.state.is_terminal:
            try:
                self._scheduler._run_scope(self._scope_id, until_task_id=record.handle.id)
            except (TaskDeadlockError, TaskLimitError):
                self._scheduler._cancel_scope(self._scope_id)
                raise
        return self._scheduler._result_for_handle(handle)

    def join(self) -> None:
        """Wait for every task and propagate all failures as a TaskGroupError."""
        self._ensure_open()
        try:
            self._scheduler._run_scope(self._scope_id)
        except (TaskDeadlockError, TaskLimitError):
            self._scheduler._cancel_scope(self._scope_id)
            raise
        failures = tuple(self._scheduler._scope_record(self._scope_id).failures)
        if failures:
            raise TaskGroupError(failures)

    def cancel(self) -> None:
        """Cancel unfinished tasks and synchronously execute generator cleanup."""
        if not self._closed:
            self._scheduler._cancel_scope(self._scope_id)

    @property
    def tasks(self) -> tuple[TaskHandle[Any], ...]:
        return tuple(
            self._scheduler._tasks[item].handle
            for item in self._scheduler._scope_record(self._scope_id).task_ids
        )

    @property
    def failures(self) -> tuple[TaskFailure, ...]:
        return tuple(sorted(
            self._scheduler._scope_record(self._scope_id).failures,
            key=lambda item: item.task_id,
        ))


__all__ = [
    "AwaitTask", "TaskCancelled", "TaskDeadlockError", "TaskFailure",
    "TaskGroupError", "TaskHandle", "TaskLimitError", "TaskScheduler",
    "TaskSchedulerError", "TaskSchedulerSnapshot", "TaskScope", "TaskState",
    "YieldNow",
]
