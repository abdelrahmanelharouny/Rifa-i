# Structured Concurrency and Task Runtime

Phase 55 adds lexically scoped tasks to Rifa'i. The first implementation is
provided by the Python VM and uses deterministic FIFO scheduling. It does not
create threads or promise parallel execution.

## Define and start a task

Use task fn to declare work that may be scheduled:

~~~rifai
task fn calculate(value: int) -> int {
    return value * 2;
}
~~~

A task function is not a normal callable function. Calling it directly,
taking its function value, or converting it to a closure is rejected. Start it
inside an explicit lexical scope with spawn:

~~~rifai
scope {
    let pending: Task<int> = spawn calculate(21);
    print(await pending);
}
~~~

spawn evaluates and type-checks the arguments immediately, creates a
scope-owned handle, and appends the child to the FIFO ready queue.
await joins the handle and returns the task result. For Task<void>, await
produces no value.

## Lifetime and ownership

A handle belongs to the exact lexical task scope where it was created.
Handles must be initialized directly from spawn and cannot be reassigned,
returned, passed as parameters, stored in arrays or nominal fields, or
captured by closures. They cannot escape through function or callback types.
These rules are intentionally stricter than general values: the compiler can
prove that the owner scope remains alive for every handle use.

When a scope exits normally, it joins every child that remains queued. A
function return unwinds and joins scopes owned by that function. A
break or continue that leaves one or more nested task scopes emits the
corresponding scope exits before transferring control. There are no detached
tasks.

## Scheduling order

Each lexical scope schedules its direct children in FIFO order. An await
advances the ready queue of the awaited handle's owning scope, so earlier
siblings in that scope complete first. Leaving a nested scope joins only that
scope's direct children; it does not implicitly run queued tasks owned by an
ancestor scope. The parent scope remains responsible for its own queue when
it is awaited or closed. A selected task body runs to completion before the
next task starts. This is deterministic serial scheduling, not time-slicing
or operating-system concurrency.

## Cancellation and failure

cancel handle; cancels a queued task that has not started. It does not
preempt a running task; in this run-to-completion scheduler, running task code
is allowed to complete. Cancelling a terminal task is harmless.

A task failure is stored on its handle. Awaiting a failed task, or joining a
failed child while leaving its scope, raises a runtime error in the owner.
Pending siblings are cancelled and active scopes are unwound. Runtime faults
also cancel pending work rather than leaving detached children behind.

## Effects and capabilities

Task functions use the Phase 54 effect system. Effects of spawned children
propagate through the call graph into enclosing functions and the module
entry-point contract. A child VM receives the same immutable host-owned
CapabilityPolicy as its parent. Spawn does not widen a file root or add a
grant. The runtime checks the task's requirements at spawn and checks them
again before executing the child body.

For example, a task declaring !{FileRead} still needs an explicit host
FileRead grant and an allowed read root. The child cannot choose a broader
root.

## Bytecode and backends

Bytecode v10 adds a task-function marker and
TASK_SCOPE_ENTER, TASK_SCOPE_EXIT, TASK_SPAWN, TASK_AWAIT, and TASK_CANCEL.
The IR verifier checks typed task targets and handle/result flow before
lowering. The Bytecode verifier checks task metadata, opcode version gates,
operand schemas, stack effects, and scope-depth consistency. At runtime, the
VM revalidates concrete handle type, lexical ownership, and result type on
await/cancel, and rejects task handles stored in global state or sent to
output. Task function effects are included in effect inference. Bytecode
versions 1–9 retain their existing schemas and remain readable.

The Native C11 backend rejects task-bearing IR with
NativeBackendUnsupported. It does not silently lower tasks to ordinary calls
and does not fall back to the VM. Native task support is a separate future
runtime phase.
