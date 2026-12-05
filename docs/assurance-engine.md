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
| `kind` | `language-tests`, `source`, or `twinspec` |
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

The standalone `rifai-assure` entrypoint exposes the same options.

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
