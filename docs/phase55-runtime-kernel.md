# Phase 55 — Structured Concurrency & Task Runtime

**Repository phase:** 55  
**Starting point:** Phase 54, Bytecode v9, effect rows and host-owned capability policies  
**Implementation branch:** `phase55-structured-concurrency`

## Runtime contract

This implementation establishes the deterministic cooperative scheduler before changing the source grammar or bytecode format. It is intentionally single-threaded: it does not claim CPU parallelism, preemptive scheduling, asynchronous I/O, or native-backend support.

The lifecycle is READY → RUNNING → READY / WAITING → SUCCEEDED / FAILED / CANCELLED. Every task belongs to one TaskScope. A handle observes or cancels only a task in its owning scope; there is no detach operation and cross-scope await is rejected. FIFO scheduling plus explicit yield/await commands makes the execution order reproducible.

## Delivered in this implementation slice

- Python cooperative scheduler with FIFO ready-queue rotation.
- Task handles and observable task lifecycle states.
- Scope ownership, parent/child ownership links, and implicit child joining before parent completion.
- Explicit cooperative yield and task-await commands for generator-based task bodies.
- Deterministic result delivery and exception propagation to awaiting parents.
- Fail-fast cancellation of sibling tasks after failure, while preserving the failing task's ancestor chain so a parent can observe the error.
- Cancellation cleanup through generator finally blocks.
- Deadlock detection when unfinished tasks are all waiting.
- Per-scope task-count and scheduler-step budgets.
- Immutable scheduler snapshots and deterministic task-group failure records.

## Python API preview

```python
from rifai.vm.tasks import TaskScheduler

scheduler = TaskScheduler()

def calculate(value: int):
    yield scope.yield_now()
    return value * 100

with scheduler.scope() as scope:
    first = scope.spawn(calculate, 1)
    second = scope.spawn(calculate, 2)
    a = scope.await_result(first)
    b = scope.await_result(second)
    print(a + b)
```

A generator task may spawn and await children from its owning scope:

```python
def parent():
    child = scope.spawn(calculate, 5)
    value = yield scope.await_task(child)
    return value + 1
```

A plain callable may also be spawned; it runs atomically on its scheduler turn. Generator tasks are required when explicit cooperative suspension is needed.

## Important boundary: the Rifa'i source-language feature is not yet delivered

This slice establishes the scheduler semantics, but it does **not** yet add `task fn`, the `Task<T>` source type, `spawn`, `await`, or `scope { ... }` syntax to `.rif` programs. The normal `VirtualMachine.execute` dispatch loop remains synchronous, and the Native C11 backend is unchanged. These are explicit integration gates, not silently claimed features.

The next integration work must connect the state machine to VM execution contexts and define how task-local operand stacks/call frames share globals, heap objects, capabilities, profiling, source diagnostics, and cancellation safe points. Only after those semantics are implemented should the compiler emit task bytecode and the language specification describe structured concurrency as complete.

## Validation

The focused scheduler tests cover deterministic FIFO interleaving, nested ownership, implicit joins, await result/error delivery, fail-fast sibling cancellation, cleanup, cancellation-before-start, cross-scope access, self-await, wait cycles, and resource budgets. The repository PR CI remains the authoritative full-suite validation.

## Compatibility

- No source syntax, bytecode schema, native ABI, FFI ABI, package protocol, or default VM execution behavior changes.
- Bytecode v1–v9 compatibility is preserved.
- No runtime dependency or OS thread is introduced.
