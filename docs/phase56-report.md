# Phase 56 — Actor Model & Safe Data Isolation

**Repository phase:** 56  
**Roadmap phase:** 55  
**Status:** Host runtime foundation implemented and acceptance-gated on a stacked feature branch. Full source-language integration is not complete and is not claimed.

## Delivered

- Added a deterministic, cooperative ActorSystem with opaque ActorRef
  capabilities and actor-private state.
- Added FIFO mailboxes, bounded per-actor and system-wide queue capacity,
  monotonic message identifiers, request/reply futures, and synchronous host
  ask() convenience.
- Added fair round-robin actor selection with one run-to-completion message
  per scheduler turn.
- Added graceful drain, immediate stop, join, system shutdown, terminal
  failure state, and pending-request failure propagation.
- Added strict transfer validation and copy isolation for primitives, finite
  numeric values, Rifa'i arrays/structs/enums, and bounded host tuples/lists/
  string-keyed dictionaries; malformed typed arrays/struct schemas are rejected.
- Rejected closures, task handles, futures, arbitrary host objects, cycles,
  foreign actor references, non-finite floats, and transfer-budget violations.
- Added Sendability classification, byte-string bounds, tuple-width bounds,
  and pre-enqueue rejection of nested synchronous waits.
- Added compiler-level built-in Sendable marker constraints with explicit
  aggregate opt-in and recursive field / enum-payload validation.
- Exported the runtime API through rifai.vm and rifai.
- Added RFC, user-facing runtime guide, regression suite, and changelog entry.

## Validation

The dedicated Phase 56 suite contains 20 actor-runtime tests and 11 compiler
Sendable tests covering lifecycle, scheduling,
mailbox limits, copy isolation, typed aggregate validation, sendability
classification, transfer rejection, and request/reply failure semantics.
The previous final-head CI run (commit c5fa0fc) passed 768 tests on Python
3.11, 3.12, 3.13, and 3.14; Windows Native runtime tests, deterministic
fuzzing, production acceptance, VSIX packaging, and wheel/sdist build plus
isolated installation also passed. Final CI evidence was collected on commit `e95db955f13eb9170e720c40eebf4b4f0f589b00`
(the code parent of this report update):

- Python Tests workflow: **779 passed** on each of Python 3.11, 3.12, 3.13,
  and 3.14; all four jobs completed successfully.
- Production Acceptance audit and the committed Phase 53 Assurance manifest:
  passed, including `quality.phase56_actor_runtime_isolation`.
- Windows Native runtime tests: passed.
- Deterministic source/bytecode fuzz smoke: passed.
- VS Code extension VSIX packaging: passed.
- Wheel and source distribution build, metadata/license validation, isolated
  wheel installation, and installed CLI smoke tests: passed.
- Generic collection benchmark and Assurance report/TwinSpec evidence upload:
  passed.

Workflow runs:
- Python Tests: https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47669195742
- Deterministic Fuzzing: https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47669195684

The code change after this evidence collection is limited to this report
update; the branch CI is also run again for the report-updated head.

## Explicit gaps

This commit does not implement .rif actor declarations or syntax, compiler-
proven Sendable trait derivation, actor-aware IR/bytecode, VM execution of
Rifa'i actor handlers, debugger integration, or Native C11 actor execution.
The ActorSystem is a host-embedding runtime API. This is a deliberate and
visible boundary; no source-language support or native parallelism is claimed.


## Language integration update

The actor model is now connected to the source language and VM:

- Rifa'i source supports actor declarations, private state fields, actor message handlers, spawn ActorName(), send actor.message(...), and ask actor.message(...).
- Semantic analysis binds Actor types and message signatures, validates arguments and responses, rejects task handles at message boundaries, rejects void ask, and rejects nested synchronous asks inside actor handlers.
- Generic specialization materializes private actor state layouts and generated VM handler functions, requiring Sendable state, message arguments, and responses.
- IR carries actor descriptors and effectful actor operations; Bytecode v11 stores actor metadata and ACTOR_NEW, ACTOR_SEND, and ACTOR_ASK.
- The bytecode verifier checks actor metadata against handler signatures and validates every actor opcode.
- The VM owns an ActorSystem, creates independent actor state, snapshots state for every handler invocation, commits state only after successful execution, preserves FIFO mailbox behavior, and drains one-way messages at the outer execution boundary.
- Actor references carry a runtime actor type and an ActorSystem capability identity. Child task and actor VMs share the owning ActorSystem safely.

**Native parallel execution is out of scope for Phase 56.** The current VM actor scheduler is deterministic, cooperative, and serial. The Native backend must explicitly reject actor operations; worker-thread execution belongs to the following roadmap phase.
