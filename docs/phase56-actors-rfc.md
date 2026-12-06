# Phase 56 — Actor Model & Safe Data Isolation

**Repository phase:** 56  
**Roadmap phase:** 55  
**Implementation branch:** phase56-actor-model-safe-data-isolation  
**Status:** Runtime foundation implemented; source-language integration remains open.

## Design goals

Rifa'i actors own their mutable state and communicate through bounded FIFO
mailboxes. The first runtime implementation uses deterministic cooperative
scheduling, matching the execution model established by repository Phase 55.
It does not create operating-system threads and does not claim parallel execution.

The implementation establishes these runtime invariants:

1. An actor handler is the only code that receives its actor-owned state.
2. Initial state, messages, replacement state, and replies are validated and
   copied when they cross an actor boundary.
3. Primitive values and finite numeric values transfer by value.
4. Runtime arrays and structs transfer as independent copies; immutable enum
   values are recursively copied when their payloads contain mutable values.
5. Actor references are opaque capabilities and may only be transferred inside
   their creating ActorSystem.
6. ClosureValue, TaskHandle, ActorFuture, arbitrary host objects, cyclic
   structures, non-finite floats, and over-limit payloads are rejected.
7. Mailboxes are FIFO and bounded. A full mailbox or system queue produces
   ActorBackpressureError rather than unbounded memory growth.
8. One scheduler turn processes one message. Actors are selected round-robin,
   and each handler runs to completion.
9. Graceful stop drains accepted messages; immediate stop discards queued
   messages and fails pending requests. Handler failure terminates the actor
   and fails every queued request.
10. The host owns the ActorSystem lifetime; shutdown prevents new actor
    creation and new messages.

## Host embedding API

The Python runtime exports ActorSystem, ActorRef, ActorFuture, ActorStatus,
ActorTransition, and the actor-specific exceptions from rifai.vm and rifai.

An actor handler has the shape:

~~~python
def handler(state, message):
    # Update this actor's private state.
    next_state = state + message
    return ActorTransition(next_state, next_state)

system = ActorSystem(max_mailbox_size=128)
counter = system.spawn(handler, state=0, name="counter")
answer = system.ask(counter, 41)
assert answer == 41
system.stop(counter)
system.join(counter)
system.shutdown()
~~~

For one-way communication, use send() followed by run_one() or
run_until_idle(). For request/reply, request() returns an ActorFuture and
await_result() drives deterministic scheduler turns until the reply is ready.
ask() is the synchronous convenience form for host code outside actor handlers.

## Scheduling and failure semantics

The runtime is serial and deterministic for a fixed message-enqueue order.
It is not a preemptive scheduler. A handler cannot recursively enter the
scheduler or synchronously wait for another actor; it may enqueue a one-way
message to another actor. Round-robin selection prevents a mailbox with a
continuous backlog from monopolizing every scheduler turn.

An exception from a handler fails the actor permanently for this phase.
Messages already queued for that actor are discarded and pending request
futures receive ActorExecutionError. Supervision, restart strategies,
timeouts, remote actors, and durable mailboxes are not implemented here.

## Safe transfer rules

Values are accepted only from an explicit allowlist. Rifa'i primitive values
and finite numbers are passed by value. Arrays, structs, enums, tuples, lists,
and string-keyed dictionaries are recursively copied. This is a transfer
policy, not shared-memory synchronization: the sender can continue mutating
its original object without changing the receiver's message. ActorRef is a
capability that remains bound to one ActorSystem. Closures, tasks, futures,
unknown Python objects, cyclic graphs, and resource-limit violations fail
closed.

The runtime exposes classify_sendability() with IMMUTABLE, COPIED,
ACTOR_REFERENCE, and UNSENDABLE outcomes, and is_sendable() uses the exact same
validation as the copy operation. The runtime checks are authoritative at the
host boundary. They do not amount to a compiler-proven Sendable trait for
Rifa'i source types.

## Explicit implementation boundary

This phase adds the actor runtime and host embedding API, but does not yet add
actor declarations, actor state declarations, send/ask syntax, actor-specific
bytecode operations, or static Sendable trait derivation to .rif source files.
Those require coordinated frontend, semantic, IR, bytecode, debugger, and
Native backend integration and must not be represented as supported language
syntax until implemented and tested. Native parallel execution is separately
planned for a later repository phase.

## Acceptance evidence

The Phase 56 test suite exercises mailbox FIFO, round-robin fairness, request
and reply copying, mutable state ownership, actor reference confinement,
rejection of task/closure handles, cycles and transfer limits, backpressure,
graceful and immediate stop, handler failure, join, shutdown, and scheduler
re-entry protection.
