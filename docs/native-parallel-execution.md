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

The current native mark-and-sweep collector uses a process-global allocation
registry. Phase 58 does not pretend that registry is generally concurrent.
Instead it enforces an allocation-free scalar task contract:

- Native call-frame roots, instruction counters, source coordinates, and task
  scope stacks are thread-local.
- Worker task functions cannot allocate or receive managed object pointers.
- Worker safe points do not invoke the collector.
- The main runtime thread remains the only thread that mutates the managed
  allocation registry or runs mark-and-sweep.
- Active task handles are retained by their lexical scope and included in the
  main-thread collector's root traversal. Task arguments and results are
  scalar, and task result/error publication is synchronized.

Task submissions publish immutable inputs under the worker-queue lock.
Per-task mutexes and condition variables publish task state, completion,
results, cancellation, and errors. This provides defined memory-visibility
boundaries without introducing shared mutable Rifa'i heap values into worker
execution.

This is a constrained concurrency model, not a general concurrent collector
for arbitrary managed references. Wider Task<T> support requires a later
managed-heap ownership and GC synchronization design.

## FFI boundary

The exported Native FFI operates over process-global Runtime State. Every
exported call now takes a process-wide atomic gate, keeping the shared
allocator, roots, and setjmp/longjmp trap boundary serialized. Native FFI
rejects task/actor-bearing modules. NativeInteropCompiler likewise rejects a
module with parallel tasks when external C symbol bindings are configured.
No external C call can be entered from a native task call graph.

## Actors

Native ACTOR_NEW, ACTOR_SEND, and ACTOR_ASK remain unsupported. The Python VM
ActorSystem still uses its deterministic serialized FIFO mailbox scheduler.
This phase does not claim native parallel actors, per-actor mailbox locks,
actor state publication, or actor failure propagation across native workers.
Actor mailbox parallelism requires a separate native actor state/message
ownership design.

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
