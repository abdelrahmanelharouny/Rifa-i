# Actor Model & Safe Data Isolation

Phase 56 connects actors across the Rifa'i source language, compiler, Bytecode v11,
Python VM, and the Python host-embedding API. The VM actor scheduler is
deterministic, cooperative, and serial; it does not create operating-system
threads.

## Source-language model

An actor declaration defines private state and named message handlers. A
handler's first parameter must be \`self: Self\`. State fields require an
explicit literal default; this version accepts primitive fields and primitive
arrays. Constructor arguments are not supported yet: \`spawn Counter()\`
constructs the state from those defaults.

~~~rifai
actor Counter {
    state value: int = 0;

    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }

    fn current(self: Self) -> int {
        return self.value;
    }
}

let counter: Actor<Counter> = spawn Counter();
print(ask counter.add(5));
send counter.add(3);
print(ask counter.current());
~~~

The \`state\` introducer is contextual inside an actor body. It is not a
globally reserved identifier, so existing programs may continue to use
\`state\` as a variable, parameter, or struct field name.

\`spawn Counter()\` creates one isolated actor instance. Each instance receives
its own state. \`send actor.message(...)\` enqueues a one-way message.
\`ask actor.message(...)\` enqueues a request and returns the handler's
non-void response. Message names, arity, argument types, receiver actor type,
and response types are checked before lowering.

A message handler cannot synchronously \`ask\` another actor. This is rejected
during semantic analysis to prevent scheduler re-entry and actor-to-actor
blocking. A handler may use \`send\` to enqueue one-way work for another actor.

## Sendable and isolation rules

Primitive \`int\`, \`float\`, \`bool\`, and \`string\` values are transferable by
value. Arrays are transferable when their element type is Sendable.
Structs and enums require explicit marker conformance:

~~~rifai
struct Point { x: int, y: int, }
impl Sendable for Point;
~~~

The compiler recursively checks every nested struct field and enum payload.
An aggregate containing a non-Sendable value cannot cross an actor boundary.
Task handles and function/closure values are not Sendable. Actor references
are opaque capabilities and may be transferred only within the ActorSystem
that created them.

The VM checks transfers again at runtime. Messages, state snapshots,
replacement state, and replies are copied at each boundary. Sender-side
mutation after \`send\` therefore cannot modify the queued message or the
receiver's state. Runtime limits bound concurrent and lifetime actor count,
mailbox depth, global queued messages, nesting depth, item count, string/byte
size, and integer size.
Malformed schemas, cycles, foreign actor capabilities, unknown host objects,
and transfer-budget violations fail closed.

## Scheduling, errors, and lifecycle

Each actor mailbox is FIFO and bounded. The ActorSystem selects ready actors
round-robin and runs one message to completion per scheduler turn. \`ask\`
drives scheduler turns until its request completes. One-way messages are
drained at the outer VM execution boundary. Handler exceptions fail the actor
and reject queued requests; the VM surfaces failures from one-way messages
when it drains the scheduler.

The VM exposes its ActorSystem as \`vm.actor_system\` after execution. Host code
can inspect status and statistics and can stop or join actors. The lower-level
Python ActorSystem API also supports graceful/immediate stop, system
shutdown, request futures, bounded queues, and lifecycle inspection.

~~~python
from rifai import ActorSystem, ActorTransition

def accumulator(state, message):
    value = state + message
    return ActorTransition(value, value)

with ActorSystem(max_mailbox_size=128) as actors:
    counter = actors.spawn(accumulator, state=0, name="counter")
    print(actors.ask(counter, 42))
~~~

## Bytecode, debugging, and GC

Bytecode v11 adds actor descriptors and \`ACTOR_NEW\`, \`ACTOR_SEND\`, and
\`ACTOR_ASK\`. The serializer and verifier validate actor metadata, handler
signatures, actor references, message arity, and opcode operands. The reader
continues to accept bytecode v1 through v11.

The VM's heap-root walk includes ActorSystem-owned state and queued message
payloads. The scheduler retains only live actors in its round-robin queue; terminal
actors are removed from scheduling while their opaque identity/status records remain
available for existing ActorRefs. \`ActorSystem\` also bounds lifetime actor creation
with \`max_total_actors\` (default 65,536), separately from the concurrent \`max_actors\`
limit (default 1,024), preventing unbounded tombstone growth in long-running hosts.
Instruction-level debug snapshots expose actor ID, declared actor type, lifecycle
status, and mailbox size without exposing private actor state.
The Bytecode disassembler lists actor state layouts and message signatures.

## Native backend boundary

Phase 56 introduced the broader Actor language and the Python VM's
copy-isolated FIFO ActorSystem. Phase 58 adds a restricted Native C11 Actor
runtime: float/bool state and messages, FIFO mailbox execution, one active
handler per actor, and parallel execution across different actors. Native
handlers cannot use I/O, FFI, built-ins, closures, aggregates, nested Tasks, or
nested actor messages. Other actor programs are rejected before native code
generation; the Python VM continues to support the broader Sendable contract.

## Current language limits

- Actor constructors currently take no arguments; state comes from literal defaults.
- Actor state fields currently use primitive or primitive-array types.
- Message parameters and non-void responses may use Sendable primitive, array,
  struct, or enum values.
- The Python VM ActorSystem runs cooperatively and serially; the Native C11
  runtime serializes messages per actor while allowing different actors to run
  concurrently for the restricted scalar contract.
- Remote actors, durable mailboxes, supervision/restart strategies, and
  timeouts are not implemented.
