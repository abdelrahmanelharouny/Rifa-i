# Phase 41 — Advanced Language Capabilities

## Objective

Add a more expressive matching construct while preserving static typing,
exhaustiveness guarantees, source-level diagnostics, and backend parity.

## Delivered

- Added optional boolean guards to enum match arms:
  \`Enum.Variant(bindings) if condition => expression\`.
- Added guarded wildcard fallback syntax: \`_ if condition => expression\`.
- Payload bindings are in scope while the guard and body are analyzed.
- The guard must be boolean and is evaluated only after its pattern matches.
- False guards continue to the next arm; the match subject is evaluated once.
- Guarded patterns do not count toward exhaustive coverage. An unguarded
  wildcard or an unguarded arm for every variant is still required.
- Repeated guarded cases for a variant are allowed; once an unguarded case
  covers a variant, later cases for that variant are diagnosed as unreachable.
- Guard expressions participate in AST inspection and lambda/function
  reference collection.
- Lowering uses ordinary conditional IR blocks. No bytecode format, opcode,
  runtime ABI, or native ABI change was needed.

## Compatibility

- Python package version: **0.42.0**.
- Bytecode remains **v8** and all existing match syntax remains valid.
- No new external dependency.
- VM and Native share the exact match/guard control-flow implementation.

## Validation

CI results are recorded after the Phase 41 pull-request workflow completes.
