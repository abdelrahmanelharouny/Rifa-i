# Phase 36 — Language Maturity & Runtime Parity

## Objective

Close integration gaps between the source compiler, editor tooling, Python VM,
and native C11 backend without changing the established language semantics or
bytecode v8 format.

## Delivered

### Import-aware Language Server

- File-backed LSP documents use the same `ModuleResolver` as normal
  compilation before generic specialization and semantic analysis.
- Relative project imports and `@std` imports participate in live diagnostics,
  hover, completion, and symbol resolution.
- Root document AST nodes retain their original source coordinates. Imported
  declarations participate in semantic analysis but are kept outside the
  opened document's navigation ranges.
- Rename validation resolves imports using the current file URI.
- Imported symbol names are displayed without internal module-mangling
  prefixes.
- Keyword completions now include traits, impl blocks, associated types,
  visibility modifiers, and `for-in` syntax.

### VS Code language support

The TextMate grammar now highlights trait declarations and implementations,
associated type declarations, visibility modifiers, generic function
declarations, `for-in`, `Self`, `Result`, `Iterator`, qualified names, and
the postfix `?` operator. The extension version is 1.1.0. The grammar is
presentation-only; parser and Language Server diagnostics remain authoritative.

### Integrated VM/native parity regression

Added `examples/phase36_runtime_parity.rif` and a regression suite that runs
one integrated language program combining:

- Imported `@std/iter` and `@std/result` modules.
- User-defined Iterator implementation with an associated `Item` type.
- Generic functions constrained by `Iterator`.
- A returned lambda with a lexical capture and indirect invocation.
- Trait implementation and default-method dispatch.
- Typed Result success and error propagation.
- Unicode code-point iteration.

The suite compares the Python VM and native C11 output with compiler
optimization enabled and disabled, and low GC thresholds. Additional tests
cover formatter idempotence, project-local and standard module resolution in
the LSP, imported-function hover/completion, root-file diagnostic coordinates,
and VS Code grammar coverage.

## Runtime and compatibility contract

- Bytecode remains **v8**. No new opcodes, serialized fields, or runtime ABI
  changes are introduced.
- Traits, associated types, iterators, and Result propagation remain
  compile-time lowering features.
- Closures keep the bytecode v8 representation and native typed adapters.
- Unsupported native IR fails explicitly; native execution never silently
  falls back to the VM.
- VM and native resource budgets retain their documented backend-specific
  units. Native does not expose Python VM debugger hooks or host initial-global
  injection; platform math libraries may differ by a final floating-point
  unit in the last place.

## Version updates

- Python package: **0.37.0**.
- VS Code extension: **1.1.0**.
- Bytecode: **v8**, unchanged.

## Validation

GitHub Actions runs the full Python suite, Windows native-runtime suite,
Phase 36 integration tests, and a command-line compile/run/inspect/native
smoke test. Final counts and post-merge status are recorded after CI
completes.
