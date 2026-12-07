"""Deterministic actor runtime with mailbox isolation for Rifa'i host embeddings.

The scheduler is cooperative and serial. Each message is run to completion,
mailboxes are FIFO, and values cross actor boundaries only through a checked
copy operation. This module does not create operating-system threads.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Callable, Deque

from rifai.vm.runtime import ActorRef, ArrayValue, ClosureValue, EnumValue, StructValue, TaskHandle


class ActorRuntimeError(RuntimeError):
    """Base class for actor runtime failures."""


class ActorIsolationError(ActorRuntimeError):
    """A value cannot safely cross an actor boundary."""


class ActorBackpressureError(ActorRuntimeError):
    """An actor mailbox or the system-wide message budget is full."""


class ActorTerminatedError(ActorRuntimeError):
    """An operation targets an actor that no longer accepts messages."""


class ActorLimitError(ActorRuntimeError):
    """An actor runtime resource limit has been reached."""


class ActorStatus(str, Enum):
    """Observable actor lifecycle states."""

    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ActorDebugSnapshot:
    """Read-only actor lifecycle/mailbox metadata safe for debugger display."""

    actor_id: int
    name: str
    actor_type: str | None
    status: ActorStatus
    mailbox_size: int


class Sendability(str, Enum):
    """Runtime classification of a value crossing an actor boundary."""

    IMMUTABLE = "immutable"
    COPIED = "copied"
    ACTOR_REFERENCE = "actor_reference"
    UNSENDABLE = "unsendable"


@dataclass(frozen=True, slots=True)
class ActorTransition:
    """Optional explicit state replacement and response returned by a handler.

    A handler receives its actor-owned state and one isolated message. It may
    mutate the provided state in place and return an ordinary response, or
    return ActorTransition(new_state, reply) to replace state atomically after
    the handler finishes.
    """

    state: object
    reply: object = None


class ActorFuture:
    """Single-assignment request result completed by the owning ActorSystem."""

    __slots__ = ("_system_token", "actor_id", "sequence", "_done", "_value", "_error")

    def __init__(self, system_token: object, actor_id: int, sequence: int) -> None:
        self._system_token = system_token
        self.actor_id = actor_id
        self.sequence = sequence
        self._done = False
        self._value: object = None
        self._error: BaseException | None = None

    @property
    def done(self) -> bool:
        return self._done

    def result(self) -> object:
        """Return the completed response or raise its actor failure."""
        if not self._done:
            raise ActorRuntimeError(
                f"Actor request {self.sequence} has not completed; drive its ActorSystem first."
            )
        if self._error is not None:
            raise self._error
        return self._value

    def exception(self) -> BaseException | None:
        """Return the completed error, or None while pending/successful."""
        return self._error if self._done else None

    def _resolve(self, value: object) -> None:
        if not self._done:
            self._value = value
            self._done = True

    def _reject(self, error: BaseException) -> None:
        if not self._done:
            self._error = error
            self._done = True

    def __repr__(self) -> str:
        state = "done" if self._done else "pending"
        return f"<actor-request {self.sequence} {state}>"


@dataclass(slots=True)
class _Envelope:
    sequence: int
    payload: object
    future: ActorFuture | None = None


@dataclass(slots=True)
class _ActorCell:
    actor_id: int
    name: str
    actor_type: str | None
    handler: Callable[[object, object], object] | None
    state: object
    mailbox: Deque[_Envelope] = field(default_factory=deque)
    status: ActorStatus = ActorStatus.RUNNING
    failure: BaseException | None = None


@dataclass(frozen=True, slots=True)
class ActorSystemStatistics:
    """Immutable counters suitable for diagnostics and monitoring."""

    actors_created: int
    active_actors: int
    messages_sent: int
    messages_processed: int
    messages_failed: int
    queued_messages: int
    maximum_observed_mailbox_depth: int


class ActorExecutionError(ActorRuntimeError):
    """An actor handler failed; the actor is permanently failed in this phase."""

    def __init__(self, actor_id: int, actor_name: str, cause: BaseException) -> None:
        self.actor_id = actor_id
        self.actor_name = actor_name
        self.cause = cause
        detail = str(cause) or type(cause).__name__
        super().__init__(f"Actor {actor_name}#{actor_id} failed while handling a message: {detail}")


class ActorSystem:
    """Deterministic, bounded mailbox scheduler for isolated actor state.

    Actors are scheduled round-robin. A selected mailbox processes exactly one
    message per scheduler step, and each handler runs to completion. Message,
    initial-state, replacement-state, and response values are copied at every
    boundary. Actor references are the only non-value capabilities that may be
    transferred, and only within the same system.
    """

    def __init__(
        self,
        *,
        max_actors: int = 1_024,
        max_total_actors: int = 65_536,
        max_mailbox_size: int = 1_024,
        max_queued_messages: int = 100_000,
        max_transfer_depth: int = 64,
        max_transfer_items: int = 100_000,
        max_string_length: int = 16 * 1024 * 1024,
        max_bytes_length: int = 16 * 1024 * 1024,
        max_integer_bits: int = 1_000_000,
    ) -> None:
        limits = {
            "max_actors": max_actors,
            "max_total_actors": max_total_actors,
            "max_mailbox_size": max_mailbox_size,
            "max_queued_messages": max_queued_messages,
            "max_transfer_depth": max_transfer_depth,
            "max_transfer_items": max_transfer_items,
            "max_string_length": max_string_length,
            "max_bytes_length": max_bytes_length,
            "max_integer_bits": max_integer_bits,
        }
        for name, value in limits.items():
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")

        if max_total_actors < max_actors:
            raise ValueError("max_total_actors must be greater than or equal to max_actors.")

        self.max_actors = max_actors
        self.max_total_actors = max_total_actors
        self.max_mailbox_size = max_mailbox_size
        self.max_queued_messages = max_queued_messages
        self.max_transfer_depth = max_transfer_depth
        self.max_transfer_items = max_transfer_items
        self.max_string_length = max_string_length
        self.max_bytes_length = max_bytes_length
        self.max_integer_bits = max_integer_bits

        self._token = object()
        self._cells: dict[int, _ActorCell] = {}
        self._order: list[int] = []
        self._next_actor_id = 1
        self._next_sequence = 1
        self._round_robin_cursor = 0
        self._queued_messages = 0
        self._running_actor_id: int | None = None
        self._closed = False

        self._messages_sent = 0
        self._messages_processed = 0
        self._messages_failed = 0
        self._maximum_observed_mailbox_depth = 0

    @property
    def current_actor_id(self) -> int | None:
        """Return the actor whose message handler is currently executing."""
        return self._running_actor_id

    def spawn(
        self,
        handler: Callable[[object, object], object],
        *,
        state: object = None,
        name: str | None = None,
        actor_type: str | None = None,
    ) -> ActorRef:
        """Create an actor with a private copy of its initial state."""
        self._ensure_open()
        if not callable(handler):
            raise TypeError("Actor handler must be callable.")
        if name is None:
            name = f"actor-{self._next_actor_id}"
        if not isinstance(name, str) or not name or len(name) > 128:
            raise ValueError("Actor name must be a non-empty string of at most 128 characters.")
        if actor_type is not None and (
            not isinstance(actor_type, str) or not actor_type
            or len(actor_type) > 128
        ):
            raise ValueError("actor_type must be a non-empty string of at most 128 characters, or None.")
        if len(self._cells) >= self.max_total_actors:
            raise ActorLimitError(
                f"Actor lifetime creation limit ({self.max_total_actors}) exceeded."
            )
        if self._active_actor_count() >= self.max_actors:
            raise ActorLimitError(f"Actor limit ({self.max_actors}) exceeded.")

        owned_state = self.copy_for_transfer(state)
        actor_id = self._next_actor_id
        self._next_actor_id += 1
        cell = _ActorCell(actor_id, name, actor_type, handler, owned_state)
        self._cells[actor_id] = cell
        self._order.append(actor_id)
        return ActorRef(self._token, actor_id, name, actor_type)

    def send(self, actor: ActorRef, message: object) -> int:
        """Enqueue a one-way message and return its monotonically increasing id."""
        return self._enqueue(actor, message, want_reply=False)

    def request(self, actor: ActorRef, message: object) -> ActorFuture:
        """Enqueue a request and return a future completed by the actor reply."""
        future = self._enqueue(actor, message, want_reply=True)
        if not isinstance(future, ActorFuture):
            raise AssertionError("Request enqueue did not create a future.")
        return future

    def ask(
        self,
        actor: ActorRef,
        message: object,
        *,
        max_steps: int | None = None,
    ) -> object:
        """Send a request and cooperatively drive the system until its reply."""
        # Reject before enqueueing so a nested synchronous wait cannot leave
        # a side-effecting request queued after the wait is rejected.
        if self._running_actor_id is not None:
            raise ActorRuntimeError(
                "A handler cannot synchronously wait for another actor request; use send() instead."
            )
        return self.await_result(self.request(actor, message), max_steps=max_steps)

    def await_result(
        self,
        future: ActorFuture,
        *,
        max_steps: int | None = None,
    ) -> object:
        """Drive scheduler turns until a request completes, then return its reply."""
        self._assert_future(future)
        self._validate_step_limit(max_steps)
        if self._running_actor_id is not None:
            raise ActorRuntimeError(
                "A handler cannot synchronously wait for another actor request; use send() instead."
            )

        steps = 0
        while not future.done:
            if max_steps is not None and steps >= max_steps:
                raise ActorLimitError(f"Actor wait exceeded its step limit ({max_steps}).")
            if not self.run_one():
                raise ActorRuntimeError(
                    f"Actor request {future.sequence} is pending but the system has no runnable message."
                )
            steps += 1
        return future.result()

    def run_one(self) -> bool:
        """Run one queued message to completion; return False when all mailboxes are idle."""
        self._ensure_open(allow_closed=True)
        if self._running_actor_id is not None:
            raise ActorRuntimeError("Actor scheduler re-entry is not allowed.")

        cell = self._next_ready_actor()
        if cell is None:
            return False

        envelope = cell.mailbox.popleft()
        self._queued_messages -= 1
        self._running_actor_id = cell.actor_id
        try:
            # Handlers never receive the committed actor-owned object. They
            # work on a private copy so exceptions cannot leak partial mutation.
            working_state = self.copy_for_transfer(cell.state)
            handler = cell.handler
            if handler is None:
                raise ActorTerminatedError(
                    f"Actor {cell.name}#{cell.actor_id} no longer has an active handler."
                )
            outcome = handler(working_state, envelope.payload)
            replacement = working_state
            if isinstance(outcome, ActorTransition):
                replacement = self.copy_for_transfer(outcome.state)
                response = outcome.reply
            else:
                response = outcome

            # Validate and materialize the reply before committing actor state.
            # If response transfer fails, neither replacement nor in-place
            # mutations to the working copy become visible.
            transferred_response = (
                self.copy_for_transfer(response)
                if envelope.future is not None
                else None
            )
            if cell.status is not ActorStatus.STOPPED:
                cell.state = replacement
            if envelope.future is not None:
                envelope.future._resolve(transferred_response)
            self._messages_processed += 1
        except Exception as exc:
            self._messages_failed += 1
            cell.status = ActorStatus.FAILED
            cell.failure = exc
            failure = ActorExecutionError(cell.actor_id, cell.name, exc)
            if envelope.future is not None:
                envelope.future._reject(failure)
            self._fail_queued_messages(cell, failure)
            self._retire(cell)
        finally:
            self._running_actor_id = None
            if cell.status is ActorStatus.STOPPING and not cell.mailbox:
                cell.status = ActorStatus.STOPPED
                self._retire(cell)
        return True

    def run_until_idle(self, *, max_steps: int | None = None) -> int:
        """Drain all currently queued messages, preserving round-robin fairness."""
        self._validate_step_limit(max_steps)
        if self._running_actor_id is not None:
            raise ActorRuntimeError("An actor handler cannot recursively drain its ActorSystem.")
        steps = 0
        while self._has_queued_messages():
            if max_steps is not None and steps >= max_steps:
                raise ActorLimitError(f"Actor drain exceeded its step limit ({max_steps}).")
            if not self.run_one():
                break
            steps += 1
        return steps

    def stop(self, actor: ActorRef, *, graceful: bool = True) -> None:
        """Stop an actor, optionally draining already accepted messages first."""
        if type(graceful) is not bool:
            raise TypeError("graceful must be a boolean.")
        cell = self._cell_for(actor)
        if cell.status in (ActorStatus.STOPPED, ActorStatus.FAILED):
            return
        if graceful:
            cell.status = ActorStatus.STOPPING
            if not cell.mailbox and self._running_actor_id != cell.actor_id:
                cell.status = ActorStatus.STOPPED
                self._retire(cell)
            return

        failure = ActorTerminatedError(
            f"Actor {cell.name}#{cell.actor_id} was stopped before queued messages were handled."
        )
        self._fail_queued_messages(cell, failure)
        cell.status = ActorStatus.STOPPED
        self._retire(cell)

    def join(self, actor: ActorRef, *, max_steps: int | None = None) -> ActorStatus:
        """Wait until an actor reaches a terminal lifecycle state."""
        self._validate_step_limit(max_steps)
        cell = self._cell_for(actor)
        if self._running_actor_id is not None:
            raise ActorRuntimeError("An actor handler cannot synchronously join an actor.")
        steps = 0
        while cell.status in (ActorStatus.RUNNING, ActorStatus.STOPPING):
            if max_steps is not None and steps >= max_steps:
                raise ActorLimitError(f"Actor join exceeded its step limit ({max_steps}).")
            if not self.run_one():
                raise ActorRuntimeError(
                    f"Actor {cell.name}#{cell.actor_id} cannot make progress while joining."
                )
            steps += 1
        if cell.status is ActorStatus.FAILED:
            assert cell.failure is not None
            raise ActorExecutionError(cell.actor_id, cell.name, cell.failure)
        return cell.status

    def shutdown(self, *, graceful: bool = True, max_steps: int | None = None) -> None:
        """Stop every actor and close the system to future creation and sends."""
        if type(graceful) is not bool:
            raise TypeError("graceful must be a boolean.")
        self._validate_step_limit(max_steps)
        if self._running_actor_id is not None:
            raise ActorRuntimeError("An actor handler cannot shut down its ActorSystem.")
        for cell in self._cells.values():
            if cell.status is ActorStatus.RUNNING:
                self.stop(
                    ActorRef(self._token, cell.actor_id, cell.name, cell.actor_type),
                    graceful=graceful,
                )
        if graceful:
            self.run_until_idle(max_steps=max_steps)
            for cell in self._cells.values():
                if cell.status is ActorStatus.STOPPING and not cell.mailbox:
                    cell.status = ActorStatus.STOPPED
        self._closed = True

    def status(self, actor: ActorRef) -> ActorStatus:
        """Return the lifecycle state without exposing actor-owned data."""
        return self._cell_for(actor).status

    def mailbox_size(self, actor: ActorRef) -> int:
        """Return the number of accepted messages awaiting that actor."""
        return len(self._cell_for(actor).mailbox)

    def copy_for_transfer(self, value: object) -> object:
        """Validate and copy a value using this system's Sendable boundary rules."""
        remaining = [self.max_transfer_items]
        active: set[int] = set()

        def visit(item: object, depth: int) -> object:
            if depth > self.max_transfer_depth:
                raise ActorIsolationError(
                    f"Actor transfer nesting limit ({self.max_transfer_depth}) exceeded."
                )
            remaining[0] -= 1
            if remaining[0] < 0:
                raise ActorIsolationError(
                    f"Actor transfer item limit ({self.max_transfer_items}) exceeded."
                )

            kind = type(item)
            if item is None or kind is bool:
                return item
            if kind is bytes:
                if len(item) > self.max_bytes_length:
                    raise ActorIsolationError("Byte string exceeds the actor transfer length limit.")
                return item
            if kind is int:
                if item.bit_length() > self.max_integer_bits:
                    raise ActorIsolationError("Integer exceeds the actor transfer bit limit.")
                return item
            if kind is float:
                if not math.isfinite(item):
                    raise ActorIsolationError("Non-finite floats are not Sendable.")
                return item
            if kind is str:
                if len(item) > self.max_string_length:
                    raise ActorIsolationError("String exceeds the actor transfer length limit.")
                return item

            if isinstance(item, ActorRef):
                if item._system_token is not self._token or item.actor_id not in self._cells:
                    raise ActorIsolationError(
                        "Actor references can only be transferred within their owning ActorSystem; foreign system reference rejected."
                    )
                # The system token and ID alone are insufficient: a forged
                # reference could reuse them with a different declared name/type.
                self._cell_for(item)
                return item
            if isinstance(item, (ClosureValue, TaskHandle, ActorFuture)):
                raise ActorIsolationError(
                    f"{type(item).__name__} values cannot cross actor boundaries."
                )

            identity = id(item)
            if identity in active:
                raise ActorIsolationError("Cyclic values cannot cross actor boundaries.")
            active.add(identity)
            try:
                if isinstance(item, ArrayValue):
                    if not isinstance(item.element_type, str) or type(item.items) is not list:
                        raise ActorIsolationError("Malformed runtime array cannot cross actor boundaries.")
                    if len(item.items) > self.max_transfer_items:
                        raise ActorIsolationError("Runtime array exceeds the actor transfer item limit.")
                    if not all(self._matches_transfer_type(value, item.element_type) for value in item.items):
                        raise ActorIsolationError(
                            f"Runtime array contains a value that does not match '{item.element_type}'."
                        )
                    return ArrayValue(
                        item.element_type,
                        [visit(value, depth + 1) for value in item.items],
                    )

                if isinstance(item, StructValue):
                    if (
                        not isinstance(item.type_name, str)
                        or type(item.field_types) is not dict
                        or type(item.fields) is not dict
                    ):
                        raise ActorIsolationError("Malformed runtime struct cannot cross actor boundaries.")
                    copied_types: dict[str, str] = {}
                    copied_fields: dict[str, object] = {}
                    for field_name, field_type in item.field_types.items():
                        if not isinstance(field_name, str) or not isinstance(field_type, str):
                            raise ActorIsolationError("Malformed runtime struct schema.")
                        copied_types[field_name] = field_type
                    if set(item.fields) != set(copied_types):
                        raise ActorIsolationError("Runtime struct fields do not match its declared schema.")
                    for field_name, field_value in item.fields.items():
                        expected_type = copied_types[field_name]
                        if not self._matches_transfer_type(field_value, expected_type):
                            raise ActorIsolationError(
                                f"Struct field '{field_name}' does not match declared type '{expected_type}'."
                            )
                        copied_fields[field_name] = visit(field_value, depth + 1)
                    return StructValue(item.type_name, copied_types, copied_fields)

                if isinstance(item, EnumValue):
                    if not isinstance(item.type_name, str) or not isinstance(item.variant, str):
                        raise ActorIsolationError("Malformed runtime enum cannot cross actor boundaries.")
                    return EnumValue(
                        item.type_name,
                        item.variant,
                        tuple(visit(value, depth + 1) for value in item.payloads),
                    )

                if kind is tuple:
                    if len(item) > self.max_transfer_items:
                        raise ActorIsolationError("Tuple exceeds the actor transfer item limit.")
                    return tuple(visit(value, depth + 1) for value in item)
                if kind is list:
                    if len(item) > self.max_transfer_items:
                        raise ActorIsolationError("List exceeds the actor transfer item limit.")
                    return [visit(value, depth + 1) for value in item]
                if kind is dict:
                    if len(item) > self.max_transfer_items:
                        raise ActorIsolationError("Dictionary exceeds the actor transfer item limit.")
                    copied: dict[str, object] = {}
                    for key, value in item.items():
                        if type(key) is not str:
                            raise ActorIsolationError("Transferred dictionary keys must be strings.")
                        if len(key) > self.max_string_length:
                            raise ActorIsolationError("Dictionary key exceeds the actor transfer length limit.")
                        copied[key] = visit(value, depth + 1)
                    return copied
            finally:
                active.remove(identity)

            raise ActorIsolationError(
                f"Values of type {type(item).__name__} are not Sendable."
            )

        return visit(value, 0)

    def is_sendable(self, value: object) -> bool:
        """Return whether a value passes this ActorSystem's transfer validation."""
        return self.classify_sendability(value) is not Sendability.UNSENDABLE

    def _matches_transfer_type(self, value: object, type_name: str, *, depth: int = 0) -> bool:
        """Check runtime aggregate metadata before accepting it across a boundary."""
        if depth > 64 or not isinstance(type_name, str) or not type_name:
            return False
        if type_name == "int":
            return type(value) is int
        if type_name == "float":
            return type(value) is float and math.isfinite(value)
        if type_name == "bool":
            return type(value) is bool
        if type_name == "string":
            return type(value) is str
        if type_name.startswith("Actor<") and type_name.endswith(">"):
            if not isinstance(value, ActorRef):
                return False
            try:
                cell = self._cell_for(value)
            except (TypeError, ActorIsolationError):
                return False
            return cell.actor_type == type_name[6:-1]
        if type_name.endswith("[]"):
            element_type = type_name[:-2]
            return (
                bool(element_type)
                and isinstance(value, ArrayValue)
                and value.element_type == element_type
                and type(value.items) is list
                and all(
                    self._matches_transfer_type(item, element_type, depth=depth + 1)
                    for item in value.items
                )
            )
        return (
            isinstance(value, (StructValue, EnumValue))
            and value.type_name == type_name
        )

    def classify_sendability(self, value: object) -> Sendability:
        """Classify a value using the same fail-closed rules as actual transfer."""
        try:
            self.copy_for_transfer(value)
        except ActorIsolationError:
            return Sendability.UNSENDABLE
        if isinstance(value, ActorRef):
            return Sendability.ACTOR_REFERENCE
        if value is None or type(value) in (bool, int, float, str, bytes):
            return Sendability.IMMUTABLE
        return Sendability.COPIED


    def debug_snapshot(self) -> tuple[ActorDebugSnapshot, ...]:
        """Return immutable lifecycle/mailbox metadata without exposing actor state."""
        return tuple(
            ActorDebugSnapshot(
                actor_id=cell.actor_id,
                name=cell.name,
                actor_type=cell.actor_type,
                status=cell.status,
                mailbox_size=len(cell.mailbox),
            )
            for cell in sorted(self._cells.values(), key=lambda item: item.actor_id)
        )

    @property
    def is_running_handler(self) -> bool:
        """Return whether the scheduler is currently executing an actor handler."""
        return self._running_actor_id is not None

    @property
    def roots(self):
        """Yield actor-owned values that must remain live while this system exists."""
        for cell in self._cells.values():
            yield cell.state
            for envelope in cell.mailbox:
                yield envelope.payload

    def raise_if_failed(self) -> None:
        """Raise the first actor failure observed while draining one-way messages."""
        for cell in self._cells.values():
            if cell.status is ActorStatus.FAILED:
                assert cell.failure is not None
                raise ActorExecutionError(cell.actor_id, cell.name, cell.failure)

    @property
    def statistics(self) -> ActorSystemStatistics:
        """Return an immutable snapshot of scheduler and mailbox counters."""
        return ActorSystemStatistics(
            actors_created=len(self._cells),
            active_actors=self._active_actor_count(),
            messages_sent=self._messages_sent,
            messages_processed=self._messages_processed,
            messages_failed=self._messages_failed,
            queued_messages=self._queued_messages,
            maximum_observed_mailbox_depth=self._maximum_observed_mailbox_depth,
        )

    def __enter__(self) -> ActorSystem:
        self._ensure_open()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.shutdown(graceful=exc_type is None)

    def _enqueue(
        self,
        actor: ActorRef,
        message: object,
        *,
        want_reply: bool,
    ) -> int | ActorFuture:
        self._ensure_open()
        cell = self._cell_for(actor)
        if cell.status is not ActorStatus.RUNNING:
            raise ActorTerminatedError(
                f"Actor {cell.name}#{cell.actor_id} is {cell.status.value} and does not accept messages."
            )
        if len(cell.mailbox) >= self.max_mailbox_size:
            raise ActorBackpressureError(
                f"Actor mailbox for {cell.name}#{cell.actor_id} is full "
                f"(limit {self.max_mailbox_size})."
            )
        if self._queued_messages >= self.max_queued_messages:
            raise ActorBackpressureError(
                f"Actor system message budget ({self.max_queued_messages}) is full."
            )

        isolated_message = self.copy_for_transfer(message)
        sequence = self._next_sequence
        self._next_sequence += 1
        future = ActorFuture(self._token, cell.actor_id, sequence) if want_reply else None
        cell.mailbox.append(_Envelope(sequence, isolated_message, future))
        self._queued_messages += 1
        self._messages_sent += 1
        self._maximum_observed_mailbox_depth = max(
            self._maximum_observed_mailbox_depth,
            len(cell.mailbox),
        )
        return future if future is not None else sequence

    def _next_ready_actor(self) -> _ActorCell | None:
        if not self._order:
            return None
        count = len(self._order)
        for offset in range(count):
            index = (self._round_robin_cursor + offset) % count
            actor_id = self._order[index]
            cell = self._cells[actor_id]
            if cell.mailbox:
                self._round_robin_cursor = (index + 1) % count
                return cell
        return None

    def _fail_queued_messages(self, cell: _ActorCell, error: BaseException) -> None:
        while cell.mailbox:
            envelope = cell.mailbox.popleft()
            self._queued_messages -= 1
            if envelope.future is not None:
                envelope.future._reject(error)

    def _retire(self, cell: _ActorCell) -> None:
        """Remove a terminal actor from scheduling while preserving its identity record."""
        if cell.status not in (ActorStatus.STOPPED, ActorStatus.FAILED):
            raise ActorRuntimeError("Only terminal actors can be retired.")
        try:
            index = self._order.index(cell.actor_id)
        except ValueError:
            index = -1
        if index >= 0:
            self._order.pop(index)
            if not self._order:
                self._round_robin_cursor = 0
            else:
                if index < self._round_robin_cursor:
                    self._round_robin_cursor -= 1
                if self._round_robin_cursor >= len(self._order):
                    self._round_robin_cursor = 0
        # A stopped actor has no future work. Release its callback closure,
        # which may otherwise retain an entire host or VM execution graph.
        cell.handler = None
        if cell.status is ActorStatus.STOPPED:
            cell.state = None

    def _cell_for(self, actor: ActorRef) -> _ActorCell:
        if not isinstance(actor, ActorRef):
            raise TypeError("Expected an ActorRef.")
        if actor._system_token is not self._token:
            raise ActorIsolationError("ActorRef belongs to a different ActorSystem.")
        cell = self._cells.get(actor.actor_id)
        if cell is None or cell.name != actor.name or cell.actor_type != actor.actor_type:
            raise ActorIsolationError("ActorRef identity or declared actor type is invalid.")
        return cell

    def _assert_future(self, future: ActorFuture) -> None:
        if not isinstance(future, ActorFuture) or future._system_token is not self._token:
            raise ActorIsolationError("Actor request belongs to a different ActorSystem.")

    def _active_actor_count(self) -> int:
        # _order contains only live actors; terminal entries stay in _cells as
        # small identity/lifecycle records so old ActorRefs remain inspectable.
        return len(self._order)

    def _has_queued_messages(self) -> bool:
        return self._queued_messages > 0

    def _ensure_open(self, *, allow_closed: bool = False) -> None:
        if self._closed and not allow_closed:
            raise ActorTerminatedError("ActorSystem has been shut down.")

    @staticmethod
    def _validate_step_limit(max_steps: int | None) -> None:
        if max_steps is not None and (type(max_steps) is not int or max_steps < 1):
            raise ValueError("max_steps must be a positive integer or None.")
