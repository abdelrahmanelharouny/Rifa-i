# Phase 21 — Developer Toolchain

## Objective

Turn the compiler, language server, and debugger into a practical daily-use
toolchain without changing language semantics or the bytecode format.

## Delivered

### Interactive REPL

- Added rifai repl and rifai-repl.
- Supports multi-line code, persistent variables/functions, :history,
  :reset, :help, and :quit.
- Keeps a deterministic source transcript and recompiles on each submission;
  only output from the newest submission is shown.
- File I/O is disabled in the REPL so replaying earlier source cannot repeat
  external file side effects.

### Source formatter

- Added format_source() and the rifai format / rifai-fmt commands.
- Canonical indentation, operator spacing, delimiter spacing, and block layout.
- Preserves string literals and line comments.
- Validates lexer/parser results before formatting; invalid or incomplete source
  returns diagnostics and is never rewritten.
- Supports stdout, --write, --output, and CI-friendly --check.

### LSP and editor features

- Added whole-document formatting.
- Added a quick fix that inserts a missing semicolon when the parser reports
  the exact semicolon diagnostic.
- Added semantic rename using resolved symbol identity for variables,
  parameters, and functions in the active document.
- Rename rejects reserved names and validates the complete candidate source
  before returning edits, preventing edits that introduce syntax or semantic
  errors.
- Existing diagnostics, completion, hover, definition, references, symbols,
  and signature help remain available.

### Debugger improvements

- Added watch, unwatch, and watches to the interactive debugger.
- Watches are re-evaluated whenever execution pauses and can inspect locals,
  globals, struct fields, and constant array indexes.
- DAP evaluate uses the same safe path resolver.
- Arbitrary source expressions, function calls, Python evaluation, and mutation
  are never executed.

### Language testing framework

- Added rifai test and rifai-test.
- Discovers an individual .rif program or recursively scans a directory.
- Supports .rif.out golden-output files and .rif.err expected-diagnostic
  files. Tests without sidecars are compile-and-run smoke tests.
- Runs each case in a fresh VM with file I/O disabled.
- Reports individual failures and exits non-zero when a test fails or no tests
  are found.

## Compatibility

- Package version: 0.22.0.
- Bytecode format remains v7; no opcode or serialized schema changes.
- Existing CLI commands, compiler APIs, and LSP features are retained.
- Editor package version advanced to 1.0.0.

## Verification

New unit coverage exercises formatter idempotence and syntax rejection, REPL
state persistence, golden output and expected compilation errors, safe
inspection paths, debugger watch expressions, LSP formatting, quick fixes,
rename and rename collision rejection. The full GitHub Actions workflow is
the final integration gate for the branch.
