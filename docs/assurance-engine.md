# Rifa'i Assurance Engine

The Assurance Engine composes existing Rifa'i verification tools behind one
project-level command. It is a development and CI tool, not a formal theorem
prover. A passing report describes exactly which checks ran and the evidence
they produced; it does not claim that untested behavior is correct.

## Quick start

From a Rifa'i project or repository root:

```powershell
rifai assure .
rifai assure . --format json --output .rifai/assurance/report.json
rifai assure . --format markdown --output assurance-report.md
```

The command discovers checks when no `rifai-assurance.toml` is present.
Discovery is intentionally narrow and safe:

- `tests/language` is run through the existing language golden-test runner.
- `*.twinspec.toml` suites are discovered below `tests`, `examples`, and
  `assurance`, excluding virtual environments, build outputs, package caches,
  and `.rifai` artifacts.
- If a project `rifai.toml` exists and its declared entry file is present,
  that entry is compiled, bytecode-verified, and executed on the VM.
- A direct `.rif` argument runs one source assurance check; a direct
  `*.twinspec.toml` argument runs one TwinSpec suite.

The default execution target is the Python VM. Request Native C11 explicitly:

```powershell
rifai assure . --targets vm,native
```

A requested Native target requires Clang, GCC, or a compatible C11 compiler.
If it is not available, the check is reported as `BLOCKED` rather than being
silently skipped. Source checks execute with file I/O disabled.

## Project manifest

Create `rifai-assurance.toml` at the project root:

```toml
[assurance]
version = 1
name = "Example project"
seed = 42
targets = ["vm"]
minimize = true
minimize_budget = 64

[[checks]]
name = "Language golden suite"
kind = "language-tests"
path = "tests/language"

[[checks]]
name = "Arithmetic properties"
kind = "twinspec"
path = "tests/twinspec/arithmetic.twinspec.toml"
cases = 500
```

The `[assurance]` table accepts:

| Key | Meaning | Default |
|---|---|---|
| `version` | Manifest schema version; currently exactly 1 | Required |
| `name` | Project name shown in reports | Project directory name |
| `seed` | Deterministic TwinSpec seed, 0 through 2^64-1 | 42 |
| `targets` | Default execution targets: `vm`, `native` | `["vm"]` |
| `cases` | Optional TwinSpec case-count override, 1 through 10,000 | Suite values |
| `minimize` | Enable TwinSpec shrinking | true |
| `minimize_budget` | Maximum shrink attempts per failing property | 64 |

Each `[[checks]]` table accepts:

| Key | Meaning |
|---|---|
| `name` | Unique, non-empty check name |
| `kind` | `language-tests`, `source`, `twinspec`, `schedule`, or `record-replay` |
| `path` | Project-relative test directory or input file |
| `targets` | Optional per-check override for `source` and `twinspec` |
| `seed` | Optional per-check TwinSpec seed |
| `cases` | Optional per-check TwinSpec case-count override |
| `enabled` | Disable a check without deleting its definition |

Unknown keys, unknown check kinds, duplicate names, invalid values, absolute
paths, parent-directory traversal, and paths resolving outside the project
root are rejected. The manifest must live inside the project root.

### Check kinds

#### `language-tests`

Runs the existing golden-output language test runner on one `.rif` file or a
directory of `.rif` tests. Adjacent `.rif.out` and `.rif.err` files retain
their existing meaning. Tests execute with file I/O disabled.

#### `source`

Reads one `.rif` file, compiles it, verifies the emitted bytecode, and runs
the selected backend(s). The VM and Native outputs are normalized to lines and
compared when both targets are selected. The report contains source SHA-256,
bytecode version, function/instruction counts, backend identity, and output
hashes. File I/O is disabled for these assurance executions.

#### `schedule`

Runs a bounded declarative concurrent schedule scenario (`*.schedule.json`)
using the Phase 59 explorer. Reports include explored states, schedules,
invariants, deadlocks, bounds, and minimized failure witnesses. An INCOMPLETE
exploration is BLOCKED and never promoted to PASS.

#### `record-replay`

Runs a declared `.rif` acceptance fixture on the Python VM, writes a redacted
versioned event trace under `.rifai/assurance/traces/`, recompiles the fixture,
and replays it against the recorded identity. A pass requires trace integrity
and compatibility checks, complete event consumption, identical output and
termination diagnostics, and a successful fixture outcome. Evidence includes
the trace path, SHA-256, root checksum, event kinds, and replay confirmation.
This check targets the reference Python VM; Native execution is checked
separately by source/TwinSpec checks and is not represented as replayed.

#### `twinspec`

Runs the existing TwinSpec suite with the selected seed, targets, case
override, execution budget, and shrinking policy. Per-suite JSON results and
minimized failure artifacts are written under `.rifai/assurance/`. This
directory is ignored by Git by default.

## CLI options

| Option | Meaning |
|---|---|
| `path` | Project directory, source file, or TwinSpec suite; defaults to `.` |
| `--manifest PATH` | Select a project-local assurance manifest |
| `--targets vm,native` | Override execution targets |
| `--seed N` | Override the property-testing seed |
| `--cases N` | Override TwinSpec cases per property |
| `--no-minimize` | Disable failure shrinking |
| `--compiler COMMAND` | Select the Native C11 compiler |
| `--compile-timeout SECONDS` | Native compiler timeout; default 120 |
| `--run-timeout SECONDS` | Native executable timeout; default 10 |
| `--max-steps N` | VM/Native execution step budget; default 1,000,000 |
| `--format text\|json\|markdown` | Report format |
| `-o, --output PATH` | Write the report atomically to a file |

The standalone `rifai-assure` entrypoint exposes the same options. The release workflow requires a complete PASS report containing both schedule exploration and a verified record/replay trace.

## Report contract

Reports use the versioned format identifier
`rifai.assurance.report.v1`. They include:

- Tool and environment metadata.
- Project and manifest identity.
- Seed, default targets, and shrinking configuration.
- Per-check status, duration, concise summary, and structured findings.
- Evidence such as source hashes, bytecode version, generated property-case
  counts, backend names, output hashes, and paths to suite reports.
- Aggregate PASS, FAIL, BLOCKED, and SKIPPED counts.

A finding has a stable machine-readable code, severity, message, optional
project-relative path, and structured details.

### Status and exit codes

- `PASS`: every enabled check passed.
- `FAIL`: at least one check ran and found a failure or invalid check input.
- `BLOCKED`: an explicitly requested check could not run because a required
  environment capability is missing, such as a C11 compiler.
- `SKIPPED`: the check is explicitly disabled in the manifest.

Exit codes are 0 for pass, 1 for failed checks, and 2 for invalid invocation or
blocked checks. A blocked Native check is never reported as a pass.


## Project reports and CI artifacts

Every report keeps the versioned `rifai.assurance.report.v1` format and
includes an additive `metadata` object:

- `generated_at`: timezone-aware UTC timestamp.
- `duration_ms`: total Assurance execution duration.
- `report_id`: GitHub Actions run/attempt identity, or a local unique ID.
- `configuration_sha256`: deterministic digest of normalized effective
  Assurance settings; machine-specific absolute project paths are excluded.
- `manifest_sha256`: digest of the selected assurance manifest when one is used.
- `git`: allowlisted commit, ref, and repository values when supplied by
  GitHub Actions.
- `ci`: GitHub Actions workflow/job/run information when running in Actions.

The aggregate summary also includes `duration_ms`. Each check continues to
carry its own duration, evidence, and structured findings. The configuration
digest is stable for the same effective configuration; timestamps and report
IDs are intentionally run-specific.

The Markdown renderer includes per-check evidence and structured finding
details in addition to the summary and reproducibility information. It escapes
project-controlled Markdown text and uses fenced JSON for evidence payloads.
The machine-readable report contract is published at
[`docs/schemas/assurance-report.v1.schema.json`](schemas/assurance-report.v1.schema.json).

Validate a saved report and render Markdown without rerunning any checks:

```powershell
python scripts/validate_assurance_report.py .rifai/assurance/project-report.json --markdown-output .rifai/assurance/project-report.md
```

The repository Assurance job runs the project checks once, validates the
resulting JSON report, appends its Markdown rendering to the GitHub Actions
job summary, and uploads the JSON/Markdown report together with TwinSpec
reports and failure reproducers. The downloadable artifact is retained for
14 days. The validator's semantic checks use the Python standard library and the
installed Rifa'i package. CI additionally validates emitted documents against
the published Draft 2020-12 JSON Schema using the `jsonschema` package from
the optional `dev` extra; it is not a runtime dependency.

## Scope and limitations

Phase 48 is an integration and assurance architecture layer. It does not add
source syntax, language semantics, bytecode opcodes, VM behavior, Native ABI
changes, package protocol changes, runtime dependencies, or a concurrency
scheduler. TwinSpec remains property-based testing and differential execution,
not formal proof or exhaustive input exploration.

The source-check runner currently uses the documented VM and Native execution
paths with file I/O disabled. Projects requiring file-system integration should
exercise that capability in dedicated tests with an explicit test sandbox.
Native and VM resource counters are not treated as numerically interchangeable.


## Phase 53 compatibility and dual-backend evidence

The repository manifest now requests both `vm` and `native`. Source checks
run against both backends when a supported C11 compiler is available, compare
program output, and retain backend-specific evidence. The existing Windows
Native runtime job remains an independent platform check.

The v1 report reader accepts pre-Phase-52 documents (without provenance
metadata), Phase-52 metadata documents, and current reports. The format ID
remains `rifai.assurance.report.v1`; new optional metadata does not make older
v1 documents unreadable. Reports that include metadata are validated against
its timestamp, configuration and manifest digests, CI/Git identity, and
effective parameters. When Native is selected, the effective parameters also
record the resolved compiler executable, path, and version when available;
this identity participates in the configuration fingerprint.

The JSON Schema intentionally leaves the provenance metadata property
optional for v1 compatibility. New Phase 53 CI output is expected to include
it, and CI validates each emitted report against the schema as well as the
semantic validator.


## Concurrent schedule checks

The Assurance Engine also discovers and runs bounded declarative concurrency
models stored as *.schedule.json files below tests, examples, or assurance.
A manifest can include a check with kind = "schedule"; its seed is deterministic
and its cases value overrides the maximum number of terminal/deadlock/failure
schedules. Reports are retained under .rifai/assurance/schedules/.

A schedule check is PASS only when exploration completes within its configured
bounds and every invariant holds. A reproduced deadlock, invariant violation,
operation error, or inconsistent terminal state is FAIL. Reaching a state,
depth, or schedule budget is BLOCKED/INCOMPLETE, never silently successful.
See phase59-concurrency-assurance.md for the format and the model's limits.
