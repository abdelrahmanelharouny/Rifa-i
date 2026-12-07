# Phase 59 — Concurrency Assurance & Schedule Exploration

**Status:** Implemented as a bounded, tooling-only model checker. This phase
does not change source syntax, Bytecode v11, the VM scheduler, Native C11 ABI,
or the native worker-pool contract.

## Why a separate exploration layer

The Python VM's task and actor schedulers are deterministic and cooperative.
Native tasks and actors use OS workers, so one execution order cannot represent
the possible interleavings. The Phase 59 tool explores a declarative concurrent
model independently of either runtime. This lets a project describe operations,
state, dependencies, and invariants without making the language runtime itself
nondeterministic or importing arbitrary Python into CI.

It is a bounded model checker, not a proof of all possible executions. A
truncated exploration is reported as INCOMPLETE and is never treated as a pass.

## Scenario format

A scenario is a JSON file ending in .schedule.json with format
rifai.concurrent-scenario.v1. Its published validation contract is
docs/schemas/concurrent-scenario.v1.schema.json:

~~~json
{
  "format": "rifai.concurrent-scenario.v1",
  "name": "message pipeline",
  "initial_state": {
    "mailbox": [],
    "sent": [],
    "received": null
  },
  "operations": [
    {
      "id": "producer.send",
      "task": "producer",
      "kind": "send",
      "queue": "mailbox",
      "value": "job-1",
      "capacity": 8
    },
    {
      "id": "consumer.receive",
      "task": "consumer",
      "kind": "receive",
      "queue": "mailbox",
      "target": "received"
    }
  ],
  "invariants": [
    {
      "name": "delivery",
      "expression": "received == 'job-1'",
      "terminal_only": true
    }
  ],
  "options": {
    "max_depth": 128,
    "max_states": 50000,
    "max_schedules": 10000,
    "partial_order_reduction": true
  }
}
~~~

Supported operations are set, copy, add, append, send, and receive.
Operations within each task retain their source order. after adds explicit
cross-task dependencies. when is an optional boolean guard. A send can be
bounded by a queue capacity; receive is enabled only while the queue is
non-empty. These primitives can model queue delivery, shared state transitions,
cancellation flags, and actor/task protocol state.

Expressions use a restricted AST: state names, JSON literals, list/tuple
values, indexing, arithmetic, boolean operators, comparisons, and len.
Attribute access, imports, arbitrary calls, comprehensions, and Python
execution are rejected. Scenario JSON has explicit file, nesting, node,
operation, and invariant limits.

## Exploration guarantees and bounds

- A fixed seed gives a reproducible exploration order; it does not change the
  scenario's transition semantics.
- State memoization avoids re-exploring an identical completed-operation set
  and state pair.
- Partial-order reduction collapses a choice only when every currently enabled
  pair of operations has disjoint read/write footprints. Guard-expression reads
  are included in those footprints.
- If the scenario contains an invariant checked after every transition, POR is
  conservatively disabled: an intermediate invariant can depend on operation
  order even when the operations write disjoint variables. Terminal-only
  invariants do not require this restriction.
- Invariants can be checked after every transition or only at terminal states.
- A state with pending operations and no enabled transition is reported as a
  deadlock with blocked operation IDs and a state snapshot.
- Exploration stops at the configured depth, state, or schedule budget. The
  report exposes every bound and marks an incomplete run explicitly.
- Terminal-state consistency can be required when a scenario declares that all
  successful schedules must converge. A mismatch retains two witness traces and
  a minimized pair that still reaches distinct terminal states.

## Failure shrinking and reports

The explorer uses bounded delta debugging over the failing operation sequence.
A candidate is retained only when it reproduces the same failure kind and
invariant/operation identity. Explicit and same-task program-order dependencies
are preserved when replaying reduced schedules. For deadlocks, it separately retains the
completed execution prefix and the still-blocked operation set; it can remove
irrelevant completed or blocked operations only when the reduced model remains
deadlocked. The report includes the minimized schedule, minimized blocked
operations, shrink-attempt count, and explicit reproduction confirmation.

Reports use rifai.schedule-exploration.report.v1. They include the seed,
limits, visited state count, explored schedule outcome count, terminal-state
count, deadlocks, POR-pruned branches, total distinct findings, whether the
100-finding detail cap was reached, and the first failure. State memoization
coalesces different execution prefixes that reach the same completed-operation
set and state; the schedule count therefore reports unique explored terminal
or failing outcomes, not every raw permutation. Reports are JSON and retain
state snapshots for the first 100 distinct findings.

## Usage

Run a scenario directly:

~~~powershell
rifai-schedule-explore examples/concurrency/message-pipeline.schedule.json --seed 42 --format json -o schedule-report.json
~~~

Include it in the project assurance manifest:

~~~toml
[[checks]]
name = "Concurrent message pipeline"
kind = "schedule"
path = "examples/concurrency/message-pipeline.schedule.json"
seed = 42
cases = 1000
~~~

The cases value is the upper bound for explored terminal/deadlock/failure
schedules. Run all configured checks with rifai assure .. A schedule check
that discovers an invariant violation, deadlock, operation error, or
inconsistent terminal state fails Assurance. A bounded run is BLOCKED, not PASS.

## Current boundaries

The model checker validates the declared model. It does not infer the true
read/write set of arbitrary external code, automatically instrument native
C memory accesses, or prove that the scenario accurately represents a Rifa'i
program. Phase 60 connects schedule reports to the unified Assurance and
release-evidence pipeline, alongside reference-VM Record & Replay and separately
executed Native checks.
Native runtime behavior remains governed by the explicitly documented
allocation-free Task and heap-world-locked Actor restrictions from Phase 58.
