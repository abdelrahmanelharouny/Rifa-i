# Phase 24 — Native Compilation Backend

## Objective

Add an alternate native target that compiles the existing verified typed IR
into a standalone executable, without changing the language grammar, bytecode
v7 schema, serializer, or reference VM.

## Architecture

- Consume the same verified `IRModule` produced by `Compiler`.
- Validate IR with `IRVerifier` before native code generation.
- Emit C11 functions, typed SSA temporaries, local/global variables, basic-block
  labels, edge copies, branches, direct function calls, and returns.
- Invoke Clang/GCC/compatible `cc` through an argument vector (no shell).
- Support `CC`, explicit compiler selection, `-O0` through `-O3`, optional
  emitted C source, compiler/version reporting, and atomic executable output.
- Keep `rifai compile` and `rifai run` on the bytecode/VM path; native building
  is explicit through `rifai native`.

This is direct IR-to-C code generation. The produced executable does not
contain the Python VM or a bytecode dispatch loop.

## Native language subset

Supported:
- `int`, `float`, `bool`, and `string`.
- Scalar local and global variables.
- User-defined functions, forward calls, recursion, and return values.
- IR basic blocks, conditionals, loops, and block-parameter edge copies.
- Numeric arithmetic, modulo, comparisons, booleans, unary operators, and print.
- `abs`, `min`, `max`, `sqrt`, `round`, `to_int`, `to_float`,
  `to_string`, `contains`, `starts_with`, and `ends_with`.

VM-only constructs (arrays, structs, enums, payload matching, collection
built-ins, file I/O, and substring indexing) fail with an explicit unsupported
feature diagnostic. No implicit VM fallback occurs.

## Runtime contract

- Native integers are signed 64-bit and all overflow traps. This is narrower
  than the reference VM's arbitrary-precision Python integers.
- Floating-point values use C `double`; results must remain finite. Native
  decimal formatting can differ from Python in the final digits.
- Strings are UTF-8 C strings. Embedded NUL/control characters outside newline,
  carriage return, and tab are rejected.
- Integer modulo preserves Rifa'i/Python sign semantics, not C remainder.
- User call depth is capped at 1024 including the main frame.
- Individual strings are capped at 16 MiB; cumulative dynamically allocated
  strings are capped at 64 MiB per process and released at exit.
- The current target does not mirror the VM's configurable instruction,
  operand-stack, output, or file-capability limits.

## Benchmarks and verification

- Added native execution comparison benchmark with output parity checks and
  VM/native timings. Native timing includes process startup and output capture.
- Added end-to-end compile-and-run tests for globals, branches, loops, user
  calls, recursion, short-circuit logic, strings, supported built-ins,
  negative modulo, overflow traps, unsupported constructs, and missing
  compiler diagnostics.
- CI builds and executes a standalone native example, saves generated C source,
  runs the native-vs-VM benchmark smoke case, and enforces no timing threshold.

## Version and compatibility

- Package version: 0.25.0.
- Bytecode format: v7, unchanged.
- Existing Python VM and bytecode execution remain available and unchanged.
- Native compilation requires an installed Clang/GCC-compatible compiler.
