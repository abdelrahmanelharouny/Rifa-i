# Phase 39 — Standard Library Expansion

## Objective

Expand the bundled standard library into a useful, consistent set of
source-level modules while preserving the ordinary Rifa'i compilation model.
Standard-library functions pass through import resolution, parsing, semantic
analysis, generic specialization, IR, and the normal runtime.

## Delivered

### Generic foundations

- Added @std/option with generic Option<T> and is_some, is_none, unwrap_or,
  map, and_then, or_else, unwrap_or_else, and filter.
- Expanded @std/core with generic apply, tap, and constant helpers.
- Added generic array map, filter, fold, any, all, count_where, for_each,
  reverse, and concat to @std/collections.

### Numeric and collection algorithms

- Expanded integer helpers with min/max, sign, parity, factorial, primality,
  and least-common-multiple operations.
- Added floating-point absolute value, square/cube, clamp, sum/mean, and
  linear interpolation.
- Added stable integer insertion sort and order-preserving integer
  de-duplication without mutating input arrays.

### Strings and conversion

- Added substring search, prefix/suffix checks, non-overlapping occurrence
  counting, split, reverse, and left/right padding.
- String indexing, splitting, and reversal use Rifa'i's code-point-aware
  intrinsics, not UTF-8 byte offsets.
- Added Option-returning decimal integer and boolean parsers, plus explicit
  int/float/bool conversions.

### Iteration and file helpers

- Added a half-open stepped integer iterator supporting positive and negative
  steps. A zero step represents an empty range.
- Added append, append-line, copy, read-lines, and write-lines helpers while
  retaining explicit file-I/O capability and root confinement.
- Updated packaged-resource checks, package documentation, and examples.

## Compatibility

- Python package version: 0.40.0.
- Bytecode remains v8.
- No lexer, parser, type-system, opcode, or native ABI changes.
- Existing Result<T, E>, range, chars, and prior standard-library functions
  remain available.
- All new APIs are source modules; no third-party runtime dependency is added.

## Validation

Verified on the final Phase 39 implementation in PR CI run [46719614145](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46719614145):

- **580 passed** on each of CPython 3.11, 3.12, 3.13, and 3.14.
- **41 passed** in the Windows native runtime suite, including VM/native parity and sandboxed file helpers.
- VS Code VSIX package build and archive inspection succeeded.
- Python 0.40.0 wheel and source distribution built and validated; the wheel installed in an isolated environment outside the source tree, verified its bundled `option.rif` resource and version, and passed a CLI execution smoke test.
