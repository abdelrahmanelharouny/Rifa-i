"""Deterministic structured-task scheduler used by the Python VM.

Tasks are cooperative at task boundaries, not preemptive: a task runs to
completion when awaited or when its owning scope closes. The FIFO queue makes
execution order reproducible and there are no detached/background tasks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from rifai.vm.runtime import TaskHandle, TaskStatus


class TaskExecutionError(RuntimeError):
    """A child task failed or was cancelled while its owner awaited it."""

    def __init__(self, handle: TaskHandle) -> None:
        self.handle = handle
        if handle.state is TaskStatus.FAILED:
            detail = str(handle.error) or type(handle.error).__name__
            message = f"Task {handle.task_id} ({handle.function_name}) failed: {detail}"
        else:
            message = f"Task {handle.task_id} ({handle.function_name}) was cancelled."
        super().__init__(message)


@dataclass(slots=True)
class _TaskScope:
    scope_id: int
    owner_frame_depth: int
    parent_scope_id: int | None
    children: list[TaskHandle] = field(default_factory=list)


class TaskScheduler:
    """FIFO run-to-completion scheduler with lexical parent/child ownership."""

    def __init__(self) -> None:
        self._next_scope_id = 1
        self._next_task_id = 1
        self._scopes: list[_TaskScope] = []
        self._queue: list[TaskHandle] = []

    @property
    def roots(self) -> tuple[TaskHandle, ...]:
        """Return every scope-owned handle so the VM can trace captured values."""
        return tuple(handle for scope in self._scopes for handle in scope.children)

    @property
    def depth(self) -> int:
        return len(self._scopes)

    @property
    def current_scope_id(self) -> int | None:
        return self._scopes[-1].scope_id if self._scopes else None

    def begin_scope(self, owner_frame_depth: int) -> int:
        if type(owner_frame_depth) is not int or owner_frame_depth < 0:
            raise ValueError("Task scope owner frame depth must be a non-negative integer.")
        scope_id = self._next_scope_id
        self._next_scope_id += 1
        parent = self.current_scope_id
        self._scopes.append(_TaskScope(scope_id, owner_frame_depth, parent))
        return scope_id

    def spawn(
        self,
        function_name: str,
        arguments: tuple[object, ...],
        result_type: str,
        effects: tuple[str, ...],
    ) -> TaskHandle:
        scope = self._current_scope()
        if not isinstance(function_name, str) or not function_name:
            raise ValueError("Task function name must be non-empty.")
        if not isinstance(arguments, tuple):
            raise TypeError("Task arguments must be an immutable tuple.")
        if not isinstance(result_type, str) or not result_type:
            raise ValueError("Task result type must be non-empty.")
        handle = TaskHandle(
            task_id=self._next_task_id,
            function_name=function_name,
            arguments=arguments,
            result_type=result_type,
            effects=tuple(sorted(set(effects))),
            owner_scope_id=scope.scope_id,
        )
        self._next_task_id += 1
        scope.children.append(handle)
        self._queue.append(handle)
        return handle

    def await_task(
        self,
        handle: TaskHandle,
        runner: Callable[[TaskHandle], object],
    ) -> object:
        self._assert_owned_and_active(handle)
        while handle.state not in (TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED):
            next_task = self._next_runnable(handle.owner_scope_id)
            if next_task is None:
                raise RuntimeError("Task scheduler reached a deadlock: no runnable child remains.")
            self._run(next_task, runner)
            if next_task.state is TaskStatus.FAILED:
                raise TaskExecutionError(next_task)
        handle.awaited = True
        if handle.state in (TaskStatus.FAILED, TaskStatus.CANCELLED):
            raise TaskExecutionError(handle)
        return handle.result

    def cancel(self, handle: TaskHandle) -> None:
        self._assert_owned_and_active(handle)
        if handle.state in (TaskStatus.CREATED, TaskStatus.QUEUED):
            handle.state = TaskStatus.CANCELLED
            self._queue = [item for item in self._queue if item is not handle]
        # Running tasks are never interrupted mid-instruction; tasks execute
        # run-to-completion. Cancelling a terminal task is intentionally idempotent.

    def end_scope(self, runner: Callable[[TaskHandle], object]) -> None:
        scope = self._current_scope()
        try:
            while True:
                pending = next(
                    (
                        item for item in scope.children
                        if item.state in (TaskStatus.CREATED, TaskStatus.QUEUED)
                    ),
                    None,
                )
                if pending is None:
                    break
                next_task = self._next_runnable(scope.scope_id)
                if next_task is None:
                    raise RuntimeError("Task scope could not make progress while joining children.")
                self._run(next_task, runner)
                if next_task.state is TaskStatus.FAILED:
                    raise TaskExecutionError(next_task)
        except BaseException:
            self._cancel_scope(scope)
            self._scopes.pop()
            raise
        self._scopes.pop()

    def unwind_frame(self, owner_frame_depth: int, runner: Callable[[TaskHandle], object]) -> None:
        while self._scopes and self._scopes[-1].owner_frame_depth == owner_frame_depth:
            self.end_scope(runner)

    def cancel_all(self) -> None:
        for scope in reversed(self._scopes):
            self._cancel_scope(scope)
        self._scopes.clear()
        self._queue.clear()

    def _current_scope(self) -> _TaskScope:
        if not self._scopes:
            raise RuntimeError("Task operation requires an active structured scope.")
        return self._scopes[-1]

    def _assert_owned_and_active(self, handle: TaskHandle) -> None:
        if not isinstance(handle, TaskHandle):
            raise TypeError("Expected a Task<T> handle.")
        active = {scope.scope_id for scope in self._scopes}
        if handle.owner_scope_id not in active:
            raise RuntimeError("Task handle is not owned by an active lexical scope.")
        scope = next(scope for scope in self._scopes if scope.scope_id == handle.owner_scope_id)
        if handle not in scope.children:
            raise RuntimeError("Task handle ownership metadata is inconsistent.")

    def _next_runnable(self, scope_id: int | None = None) -> TaskHandle | None:
        for handle in self._queue:
            if handle.state is not TaskStatus.QUEUED:
                continue
            if scope_id is None or handle.owner_scope_id == scope_id:
                self._queue.remove(handle)
                return handle
        return None

    @staticmethod
    def _run(handle: TaskHandle, runner: Callable[[TaskHandle], object]) -> None:
        if handle.state is not TaskStatus.QUEUED:
            return
        handle.state = TaskStatus.RUNNING
        try:
            handle.result = runner(handle)
            handle.state = TaskStatus.SUCCEEDED
        except BaseException as exc:
            handle.error = exc
            handle.state = TaskStatus.FAILED

    def _cancel_scope(self, scope: _TaskScope) -> None:
        for handle in scope.children:
            if handle.state in (TaskStatus.CREATED, TaskStatus.QUEUED):
                handle.state = TaskStatus.CANCELLED
                self._queue = [item for item in self._queue if item is not handle]
