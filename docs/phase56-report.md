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
isolated installation also passed. The final post-Sendable CI run is recorded below after the compiler checks,
acceptance gate, and runtime changes are all validated on one commit.

## Explicit gaps

This commit does not implement .rif actor declarations or syntax, compiler-
proven Sendable trait derivation, actor-aware IR/bytecode, VM execution of
Rifa'i actor handlers, debugger integration, or Native C11 actor execution.
The ActorSystem is a host-embedding runtime API. This is a deliberate and
visible boundary; no source-language support or native parallelism is claimed.
