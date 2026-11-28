# Native C11 Backend — Phase 24

## Overview

The native target compiles the verified typed `IRModule` directly into C11
source and invokes an installed Clang, GCC, or compatible `cc` compiler. It
does not lower through serialized bytecode and does not bundle an interpreter.
The generated output is a standalone native executable.

Use:

```bash
rifai native program.rif -o program --emit-c program.c
./program
```

Compiler discovery order is the explicit `--compiler` option, the `CC`
environment variable, then `clang`, `gcc`, and `cc`. Compilation uses
`-std=c11` and a selected native optimization level (`-O0` through `-O3`).
The command is passed as an argument vector; no shell is involved. The
executable is written through a temporary file and atomically replaces the
destination only after successful compilation.

## Supported native subset

- Primitive types: `int`, `float`, `bool`, and `string`.
- Local and global scalar storage.
- User functions, forward calls, recursion, and return values.
- IR basic blocks, conditional branches, loops, and block-parameter edge copies.
- Integer and floating-point arithmetic, modulo, comparisons, boolean
  operations, unary negation, and logical not.
- String concatenation, equality/inequality, and scalar printing.
- Scalar built-ins: `abs`, `min`, `max`, `sqrt`, `round`, `to_int`,
  `to_float`, and `to_string`.
- String built-ins: `contains`, `starts_with`, and `ends_with`.

The implementation uses direct C functions and branches, not a bytecode
dispatch loop. The generated C source can be retained with `--emit-c`.

## Deliberate VM-only features

The native target currently rejects:
- Arrays and collection operations (`len`, `push`, `pop`, indexing, mutation).
- Structs, enums, payload enums, and pattern matching.
- File I/O built-ins (`read_text`, `write_text`, `file_exists`).
- String `substring` (the reference language indexes strings by characters;
  the current native runtime's strings are byte-oriented UTF-8).
- Any IR opcode or value type not listed in the supported subset.

These features continue to work through the normal verified bytecode and VM
path. Native compilation never silently switches back to the VM. An
unsupported construct fails native compilation with an explicit diagnostic.

## Runtime contract and compatibility

The reference VM represents `int` with Python's arbitrary-precision integer.
The initial native target uses signed 64-bit `int64_t`; operations that would
overflow trap with exit code 70 instead of invoking C signed-overflow behavior.
Native `to_int` also traps when a floating-point value is outside that range.

Native `float` is C `double`. Non-finite intermediate results trap. Float
printing uses C round-trip formatting and can differ from Python's exact
shortest-decimal rendering in the final digits. The native string representation
is UTF-8 C strings; embedded NUL and unsupported control characters are
rejected. String concatenation checks a 16 MiB individual string limit.

The emitted runtime also enforces a 1024-frame user-call-depth limit and a
64 MiB cumulative allocation limit for dynamically created strings. Temporary
strings are released at process exit. The native target does not yet mirror
the VM's configurable instruction budget, operand-stack budget, output budget,
or file capability model.

Bytecode format v7, the bytecode serializer, the Python VM, the debugger, and
the default `rifai compile` / `rifai run` workflows are unchanged. Native
compilation is opt-in through `rifai native`.

## API

```python
from rifai import Compiler, NativeCompiler

result = Compiler().compile(source, source_name="program.rif")
if not result.is_success or result.ir_module is None:
    raise RuntimeError(result.diagnostics)

native = NativeCompiler().compile(
    result.ir_module,
    "program",
    optimization=2,
    emit_c_path="program.c",
)
print(native.executable_path)
```

The public API raises `NativeBackendUnsupported` for language constructs
outside the supported target and `NativeBackendError` for toolchain or build
failures.
