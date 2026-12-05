# Phase 52 — Assurance CI & Project Reports

## Objective

Make project-level Assurance output useful as a CI deliverable: reproducible,
self-describing, machine-checkable, readable in GitHub, and downloadable with
the evidence produced by its checks. Preserve the existing
`rifai.assurance.report.v1` format and the 1.0 candidate language/runtime freeze.

## Delivered

### Report provenance and reproducibility

- Added a timezone-aware UTC generation timestamp, total execution duration,
  and unique report identifier.
- Added a stable SHA-256 fingerprint of the normalized effective Assurance
  configuration, excluding machine-specific absolute project paths.
- Added a SHA-256 digest for the selected assurance manifest when one is used.
- Included effective command-line overrides and execution budgets in the fingerprint, so changing a seed, target, case count, or timeout produces a distinct configuration digest.
- Added allowlisted Git commit/ref/repository and GitHub Actions workflow/job/run
  context without recording arbitrary environment variables.
- Retained per-check duration, evidence, and structured findings; aggregate
  summary now includes total duration.

### Report validation and rendering

- Added `validate_report_document` to verify the report format, required
  metadata, status values, non-negative durations, structured finding fields,
  and consistency between check statuses and aggregate counts.
- Added `scripts/validate_assurance_report.py` to validate a saved JSON report,
  atomically write its Markdown rendering, and append the same Markdown to a
  GitHub Actions step summary.
- Expanded Markdown output with a check table, per-check evidence, structured
  finding details, run metadata, revision context, and reproducibility hashes.
- Escaped project-controlled Markdown text and selected safe code fences for
  embedded JSON evidence.
- Published `docs/schemas/assurance-report.v1.schema.json` for external
  consumers. The report identifier remains `rifai.assurance.report.v1`;
  metadata additions are additive.

### CI integration

- The dedicated Assurance job now executes the configured checks once and
  writes `.rifai/assurance/project-report.json`.
- The validator creates the companion Markdown report and publishes it to the
  GitHub Actions job summary without rerunning Assurance.
- CI validates the report's provenance fields and the existing TwinSpec
  composite/stateful/contract evidence.
- The job uploads JSON, Markdown, TwinSpec reports, and failure artifacts as a
  single GitHub Actions artifact with a 14-day retention period.
- The production-acceptance audit now checks that the report schema, validator,
  regression tests, and CI publication/artifact flow remain present.

## Compatibility and boundaries

- Package version: `0.53.0`.
- The report format identifier remains `rifai.assurance.report.v1`.
- No source grammar, lexer/parser/type system, bytecode v8, VM/Native runtime
  semantics, Native ABI, package protocol, or mandatory dependency changes.
- The report validator and exporter use only the Python standard library and
  the installed Rifa'i package.
- A configuration digest identifies effective Assurance settings; it is not
  a digest of the entire repository. Source and TwinSpec checks continue to
  emit their own per-input hashes where applicable.
- The report is evidence of the checks actually configured and executed, not a
  proof that untested program behavior is correct.
- Git metadata is included only when supplied through recognized GitHub
  Actions variables. Local reports remain usable without Git or CI metadata.

## Validation

The Phase 52 regression suite covers report provenance, deterministic
configuration fingerprints, manifest hashing, GitHub Actions metadata,
Markdown evidence rendering/escaping, invalid aggregate-count detection,
validator output files, job-summary publication behavior, and the versioned
JSON Schema.

The CI acceptance job additionally verifies all five repository Assurance
checks pass; configuration and manifest digests exist; the report commit and
Actions run match the workflow execution; Markdown contains check evidence;
the stateful and contract TwinSpec reports are generated; and the JSON/Markdown/
TwinSpec artifact upload step is configured.

## Verified CI acceptance

The Phase 52 pull-request workflow completed successfully on 5 December 2026:
[workflow run #669](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47533349722).

- **Python matrix:** 689 tests passed on each of CPython 3.11, 3.12, 3.13, and 3.14.
- **Windows Native runtime:** 124 tests passed.
- **Project Assurance:** 5/5 checks passed, 0 failed, 0 blocked, and 0 skipped. The generated report recorded a 3,495 ms run and was validated before publishing the Markdown job summary.
- **VS Code extension:** VSIX packaging and inspection passed.
- **Python distributions:** wheel and sdist built; license metadata/text checks passed; the wheel installed in an isolated virtual environment and passed CLI, resource, language, and runtime smoke checks.
- **Production acceptance audit:** 15 automated checks passed with 0 failures and 5 owner-verification items still pending by design. These pending items are external release/ownership confirmations, not CI failures.

The CI uploaded the JSON/Markdown Assurance reports and TwinSpec evidence as
[artifact `rifai-assurance-reports-47533349722-1`](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/47533349722/artifacts/15938248298).
GitHub reports its 14-day expiration as 19 December 2026.

