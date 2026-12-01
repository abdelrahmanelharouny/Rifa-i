# Changelog

All notable Rifa'i compiler and toolchain changes are recorded here. Version
numbers refer to the Python distribution; the bytecode format is versioned
independently.

## 0.38.0 — 2026-12-01

### Phase 37 — Stability, Documentation & Release Readiness

- Aligned package-manager and compiler-architecture documentation with local
  path dependencies, workspace builds, and bytecode v8.
- Added release metadata, documented package support, and a consolidated
  release checklist.
- Added CPython 3.11–3.14 CI coverage and built-distribution installation
  smoke tests.
- Added a GitHub Release workflow that builds Python wheel/sdist artifacts and
  a VS Code VSIX. PyPI upload is opt-in and uses trusted publishing.

## 0.37.0 — Phase 36

- Added import-aware Language Server analysis for local and standard-library
  imports.
- Completed current-syntax highlighting in the VS Code TextMate grammar.
- Added integrated Python VM/native C11 parity coverage for closures, traits,
  iterators, typed Results, and Unicode iteration.

## 0.36.0 — Phase 35

- Added generalized trait-based iteration with associated `Item` types.
- Added standard `range` and Unicode-aware `chars` iterators.
- Preserved array `for-in` source compatibility.

Earlier development milestones are summarized in the phase reports under
[`docs/`](docs/).
