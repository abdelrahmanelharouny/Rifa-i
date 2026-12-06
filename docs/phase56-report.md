# Phase 56 — Actor Model & Safe Data Isolation

**Repository phase:** 56  
**Roadmap phase:** 55  
**Status:** Complete and merged into \`main\` by PR #60 on December 6, 2026. The source-language, compiler, Bytecode v11, and Python VM integration is part of the main branch. Native parallel execution remains explicitly out of scope.

## Scope and execution contract

Phase 56 adds isolated actors to Rifa'i. An actor owns private mutable state and processes messages through a bounded FIFO mailbox. The current VM scheduler is deterministic, cooperative, and serial: one selected actor processes one message to completion per scheduler turn. This phase does **not** provide OS-thread parallelism.

## Delivered implementation

### Source language and frontend

- Added actor declarations and dedicated AST nodes for actor state fields, message handlers, \`ask\`, and \`send\`.
- Added the \`Actor<T>\` static type and actor instance creation with \`spawn ActorName()\`.
- Added the contextual \`state\` field introducer inside actor declarations. It is deliberately not a globally reserved identifier, preserving existing uses of \`state\` as a variable, parameter, or ordinary struct field.
- Actor handlers use \`self: Self\` as their first parameter.
- Actor constructors currently take no arguments. State is initialized from explicit literal defaults; supported actor state fields in this phase are primitives and primitive arrays.
- Added semantic binding and validation for receiver type, message existence, argument count and types, response types, and task-handle boundaries.
- A void handler is invoked with \`send\`; using \`ask\` on a void handler is a compile-time error.
- Synchronous \`ask\` from inside an actor handler is rejected to prevent scheduler re-entry and actor-to-actor blocking. Handlers can enqueue one-way \`send\` operations to other actors.

### Sendable and copy isolation

- Added compiler-enforced Sendable checks for actor state fields, message arguments, and non-void responses.
- Primitive values transfer by value. Arrays are transferable only when their element type is Sendable.
- User-defined structs and enums require explicit \`impl Sendable for Type;\` conformance. The compiler recursively validates nested struct fields and enum payloads; aggregate types containing non-Sendable members are rejected.
- Task handles, functions/closures, unresolved types, recursive aggregate layouts, unknown host objects, cyclic payloads, foreign ActorSystem references, and values beyond runtime transfer limits are rejected.
- Runtime validation remains authoritative. Initial state, messages, state snapshots, replacement state, and replies are copied at each actor boundary, so successful compile-time Sendable checks never disable runtime isolation.

### IR, Bytecode, and verification

- Added actor descriptors carrying state layouts and message signatures.
- Added actor-aware IR lowering for actor creation and message dispatch. Actor operations are treated as observable and potentially trapping side effects so they cannot be removed as dead operations or freely reordered.
- Added Bytecode v11 metadata and the \`ACTOR_NEW\`, \`ACTOR_SEND\`, and \`ACTOR_ASK\` opcodes.
- Extended serialization while retaining reader compatibility for bytecode versions v1–v11.
- Extended IR and bytecode verification to validate actor references, actor descriptors, private handler signatures, message names, arity, argument/result types, and invalid ask-to-void operations.
- Actor definitions and message contracts are included in bytecode disassembly.

### Python VM and ActorSystem

- Connected the VM to an owned ActorSystem. \`spawn\` creates an independent actor instance; \`send\` enqueues a one-way message; \`ask\` drives the scheduler until the requested reply is available.
- Actor handlers run as VM bytecode functions against private per-message state snapshots. Host ActorSystem handlers also receive a private working copy. State is committed only after handler completion and successful response transfer; handler exceptions and failed reply transfers cannot leak partial state changes.
- Preserved the same ActorSystem when structured Task child VMs execute, allowing Sendable actor references to be passed through task parameters without creating a second scheduler.
- Added bounded concurrent and lifetime actor creation, per-mailbox capacity, total queued-message limits, transfer depth/item limits, and payload size/integer limits. Terminal actors leave the scheduler's round-robin queue while their status identities remain inspectable; stopped actors release their handler closures and state.
- Implemented FIFO mailboxes, fair round-robin actor selection, graceful/immediate stop, join, actor failure state, queued-request failure propagation, and scheduler re-entry protection.
- One-way messages are drained at the outer VM execution boundary. A failed one-way handler is surfaced to the VM caller.
- Actor-owned state and queued message payloads participate in VM GC root enumeration.
- Instruction debug snapshots include read-only actor identity/type/lifecycle/mailbox metadata without exposing private actor state.
- The VM exposes its ActorSystem for host-side lifecycle/status/statistics inspection after execution. The separate Python host API continues to provide request futures and explicit system shutdown.

### Native backend boundary

The Native C11 backend explicitly rejects actor-bearing IR with \`NativeBackendUnsupported\`. It does not silently generate sequential code or claim that actors execute in parallel. **Native parallel execution is out of scope for Phase 56** and belongs to the next roadmap phase.

## Deliberate limits

- Actor constructors currently have no parameters.
- Actor state fields currently use primitive or primitive-array literal defaults.
- Actor scheduling is cooperative and serial in the Python VM.
- Remote actors, durable mailboxes, supervision/restart policies, timeouts, and Native/OS-thread actor execution are not implemented in this phase.

These limits are explicit language/runtime boundaries, not functionality that the phase claims to have delivered.

## Validation evidence

The Phase 56 integration was merged to \`main\` in commit \`79df92db2225e31d4b31443d5f27754820a6280d\`. The post-merge main workflow run passed the full cross-version test, Windows runtime, assurance, packaging, and extension jobs:

- Python test suite: **796 passed** on each of Python 3.11, 3.12, 3.13, and 3.14.
- Windows Native runtime tests: passed.
- Production Acceptance and committed Assurance/project report workflow: passed, including \`quality.phase56_actor_runtime_isolation\`.
- Deterministic source/bytecode fuzz smoke: passed.
- VS Code extension VSIX packaging: passed.
- Python wheel and source distribution build, package metadata/license checks, isolated wheel installation, and installed CLI smoke tests: passed.

Workflow evidence:

- Post-merge main CI: https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47690261454
- Pre-merge deterministic fuzz validation: https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47689616263

Phase 56 regression coverage includes the host ActorSystem lifecycle/isolation suite, Sendable compiler suite, and source-language tests for parsing and semantic failures, actor construction, independent instances, ask/send, FIFO behavior, actor-to-actor messaging, structured-task integration, Sendable aggregate copy isolation, forged bytecode rejection, Native boundary rejection, GC roots, debugger snapshots, and actor-aware disassembly.

## Repository integration

PR #59 merged the ActorSystem runtime foundation into the Phase 56 integration branch. PR #60 then merged the source-language/compiler integration into \`main\` on December 6, 2026. The Phase 56 implementation is therefore present in the default branch; this report does not claim Native parallel execution or any of the deliberate limits above.
