# Deterministic Record & Replay

Phase 57 adds deterministic **event-level** recording and replay to the Python VM.
It records the logical boundaries controlled by Rifa'i's runtime and effect
system; it does not record CPU instructions, kernel calls, or operating-system
thread schedules.

## Quick start

Record a source program:

~~~bash
rifai record app.rif -o failure.rtrace
~~~

Replay it:

~~~bash
rifai replay failure.rtrace
~~~

Open the same execution in the interactive debugger:

~~~bash
rifai debug --replay failure.rtrace
~~~

The program source is not embedded in the trace. Replay looks for the recorded
filename beside the trace and then in the current directory. Supply
`--program <path>` when it lives elsewhere:

~~~bash
rifai replay failure.rtrace --program ./src/app.rif
rifai debug --replay failure.rtrace --program ./src/app.rif
~~~

The source file must match the recorded SHA-256 hash. A trace is evidence of
one specific program/build, not a portable executable or a way to execute
untrusted bytecode without the normal verifier and capability checks.

## What is recorded

A trace contains a globally ordered sequence of logical events:

| Event family | Recorded boundary |
| --- | --- |
| `console.write` | Program output value |
| `effect.read_text` | Read request and the observed UTF-8 result or error |
| `effect.file_exists` | Existence check request and its observed result |
| `effect.write_text` | Write request and whether the write succeeded |
| `task.*` | Scope entry/exit, spawn, await, cancel, scheduling and completion |
| `actor.*` | Actor creation, message dispatch and handler scheduling |
| `effect.host.*`, `effect.input`, `effect.random`, `effect.clock`, `effect.network` | Host-embedding effect results supplied through the public trace session API |

The VM passes one trace session through the main execution, child-task VMs and
actor-handler VMs. Event sequence numbers therefore describe one execution
stream rather than separate per-task or per-actor logs.

The current language has no built-in `input`, random, clock, or network
intrinsics. These events are supported as host-embedding boundaries through
`RuntimeTraceSession.external_effect(kind, request, producer)`; they are not
claimed to be captured automatically when a host bypasses that API. Network
access is not a built-in VM effect in this phase.

## Trace format v1

The `.rtrace` file is UTF-8 JSON. Its top-level structure is:

~~~json
{
  "format": "rifai-event-trace",
  "trace_version": 1,
  "identity": {
    "source_hash": "<sha256>",
    "package_lock_hash": null,
    "compiler_version": "0.58.0",
    "runtime_version": "0.58.0",
    "bytecode_version": 11,
    "environment": {},
    "optimized": true,
    "capability_grants": ["ConsoleWrite", "State"],
    "file_read_root_hash": null,
    "file_write_root_hash": null
  },
  "program": {
    "filename": "app.rif",
    "kind": "source",
    "optimized": true,
    "backend": "python-vm"
  },
  "events": [
    {
      "sequence": 1,
      "kind": "console.write",
      "payload": {"value": "hello"},
      "previous_checksum": "<previous sha256>",
      "checksum": "<event sha256>"
    }
  ],
  "outcome": {"status": "success", "diagnostic": {}},
  "checksum": "<root sha256>"
}
~~~

The published JSON Schema is
[`docs/schemas/runtime-trace.v1.schema.json`](schemas/runtime-trace.v1.schema.json).

Each event checksum is SHA-256 over canonical JSON containing its sequence,
kind, payload and previous checksum. The root checksum covers trace format and
version, identity, program metadata, the complete event list and outcome.
Sequence numbers must be contiguous and the checksum chain must be intact.
Readers reject unknown trace versions, oversized files/events, reordered or
tampered events, malformed data and root-checksum mismatches before replay.

A checksum detects accidental corruption and ordinary edits. It is **not a
signature** and does not prove who created a trace: an attacker able to rewrite
the whole document can calculate new checksums. Use a separately managed
signature or trusted artifact store when trace authenticity matters.

## Compatibility contract

Replay requires exact matches for:

- Source or bytecode file hash.
- Nearest discovered `rifai.lock` hash, or `null` when no lockfile exists.
- Rifa'i compiler and runtime package versions.
- Bytecode format version.
- Python implementation and minor version, OS platform and machine architecture.
- Optimization mode and capability grants / configured file roots.

A mismatch is a compatibility failure before execution starts. Trace versioning
is independent of bytecode versioning: Phase 57 keeps Bytecode v11 unchanged
and introduces trace format v1.

## External effects and capabilities

During recording, file built-ins still pass through the regular host-owned
`CapabilityPolicy`, canonical root checks and size limits. Their results are
written to the trace. During replay, the VM verifies the same path and
capability contract, then returns the recorded result without calling the
filesystem again. In particular, replaying `write_text` does **not** repeat
the write.

For example, when a program requires filesystem access, record it with the same
least-privilege flags used by `rifai run`:

~~~bash
rifai record app.rif -o failure.rtrace --file-read-root ./data --file-write-root ./out
~~~

The trace stores SHA-256 fingerprints of the canonical roots, not their
absolute paths. During replay, provide the original roots again so the CLI can
verify their fingerprints and reconstruct the scoped policy without disclosing
those paths in the trace. When recording with the legacy `--allow-file-io`
flag, this is the source directory for both grants; provide that same directory
as both read and write roots on replay:

~~~bash
rifai replay failure.rtrace --file-read-root ./data --file-write-root ./out
~~~

A missing, moved or different root is a compatibility failure. File contents
and write requests can contain private information; review trace files before
sharing them.

Host applications that own nondeterministic calls should wrap them with
`trace.external_effect`. Recording calls the producer once and stores the
result or failure. Replay checks the request and returns the recorded result
without calling the producer. The API accepts `input`, `random`, `clock`,
`network`, or names beginning with `host.`.

## Sensitive-data redaction

Redaction is enabled by default. The trace writer removes values matching
known secret/token patterns and values under sensitive field names such as
`password`, `secret`, `token`, `api_key`, `authorization` and
`credential`. VM file effects also mark paths containing names such as
`.env`, `secret`, `credential`, `token`, `password` or `private` as
sensitive.

A redacted value is replaced with a SHA-256 digest and original byte length.
The original value cannot be reconstructed. Replay deliberately fails closed
when it reaches an event whose request, result or diagnostic was redacted;
it never invents a replacement value. To produce a replayable trace containing
sensitive values, explicitly use `--no-redact-sensitive` only in a trusted,
access-controlled environment. Such traces should be handled as secrets.

Redaction uses conservative key and pattern heuristics; it is not a complete
data-loss-prevention system. Do not put credentials or regulated/private data
into trace files unless your retention and access controls permit it.

## First divergence diagnostics

Replay compares the next event kind, request and observable payload against
the recorded sequence. It reports the first differing sequence number with the
expected and actual event details. It also detects an execution that ends
before the trace is consumed, or produces an additional event after the
recorded stream ends. A terminal outcome check compares success/error status
and the runtime diagnostic.

A mismatch inside a child task or actor handler is retained by the shared trace
session and reported at the original event sequence, even if a scheduler wraps
the nested exception in a task/actor runtime error.

## Trace minimization

The trace is intentionally **event-level**. Deterministic arithmetic,
assignments, branches and other pure bytecode instructions are not stored.
The recorder keeps only observable output, supported external effects and
cooperative task/actor scheduling boundaries. This substantially reduces
trace volume compared with instruction-by-instruction or system-call tracing
without discarding an effect that could change the program's result.

Phase 57 does not remove or reorder recorded effects to shrink an existing
trace: doing so could change semantics and produce a misleading replay.
Source-program delta debugging and safe dependency-aware event minimization
are separate future work. Trace v1 has explicit one-million-event, eight-MiB
per-event and 64-MiB serialized-file bounds.

## API

~~~python
from rifai import RuntimeTraceSession, VirtualMachine

session = RuntimeTraceSession.record(
    identity={
        "source_hash": "<64 lowercase SHA-256 hex characters>",
        "package_lock_hash": None,
        "compiler_version": "0.58.0",
        "runtime_version": "0.58.0",
        "bytecode_version": 11,
        "environment": RuntimeTraceSession.environment_fingerprint(),
        "optimized": True,
        "capability_grants": ["ConsoleWrite", "State"],
        "file_read_root_hash": None,
        "file_write_root_hash": None,
    },
    program={
        "filename": "app.rif",
        "kind": "source",
        "optimized": True,
        "backend": "python-vm",
    },
)

# Supply the same session to the VM. Host-owned nondeterministic work should
# use session.external_effect(kind, request, producer).
result = VirtualMachine().execute(module, trace=session)
session.finish("success", {})
session.write("run.rtrace")
~~~

For replay, load and verify the document first, check the identity against the
current executable program, create `RuntimeTraceSession.replay(document,
expected_identity)`, pass it to `VirtualMachine.execute(..., trace=session)`,
and call `finish` with the observed outcome. The CLI performs these steps and
formats diagnostics for normal users.

## Scope and boundaries

- Reference backend: Python VM only. Native C11 execution is not recorded or
  replayed by Phase 57.
- Replay is deterministic event replay, not CPU reverse execution or
  time-travel debugging.
- The trace records only effects that cross an instrumented Rifa'i runtime or
  host-embedding boundary. Unwrapped host I/O, subprocesses, native extensions,
  direct OS calls and concurrent activity outside the VM are not captured.
- The verifier, effect checks, capability policy and resource limits remain
  active during replay. A trace does not grant a program new permissions.
