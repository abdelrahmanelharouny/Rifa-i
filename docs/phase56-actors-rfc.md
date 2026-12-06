# Phase 56 — Actor Model & Safe Data Isolation

**Repository phase:** 56  
**Roadmap phase:** 55  
**Implementation branch:** \`phase56-actor-model-safe-data-isolation\`  
**Status:** Source-language, compiler, Bytecode v11, and Python VM integration implemented. Native parallel execution is explicitly deferred.

## Design goals

Rifa'i actors own their mutable state and communicate through bounded FIFO
mailboxes. An actor declaration defines its private state and public message
handlers. Actor references are opaque capabilities, not pointers to state.
Only Sendable values cross actor boundaries, and every transfer is validated
and copied by the runtime.

The first language runtime is deterministic, cooperative, and serial. One
scheduler turn runs one complete message handler. This gives a reproducible
message-processing contract without claiming OS-thread parallelism.

## Source syntax

~~~rifai
actor Counter {
    state value: int = 0;

    fn increment(self: Self) -> int {
        self.value = self.value + 1;
        return self.value;
    }
}

let counter: Actor<Counter> = spawn Counter();
print(ask counter.increment());
send counter.increment();
~~~

The parser produces dedicated actor declarations, state-field nodes, message
metadata, and ask/send expressions. The contextual \`state\` introducer is
recognized only inside actor declarations, preserving its use as an ordinary
identifier elsewhere.

The GenericSpecializer lowers each actor to a private state layout and
generated handler functions. Semantic analysis binds Actor<T> references and
message contracts, checks receiver type, method existence, argument arity and
types, and response types. A void handler must be invoked with \`send\`, not
\`ask\`. Actor handlers cannot synchronously \`ask\` another actor; one-way
\`send\` is the non-blocking cross-actor operation.

## Sendable and copy isolation

Primitive values transfer by value. Arrays transfer only when their element
type is Sendable. User-defined structs/enums require explicit
\`impl Sendable for Type;\` marker conformance and recursive validation of all
nested fields and enum payloads. Task handles, closures, unresolved types,
unknown host objects, recursive aggregate layouts, cycles, foreign actor
references, and over-limit values are rejected.

The compiler enforces Sendable on actor state, message arguments, and
non-void responses. The VM repeats validation at the actual transfer boundary.
Initial state, message arguments, state replacement, and replies are copied.
Handlers execute against a private state snapshot; the ActorSystem commits the
new state only after the handler and reply complete successfully.

Actor references carry an ActorSystem capability identity and a declared actor
type. They may be transferred only inside their owning ActorSystem.

## Scheduler and lifecycle invariants

1. Only one handler runs at a time in the current Python VM scheduler.
2. A handler receives its own actor state and a copied message.
3. Each mailbox is FIFO and bounded; the total message queue is also bounded.
4. Actor selection is round-robin, one message per scheduler turn.
5. \`ask\` drives scheduler turns until that request future completes.
6. Handlers cannot re-enter the scheduler or synchronously wait for another
   actor. They may enqueue one-way messages to other actors.
7. Graceful stop drains accepted messages; immediate stop discards queued
   work and fails pending requests.
8. Handler failure transitions the actor to FAILED and rejects queued requests.
9. The VM drains one-way messages at the outer execution boundary and surfaces
   actor failures to the caller.

The Python ActorSystem host API additionally exposes request futures, status,
join, graceful/immediate stop, shutdown, queue statistics, and transfer
classification. It remains available for Python applications embedding Rifa'i.

## IR, Bytecode, VM, and debugger

IR includes actor descriptors and side-effectful actor creation/send/ask
operations. The IR verifier checks actor receiver types, handler metadata,
argument counts, and response types. Actor operations are classified as
observable and potentially trapping so optimization cannot erase or reorder
message effects.

Bytecode v11 adds actor descriptors and the \`ACTOR_NEW\`, \`ACTOR_SEND\`, and
\`ACTOR_ASK\` instructions. The serializer records actor state layouts and
message signatures. The bytecode verifier rejects unknown actors, missing
handlers, mismatched handler signatures, wrong message arity, and invalid
ask-to-void operations. Bytecode v1 through v11 remain readable.

The VM owns the ActorSystem for source execution. Child Task VMs share that
system, permitting Sendable actor references to cross task boundaries without
creating a second scheduler. ActorSystem state and pending messages are
included in GC roots. Instruction snapshots expose read-only actor lifecycle
and mailbox metadata, while the disassembler lists actor declarations and
message contracts without exposing runtime state.

## Native boundary and non-goals

The Native C11 backend explicitly rejects actor-bearing IR. Phase 56 does not
claim worker threads, native parallel actors, lock-free mailboxes, synchronized
shared allocation/GC, remote actors, durable mailboxes, actor supervision,
restart policies, or timeouts. Native parallel execution is reserved for the
next roadmap phase.

The current source syntax also has deliberate boundaries: actor constructors
have no parameters, and actor state fields use primitive or primitive-array
literal defaults. Message arguments and non-void responses may use any
compiler-proven Sendable values supported by the language.

## Acceptance evidence

The implementation is covered by runtime actor tests for FIFO, round-robin
fairness, copy isolation, backpressure, request/reply, lifecycle, failure
propagation, and foreign-reference rejection; source-language tests for
parser/semantic validation, actor creation, independent instances, ask/send,
cross-actor sends, Task-child integration, Sendable aggregate messages, and
negative Sendable cases; and Bytecode v11 serialization/verifier tests,
forged-metadata rejection, Native boundary tests, GC-root/debugger snapshots,
and actor-aware disassembly tests.

Repository CI validates Python 3.11–3.14, Windows Native runtime tests,
deterministic fuzzing, Assurance/production acceptance, VSIX packaging, and
Python wheel/sdist build plus isolated installation.
