# Phase 58 — Native Parallel Execution

## Implemented scope

Rifa'i's Native C11 backend now lowers lexical task scopes and task operations
to a real operating-system worker pool. Linux/macOS builds use POSIX threads;
Windows builds use Win32 threads, critical sections, and condition variables.
The pool is initialized lazily, has a configurable 1–64 worker count, and
drains queued work before shutdown.

Example:

~~~rifai
task fn transform(value: float) -> float {
    return value * 2.0;
}

scope {
    let first: Task<float> = spawn transform(21.0);
    let second: Task<float> = spawn transform(10.0);
    print(await first);
    print(await second);
}
~~~

The NativeCompiler Python API accepts worker_count and sanitizers options.
The default worker count is derived from os.cpu_count and capped at 64.

## Eligibility and fail-closed rules

The current Native parallel target deliberately accepts a restricted subset.
The complete transitive call graph for every task function must satisfy all of
the following:

- Every parameter, capture, local, intermediate value, and non-void result is
  float or bool.
- Task functions cannot capture values and cannot declare effects.
- No mutable globals, console or file I/O, built-ins, FFI calls, closures,
  strings, arrays, structs, enums, or other managed heap objects.
- A task cannot spawn or await another task.
- Every ordinary function reachable from a task has the same scalar-only,
  effect-free restrictions.

This is enforced before C source generation. It is not a best-effort warning:
unsafe or unknown task graphs raise NativeBackendUnsupported. The compiler
never silently converts a task to a sequential function call or falls back to
the Python VM.

## Scheduler and lifecycle

TASK_SCOPE_ENTER creates a lexical owner scope. TASK_SPAWN creates a task
handle, snapshots its immutable scalar arguments, and publishes a work item to
the shared worker queue. TASK_AWAIT waits on the handle's condition variable
and reads the result under its mutex. TASK_CANCEL prevents a queued task from
starting; a task that already began is allowed to run to completion. Scope exit
joins every child, including unawaited tasks, in spawn order.

Each worker traps runtime failures on its own thread and stores the diagnostic
on the associated task. Await propagates that task's failure. Scope exit waits
for every child and reports the first failure in deterministic spawn order.
No task is detached from its lexical owner.

## Memory management and visibility

The native mark-and-sweep collector still owns one process-wide allocation
registry and is never run concurrently by worker threads. Phase 58 makes this
safe through two explicit execution contracts:

- Native Task workers are restricted to allocation-free float/bool call
graphs. Their arguments and results contain no managed references, and
worker safe points never invoke GC.
- Native Actor workers may hold a pointer to their own private state object.
They acquire a shared heap-world lock for the complete message handler.
The collector acquires the lock exclusively before tracing or sweeping, so
it cannot inspect an actor's mutable state while a handler is changing it.
- Actor instances are permanently rooted by the native Actor registry for the
lifetime of the program. Their state objects are reached through those roots.
- Call-frame roots, counters, source coordinates, and task scopes are
thread-local. The main runtime thread remains the only allocator/collector
owner; actor messages and task handles use separately synchronized control
structures.

Task inputs are published as immutable values through the worker queue.
Actor mailboxes publish scalar messages under per-actor locks. Per-task and
per-message mutexes and condition variables publish completion, results,
cancellation, and errors. The shared/exclusive heap-world lock establishes
the visibility boundary between actor state mutation and GC tracing.

This is not a general concurrent collector for arbitrary managed references.
Workers cannot allocate, actor state and message types remain scalar, and no
managed object graph may be transferred to a worker. Wider Task<T> and Actor
support requires a later heap ownership and GC synchronization design.

## FFI boundary

The exported Native FFI operates over process-global Runtime State. Every
exported call takes a process-wide atomic gate, keeping the shared allocator,
roots, and setjmp/longjmp trap boundary serialized. Native FFI rejects
Task/Actor-bearing modules. NativeInteropCompiler rejects Task/Actor graphs
when external C symbol bindings are configured. External C calls cannot be
entered from a native Task or Actor handler.

## Native Actor mailboxes

Native ACTOR_NEW, ACTOR_SEND, and ACTOR_ASK are implemented for a restricted
scalar actor contract. Each actor has a bounded FIFO mailbox and at most one
active dispatcher, so messages to one actor execute serially in enqueue order.
Different actors can be dispatched by different native workers concurrently.
`send` returns after enqueue; `ask` waits for the matching reply. An actor
handler failure marks that actor failed, fails queued requests, and is
surfaced for one-way messages before the main program exits.

Native actor state fields, message parameters, and non-void replies must be
float or bool. Handlers may read/write only their own state and call only
transitively verified scalar helper functions. They cannot use I/O, built-ins,
FFI, closures, aggregate payloads, nested Task operations, or actor messaging
from inside a handler. Native actors do not share managed values across
workers. The Python ActorSystem retains its broader Sendable/copy-isolated API
and deterministic cooperative scheduler.

## Sanitizers and CI

NativeCompiler supports:

~~~python
NativeCompiler(sanitizers=("address", "undefined"))
NativeCompiler(sanitizers=("thread",))
~~~

AddressSanitizer and UndefinedBehaviorSanitizer can be enabled together.
ThreadSanitizer is a separate configuration. Sanitizer flags are passed
directly to the configured Clang/GCC-compatible compiler; unsupported
toolchains may reject the build. CI exercises native task execution, threaded
FFI calls, and available sanitizer configurations on supported runners.

## Compatibility

Phase 58 preserves source syntax, Bytecode v11, Native ABI v1, and FFI ABI v1.
The Native target continues to reject unsupported actor bytecode explicitly.
