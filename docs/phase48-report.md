# Phase 48 — Assurance Engine Architecture & TwinSpec Integration

## Status

**Implementation complete.** Phase 48 adds a project-level Assurance Engine
that composes existing Rifa'i compiler, bytecode verifier, VM, Native C11,
language golden-test, and TwinSpec facilities.

## Objectives delivered

- A versioned `rifai-assurance.toml` project manifest.
- Strict manifest parsing and validation.
- Safe project-relative path resolution; absolute paths, parent traversal,
  and symlink escapes are rejected.
- Automatic discovery for language golden tests, TwinSpec suites, and an
  existing `rifai.toml` package entry.
- Direct source assurance: compile, bytecode verification, VM execution, and
  optional Native C11 execution.
- VM/Native output comparison when both targets are selected.
- TwinSpec integration with deterministic seed/case overrides, shrinking,
  machine-readable suite reports, and persistent failure artifacts.
- Versioned JSON and Markdown reports plus human-readable terminal output.
- A `rifai assure` subcommand and standalone `rifai-assure` entrypoint.
- CI acceptance coverage and regression tests.

## Architecture

The implementation is located in `src/rifai/assurance.py`. It introduces
immutable check/config/result/finding records and one orchestration boundary.
Existing facilities remain the source of truth for their own semantics:

- `rifai.testing` executes language golden tests.
- `rifai.twinspec` owns property generation, differential execution,
  shrinking, and minimized reproducers.
- `Compiler` and `BytecodeVerifier` own source compilation and bytecode
  validation.
- `VirtualMachine` and `NativeCompiler` execute the requested targets.

The Assurance Engine does not duplicate the compiler or TwinSpec algorithms.
It normalizes their outcomes into a stable report contract.

## Manifest contract

The manifest schema is version 1. Supported check kinds are:

- `language-tests`: one `.rif` test or a directory of golden tests.
- `source`: compile, verify, execute, and optionally compare VM/Native.
- `twinspec`: run one `*.twinspec.toml` suite.

All manifest paths are relative to the project root and must resolve inside
it. Source assurance disables file I/O. Native checks are explicit; the default
target is VM to keep local assurance usable without an installed C compiler.
When Native is requested but no compatible C compiler exists, the check is
reported as BLOCKED and the command exits with status 2.

## Report contract

Reports use `rifai.assurance.report.v1`. Stable fields include the project,
tool version, Python/platform metadata, run configuration, aggregate check
counts, per-check results, structured finding codes, and evidence. TwinSpec
suite reports and minimized failure artifacts are retained below
`.rifai/assurance/`, which is Git-ignored.

Exit codes:
- `0`: all enabled checks passed.
- `1`: one or more checks failed.
- `2`: invalid invocation/configuration or a requested check was blocked.

## Compatibility

Phase 48 is tooling-only:

- No Rifa'i source syntax or language semantics changed.
- Bytecode emission and v1-v8 read/verify/execute compatibility are unchanged.
- Native C11 ABI and runtime semantics are unchanged.
- Package manifest, lockfile, SemVer, and registry protocol are unchanged.
- No mandatory runtime dependency was added.

The Phase 42 candidate feature-freeze policy is not silently rewritten. Phase
48 introduces an Assurance Engine that can support future language evolution;
any future Contracts, Effects, Tasks, Actors, or Replay syntax remains subject
to its own RFC, language-spec update, bytecode design, compatibility analysis,
and dedicated acceptance phases.

## Validation scope

The Phase 48 regression suite covers manifest validation, target validation,
path traversal rejection, source compilation and VM execution, language-test
and TwinSpec discovery/integration, failure reporting, blocked Native target
behavior, output renderers, and CLI report writing.

Repository CI runs the unified Assurance Engine using the committed manifest.
The exact passing test counts and workflow result are recorded by the Phase 48
pull-request validation, not inferred from this report's implementation status.

## Known boundaries

- A passing assurance report is evidence from the configured checks, not a
  formal proof of program correctness.
- Property-based tests cover generated inputs only; they do not exhaust a
  type's entire input domain.
- VM and Native execution budgets describe different runtime units.
- Native execution requires a host C11 compiler.
- Source assurance disables file I/O to keep checks isolated. Use dedicated
  sandboxed integration tests for I/O behavior.
- The standalone language test runner and TwinSpec retain their established
  failure semantics and artifact formats; the Assurance Engine wraps, rather
  than replaces, them.
