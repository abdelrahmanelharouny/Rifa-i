# Phase 55 RFC — Structured Concurrency and Task Runtime

**Status:** Implemented; complete CI validation is pending the Phase 55 pull-request run.  
**Scope:** Repository Phase 55. The supplied roadmap labels this stage Phase 54 because the repository inserted a separate Phase 53 stabilization stage.

## Motivation

Rifa'i already has a VM, bytecode verifier, typed IR, effect inference, and
host-owned capability policies. Structured concurrency adds bounded task
lifetimes and deterministic ownership without introducing detached work or
changing the Native ABI.

## Language contract

- task fn declares a task target; ordinary CALL and closure conversion cannot
  invoke or capture it.
- scope { ... } is the lexical owner of spawned children.
- spawn task_fn(args) creates an opaque Task<T> handle.
- await handle joins and retrieves a result; Task<void> has no result.
- cancel handle; cancels a queued task that has not started.
- Scope exit joins pending children. Return unwinds function-owned scopes;
  break/continue close every scope they leave.

Task handles do not cross function/closure boundaries and cannot be copied
into arrays or nominal fields. The implementation avoids general escaping
task references rather than introducing ownership transfer or borrow
checking in this phase.

## Scheduler model

The Python VM uses a FIFO queue and executes each selected task body to
completion. Scheduling happens when a task is awaited or an owning scope
joins remaining children. Earlier queued siblings run first. No OS threads,
preemption, time slicing, or parallel CPU execution are promised.

A child failure propagates to its awaiting/owning scope. Pending siblings are
cancelled and scope unwinding is deterministic. Cancellation is cooperative
at the pre-start boundary; an already-running body is not interrupted.

## Effects and capabilities

A spawned task is a call-graph edge for effect inference. The child VM
inherits the same immutable CapabilityPolicy as its parent and rechecks
the task's required effect row before execution. A task cannot widen a host
read/write root or acquire a capability that the host did not grant.

## Bytecode and compatibility

Bytecode v10 adds task-function metadata and five opcodes:
TASK_SCOPE_ENTER, TASK_SCOPE_EXIT, TASK_SPAWN, TASK_AWAIT, and TASK_CANCEL.
The verifier validates task targets, scope-flow balance, stack shapes, and
handle result types. Serializer, verifier, and VM continue to read v1–v9
without altering legacy schemas. Existing Native ABI v1 and package protocol
v1 remain unchanged.

The Native C11 backend rejects task-bearing IR explicitly in Phase 55. This
is a deliberate capability boundary, not a silent fallback.

## Acceptance criteria

1. Source parsing and semantic diagnostics cover task declarations, scopes,
   spawn, await, cancel, and non-escaping handles.
2. IR and Bytecode verification reject forged task calls, invalid targets,
   invalid handle/result metadata, and inconsistent scopes.
3. VM scheduling is deterministic, joins pending children, unwinds scopes,
   propagates failures, and cancels queued siblings on failure.
4. Phase 54 effects/capabilities are preserved across task boundaries.
5. Task handles and nested values remain GC-reachable while owned by active
   scopes.
6. Bytecode v10 round-trips while v1–v9 compatibility remains covered.
7. Native compilation rejects task-bearing IR explicitly.
8. Regression tests and production-acceptance checks cover Phase 55.
