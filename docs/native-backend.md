# Native C11 Backend — Native Runtime Parity

## Overview

The native target compiles verified typed IR directly to C11 and invokes
Clang, GCC, or a compatible compiler. It produces a standalone executable; it
does not serialize bytecode, bundle the Python VM, or silently fall back to
interpretation.

```bash
rifai native program.rif -o program --emit-c program.c
./program
```

Compiler discovery order is the explicit `--compiler` option, the `CC`
environment variable, then `clang`, `gcc`, and `cc`. Compilation uses
`-std=c11` with `-O0` through `-O3`. Compiler invocation is an argument
vector, not a shell command, and the destination executable is replaced only
after a successful temporary build.

## Supported native language features

- Primitive values: `int`, `float`, `bool`, and `string`.
- Arbitrary-precision integer arithmetic, comparison, modulo, and conversion.
- Local/global storage, user functions, forward calls, recursion, and return values.
- IR basic blocks, branches, loops, and block-parameter edge copies.
- Homogeneous arrays, including nested arrays and arrays of nominal values:
  construction, indexing, assignment, `len`, `push`, and `pop`.
- Struct construction, field reads/writes, reference aliasing, and nested fields.
- Unit and payload enums, enum equality, payload extraction, and exhaustive
  `match` lowering.
- Scalar and aggregate `print` / `to_string`.
- Numeric built-ins: `abs`, `min`, `max`, `sqrt`, `round`, `to_int`,
  and `to_float`.
- String built-ins: `contains`, `starts_with`, `ends_with`, and
  Unicode-code-point-aware `substring` and `len`.
- Sandboxed file built-ins: `read_text`, `write_text`, and `file_exists`,
  when the file capability is explicitly enabled.

The generated program uses direct C functions, typed locals, native branches,
and reference objects. There is no bytecode dispatch loop. The complete C
source can be saved using `--emit-c`.

## Integer model

Native `int` is no longer a signed 64-bit value. It uses dynamically sized
base-2^32 limbs and supports signed arbitrary-precision arithmetic up to the
VM's default limit of **1,000,000 bits**. Integer constants are emitted as
decimal strings and parsed by the generated runtime. Addition, subtraction,
multiplication, comparisons, modulo, integer-to-float conversion, and
formatting operate on the arbitrary-precision representation.

Modulo follows Rifa'i/Python semantics: the result has the sign of the divisor.
Integer division produces a `float`, as it does in the reference VM. Division
by zero and integer-limit violations trap with exit code 70.

The limit currently matches the VM default; the Native API does not yet expose
per-program integer-limit configuration. The implementation is bounded, but
temporary BigInt and aggregate allocations are retained until process exit.
The generated runtime enforces a **256 MiB cumulative allocation cap**.

## Aggregate values and memory

Arrays and structs are native reference objects. Assignment and function
arguments preserve aliasing, so mutating an array or struct through one
reference is visible through its aliases. Arrays are homogeneous and limited
to **1,000,000 items**. Array bounds, type, and empty-pop failures trap.

Enums are immutable values containing a type, variant, and typed payload.
Enum equality compares payloads recursively, including nested arrays and
structs. Pattern matching is lowered to enum tests, payload reads, and native
control-flow branches.

The runtime currently uses process-lifetime allocation with cleanup at exit,
rather than the VM's managed-heap collection strategy. It applies a
**256 MiB cumulative allocation cap**, a **16 MiB individual string cap**, and
a **1024-frame call-depth cap**. The configured limits are not yet exposed as
runtime command-line flags. The executable does not enforce the VM's
instruction budget, operand-stack budget, or captured-output budget.

## Strings and file I/O

Native strings are UTF-8 C strings. Embedded NUL bytes are not supported.
`len` and `substring` operate on Unicode code points, not UTF-8 bytes.
Search, prefix, suffix, concatenation, and equality are byte operations over
validated UTF-8; these operations preserve UTF-8 code-point boundaries.

File I/O is disabled by default. Enable it explicitly with:

```bash
rifai native program.rif --allow-file-io -o program
```

The CLI confines access to the directory containing the source file. Relative
paths are required; absolute paths, parent-directory traversal, and paths that
resolve through symlinks outside the root are rejected. Reads and writes are
limited to **1 MiB** by default, text must be valid UTF-8, and writes use a
temporary file followed by an atomic replacement. File I/O currently relies on
POSIX path and file APIs; native programs without the file-I/O capability do
not require those APIs.

The Python API must supply the capability and its root explicitly:

```python
from pathlib import Path
from rifai import Compiler, NativeCompiler

result = Compiler().compile(source, source_name="program.rif")
if not result.is_success or result.ir_module is None:
    raise RuntimeError(result.diagnostics)

native = NativeCompiler(
    allow_file_io=True,
    file_root=Path("project").resolve(),
).compile(result.ir_module, "program", optimization=2)
```

## Compatibility and unsupported operations

The native target now covers the language's core primitive, collection,
nominal, enum, and pattern-matching operations. Constructs still rejected
include unsupported IR opcodes, unsupported host integrations, and values
whose representation is not defined by the language runtime.

Native `float` remains C `double`. Non-finite results trap, and float
printing can differ from Python's shortest-decimal rendering in the final
digits. Native string values cannot contain NUL bytes. The file capability is
opt-in and uses POSIX APIs. The process-lifetime memory strategy and resource
caps also differ from the VM's managed heap and configurable execution budgets.

Bytecode format v7, the serializer, Python VM, debugger, and default
`rifai compile` / `rifai run` workflows are unchanged. Native compilation is
opt-in through `rifai native`.

## API errors

`NativeBackendUnsupported` is raised for unsupported types, IR operations, or
capabilities. `NativeBackendError` reports invalid IR, toolchain failures, or
build failures.
