# Phase 31.5 — Compiler Stabilization, Correctness & Security Hardening

## Objectives

Phase 31.5 stabilizes the compiler and developer tooling after the Phase 31 workspace build release. It does not add language syntax, opcodes, or a new bytecode format.

## Delivered fixes

### 1. Optimizer correctness

- Removed enum equality and inequality operations from the global common-subexpression elimination (CSE) reuse set.
- Enum payloads are immutable as tagged values, but payloads may contain mutable reference-backed arrays. Reusing an earlier equality result after an array mutation can therefore change observable program behavior.
- CSE remains available for primitive equality, whose operands are immutable scalar values. Enum equality remains excluded until heap-memory versioning or equivalent invalidation is implemented.

### 2. Debug Adapter Protocol hardening

- Added a 16 KiB aggregate DAP header limit, with bounded line reads.
- Duplicate headers are rejected rather than silently overwritten.
- External source lookup for .rbc files is constrained to the nearest project root containing rifai.toml; when no manifest exists, the bytecode file's directory is the root.
- Resolved paths outside that root, including symlink escapes, are ignored. Embedded debug source remains supported.
- Deeply nested JSON that exceeds the host parser's recursion limit is reported as a DAP protocol error.

### 3. Lexer resilience

- Oversized integer literals that exceed the Python runtime's configured decimal conversion limit now produce a normal lexer diagnostic.
- The compiler no longer leaks the host ValueError from integer conversion for this input.

### 4. Metadata and documentation hygiene

- Updated bytecode opcode and serializer docstrings to describe v7.
- Updated registry HTTP User-Agent strings to the package version 0.32.0.

## Regression coverage

- Optimized and unoptimized IR execution are compared on enum equality/inequality where a nested array or mutable struct in an enum payload is mutated between comparisons.
- DAP tests cover duplicate headers, oversized header blocks, and an untrusted bytecode file whose absolute source_name points outside the selected project.
- Lexer tests lower the host integer conversion threshold temporarily and assert a structured lexer diagnostic is emitted.

## Compatibility

- No source-language syntax changed.
- No opcode or serialized bytecode format changed; bytecode v7 and legacy readers remain unchanged.
- Valid in-project source lookup and embedded-source debugging remain supported.
- The hardening changes reject malformed or out-of-root debugger metadata; they do not affect VM execution of verified bytecode.

## Explicit boundary

The generic external object-storage registry interface still uses GET/PUT and does not expose a portable compare-and-swap primitive. This phase does not claim cross-process transactional publishing for arbitrary third-party storage backends; deployments requiring concurrent publishers must provide serialization or conditional-write guarantees at that storage layer.

## Validation

Pull request #32 CI passed on commit `d57e14cac24b0fa38b0a80dd91d4dd37c94eb112`: 494 Python tests passed on Linux in 10.30 seconds; 29 Native Runtime and Win32 file-capability tests passed on Windows in 17.50 seconds. All CI smoke steps also passed, including the developer tooling, package manager, Phase 31 package/workspace builds, debugger, and the examples and validation steps for Phases 10–26.
