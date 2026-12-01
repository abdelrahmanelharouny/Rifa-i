# Phase 41 — Advanced Language Capabilities

## Objective

Extend Rifa'i's enum matching with expressive, statically checked guards
without weakening exhaustiveness or splitting VM and Native semantics.

## Delivered

- Optional boolean guards on enum arms:
  Enum.Variant(bindings) if condition => expression.
- Guarded wildcard fallbacks: _ if condition => expression.
- Guards run only after their pattern matches and payload bindings are ready.
  A false guard continues to the next arm; the subject is evaluated once.
- Repeated guarded cases for one variant are allowed. An unguarded case covers
  its variant, so later cases for that variant are diagnosed as unreachable.
- Guarded patterns do not count toward exhaustiveness, including guards that
  happen to be constant true. Every enum variant still needs an unguarded case
  or an unguarded wildcard fallback.
- Guards must be boolean and payload names are available in both guard and
  result expressions.
- Guard expressions are included in AST inspection and nested function/lambda
  collection.
- Lowering uses ordinary typed IR branches shared by VM and Native.

## Compatibility

- Python package version: **0.42.0**.
- Bytecode remains **v8**.
- No new opcodes, parser-level type-system changes, VM/native runtime ABI
  changes, or external dependencies.
- Existing unguarded match syntax and diagnostics remain compatible.

## Validation

The final implementation, example, and documentation commit passed PR CI run
[46735681105](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46735681105):

- **598 passed** on each of CPython 3.11, 3.12, 3.13, and 3.14.
- **59 passed** in the Windows native-runtime suite, including guarded-match
  execution checks.
- VS Code VSIX packaging and archive inspection succeeded.
- Python 0.42.0 wheel and source distribution built and validated; isolated
  wheel installation verified package resources, version metadata, and CLI.

The report/release-documentation commit is revalidated by the PR workflow.
