# Actor runtime guide

The actor runtime is currently exposed as a Python host-embedding API. It uses
deterministic cooperative scheduling and does not start threads.

## Creating an actor

~~~python
from rifai import ActorSystem, ActorTransition

def accumulator(state, message):
    value = state + message
    return ActorTransition(value, value)

with ActorSystem(max_mailbox_size=64) as actors:
    counter = actors.spawn(accumulator, state=0, name="counter")
    print(actors.ask(counter, 12))
~~~

An actor handler receives only its own state and a copied message. Returning
ActorTransition replaces the actor state and supplies the request response.
Returning any other Sendable value leaves state as-is and uses that value as
the response. A one-way send ignores the response.

## Message scheduling

Use send() for fire-and-forget messages and request() for request/reply.
request() returns ActorFuture. await_result() and ask() drive the scheduler
from ordinary host code. run_one() executes exactly one queued message;
run_until_idle() drains queued mailboxes. The scheduler selects actors in
round-robin order and preserves FIFO order within each mailbox.

Actor handlers must not re-enter the scheduler or synchronously call ask(),
await_result(), join(), run_one(), run_until_idle(), or shutdown(). Handlers
may enqueue one-way messages to other actors.

## Isolation and bounds

Every accepted message and every response is recursively copied. Runtime
arrays and structs are copied rather than shared. Actor references can be
passed only between actors in the same ActorSystem. Task handles, closures,
futures, arbitrary host objects, cycles, non-finite numbers, and values that
exceed configured transfer limits are rejected.

Each actor mailbox and the whole system have independent queue limits. A full
queue raises ActorBackpressureError. The caller decides whether to retry,
drop work, or apply domain-specific backpressure.

## Lifecycle

stop(actor, graceful=True) rejects new messages and drains accepted messages.
stop(actor, graceful=False) discards queued work and fails pending requests.
join(actor) waits for a terminal state. A handler exception fails that actor
and all queued requests. shutdown() closes every actor and the ActorSystem.

## Current boundary

These APIs are for Python applications embedding Rifa'i. The current compiler
does not parse actor declarations or emit actor bytecode, and there is no
compile-time Sendable trait yet. Native C11 and OS-thread execution are not
supported by this actor runtime.
