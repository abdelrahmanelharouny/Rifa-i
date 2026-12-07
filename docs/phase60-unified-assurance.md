# Phase 60 — Unified Assurance, Replay & Release Acceptance

**Status:** Integrated as a tooling and release-evidence phase. It does not
change Rifa'i source syntax, bytecode v11, Native ABI v1, or the package protocol.

## Objective

Phase 60 makes the compiler's existing verification layers produce one
reviewable acceptance result and makes the release preflight validate that
result rather than trusting a green workflow label alone.

The repository assurance manifest now composes:

- Language golden tests and source compilation/execution on the configured
  Python VM and Native C11 targets.
- TwinSpec generated properties, stateful models, contracts, and invariants.
- Phase 59 bounded concurrent schedule exploration.
- A Phase 60 `record-replay` check that executes a real Rifa'i fixture on the
  Python VM, writes a redacted trace, recompiles the source, and replays the
  execution under the exact trace identity.

## Record/replay acceptance

Declare a `record-replay` check against a project-local `.rif` file:

```toml
[[checks]]
name = "VM record-replay acceptance"
kind = "record-replay"
path = "examples/assurance/phase60_trace_acceptance.rif"
```

The check uses the normal compiler and bytecode verifier, the default least
privilege capability policy, and the public `RuntimeTraceSession` contract.
It stores the trace under `.rifai/assurance/traces/` with sensitive-data
redaction enabled. It then recompiles the same fixture and replays its trace
against the current source, compiler/runtime versions, bytecode version,
environment fingerprint, lockfile hash, optimization mode, and capability
identity.

A check passes only when the trace validates, every event is consumed, recorded
and replayed output and termination diagnostics match, and the fixture exits
successfully. The acceptance fixture exercises cooperative Task and Actor
scheduling, so the trace contains evidence from both event families.

## Release acceptance

Run the complete project assurance suite and persist the versioned report:

```bash
rifai assure . --targets vm,native --format json \
  --output .rifai/assurance/release-candidate.json
python scripts/validate_assurance_report.py \
  .rifai/assurance/release-candidate.json
```

The release audit validates that exact report and its dependent evidence:

```bash
python scripts/production_acceptance.py \
  --strict \
  --release-tag v0.59.0 \
  --assurance-report .rifai/assurance/release-candidate.json
```

The release validator checks the report's internal contract, requires every
enabled check to be PASS, compares the embedded manifest hash to the current
manifest, and (in GitHub Actions) requires the report commit to equal the
release workflow commit. It reopens the trace, validates its checksum chain,
compares the recorded trace hash/checksum with report evidence, confirms Task
and Actor scheduler events, and checks that the Phase 59 scenario and its
schedule report are still present and PASS.

The existing external owner attestations remain independent release gates:
PyPI project ownership, PyPI Trusted Publishing, VS Code Marketplace publisher
access, main-branch protection, and clean-machine acceptance. CI cannot verify
these facts on the maintainer's behalf, and the release workflow continues to
fail closed until each is independently verified and attested.

## Commands and artifacts

- `rifai assure . --targets vm,native --format json -o .rifai/assurance/report.json`
- `python scripts/validate_assurance_report.py .rifai/assurance/report.json`
- `python scripts/production_acceptance.py --format json`
- `python scripts/production_acceptance.py --strict --release-tag vX.Y.Z --assurance-report .rifai/assurance/report.json`

Assurance JSON/Markdown reports, TwinSpec evidence, schedule reports, and VM
trace files are retained under `.rifai/assurance/` and uploaded by CI. The
report includes per-check evidence rather than claiming that one aggregate
status proves untested behavior.

## Correctness boundaries

Record & Replay remains event-level and Python-VM-only. It is not Native C11
record/replay, instruction tracing, OS-thread schedule capture, or a proof
about uninstrumented host effects. The Native backend is independently
compiled and tested where requested.

Phase 59 remains a bounded declarative model checker. A truncated exploration
is BLOCKED/INCOMPLETE, never PASS. A passing schedule model proves only the
declared operations and invariants within the recorded limits; it does not
establish that every arbitrary Rifa'i program or native memory interleaving is
safe. The full report records these separate evidence domains without
conflating them.

## Compatibility

- No Rifa'i grammar, AST, semantic, IR, bytecode, VM scheduler, Native ABI,
  FFI, or package protocol changes.
- Trace format v1 and Bytecode v11 remain independent and unchanged.
- The package remains pre-1.0/Alpha until the existing owner-controlled
  production release gates are completed.
