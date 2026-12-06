# Native C11 Backend — Runtime and Resource Parity

## Overview

The native target compiles verified typed IR directly to C11 and invokes
Clang, GCC, or a compatible C compiler. It produces a standalone executable;
it does not serialize bytecode, bundle the Python VM, or silently fall back to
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
- First-class function values, nested lexical closures, typed indirect calls, and reference-safe capture environments.
- Trait methods, default methods, associated types, and generic trait bounds lowered to statically resolved ordinary calls.
- Generalized `for-in` iteration over arrays and user-defined `Iterator` implementations, lowered to existing branches and calls.
- Typed `Result<T, E>` construction, matching, combinators, and postfix `?` propagation lowered to enum and control-flow operations.
- IR basic blocks, branches, loops, and block-parameter edge copies.
- Homogeneous arrays, including nested arrays and arrays of nominal values:
  construction, indexing, assignment, `len`, `push`, and `pop`.
- Struct construction, field reads/writes, reference aliasing, and nested fields.
- Unit and payload enums, enum equality, payload extraction, exhaustive
  `match` lowering, and guarded enum-match arms.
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

## Memory management

The native runtime now uses a tracing mark-and-sweep collector instead of
retaining every allocation until process exit.

At native execution safe points, the collector traces:
- Global values.
- Live locals and SSA values in each active native call frame.
- Arrays, structs, and enum payloads reachable from those values.
- BigInt limbs and dynamically allocated strings referenced by live values.

The compiler computes SSA and local liveness for each IR safe point. Dead
intermediate values are therefore not kept alive just because their generated
C variables still exist. Cycles among arrays and nominal values are reclaimed
when no active root can reach them. The allocation registry is sorted for
pointer lookup during collection and swept objects are removed from the live
allocation budget.

The collector runs after **512 tracked allocations** by default, or earlier
when live tracked memory reaches 75% of its configured cap. Set
`gc_threshold` to tune the collection frequency or `gc_enabled=False` to
disable collection. The allocation registry itself is maintained separately
from the tracked language heap.

## Runtime limits

The Native API exposes the same default numeric limits used by the VM where
those limits have a direct native equivalent:

| Limit | Default | Meaning in the native target |
|---|---:|---|
| `max_steps` | 1,000,000 | Executed IR operations and block terminators |
| `max_stack_depth` | 100,000 | Reserved C-frame slots for locals, SSA values, edge copies, and root descriptors across active calls |
| `max_call_depth` | 1,024 | Active call frames, including the main frame |
| `max_string_length` | 16,777,216 | Unicode code points per string |
| `max_output_chars` | 16,777,216 | Total Unicode code points printed |
| `max_integer_bits` | 1,000,000 | Maximum BigInt bit length |
| `max_array_items` | 1,000,000 | Maximum items in one array |
| `max_file_bytes` | 1,048,576 | Maximum bytes read or written per file |
| `max_alloc_bytes` | 268,435,456 | Maximum live tracked native allocation bytes |
| `gc_threshold` | 512 | Tracked allocations between automatic collections |

The Native backend has no operand stack like the VM: it emits SSA values and
locals into C stack-frame slots. Consequently, `max_stack_depth` bounds the
combined number of such slots reserved by active C frames; it is an explicit
native storage budget, not a byte-for-byte reproduction of VM operand-stack
depth. Similarly, `max_steps` counts executed IR operations and terminators,
not C statements generated for each operation. GC root activation is more
precise than the storage cap: per-safe-point liveness maps keep only the SSA
values and locals actually needed, while the frame-slot cap measures all
reserved C-frame storage.

Allocation is accounted as **live tracked memory**, not cumulative lifetime
allocation. Collection releases unreachable objects and their owned buffers;
all remaining allocations are freed at process exit. Temporaries allocated
inside one IR operation are retained until its next safe point. The configured
memory cap therefore also bounds any single operation's temporary peak.

A limit violation traps with exit code 70 and a diagnostic identifying the
limit. Limit values must be positive integers (booleans are not accepted).
`gc_enabled` must be a boolean.

## Floating-point behavior

Native `float` uses IEEE-754 C `double`, as does Python's ordinary `float`.
The native formatter searches for the shortest decimal representation that
round-trips to the same binary64 value, and applies Python-compatible fixed
versus scientific notation thresholds. This aligns ordinary float printing
and `to_string` much more closely with the VM than fixed `%.17g` formatting.

Arithmetic still uses the platform C math library. Operations such as
`sqrt` may differ from Python's math library by a final unit in the last place
on some platforms; shortest formatting does not make the underlying computed
binary value identical. Non-finite results trap.

## Strings and file I/O

Native strings are UTF-8 C strings. Embedded NUL bytes are not supported.
`len` and `substring` operate on Unicode code points. Search, prefix,
suffix, concatenation, and equality operate over valid UTF-8 strings.
The default per-string limit is 16 Mi Unicode code points (with a maximum
UTF-8 storage bound of 64 MiB).

File I/O is disabled by default. Enable it explicitly in the CLI:

```bash
rifai native program.rif --allow-file-io -o program
```

The CLI confines file access to the directory containing the source file.
Relative paths are required; absolute paths, parent traversal, and symlink
resolutions outside the root are rejected. Reads and writes use a configurable
1 MiB default file limit. Reads validate UTF-8 and writes use an atomic
temporary-file replacement.

The file capability has platform-specific implementations: POSIX file APIs
on Linux/macOS and Win32 file APIs on Windows. Both paths are exercised by
dedicated Linux and Windows native-runtime CI jobs, including root confinement,
file-size limits, and file content parity.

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
    max_file_bytes=2 * 1024 * 1024,
).compile(result.ir_module, "program", optimization=2)
```

## CLI resource configuration

All native runtime limits can be overridden at build time:

```bash
rifai native program.rif \
  --max-steps 1000000 \
  --max-stack-depth 100000 \
  --max-call-depth 1024 \
  --max-string-length 16777216 \
  --max-output-chars 16777216 \
  --max-integer-bits 1000000 \
  --max-array-items 1000000 \
  --max-file-bytes 1048576 \
  --max-alloc-bytes 268435456 \
  --gc-threshold 512
```

Use `--no-gc` to disable automatic mark-and-sweep collection. The live
allocation cap continues to apply when collection is disabled.

## Compatibility and remaining differences

The native target supports the language operations listed above, but it is not
a drop-in replacement for every host-level VM behavior. Both backends report
source line and column for runtime traps whenever the compiled IR carries
source locations. The VM still owns Python-specific debugger integration and
host-provided initial globals. The native runtime exits with status 70 and
prints `Rifa'i native runtime error at line N, column M: ...`; when a host
constructs IR without source locations, it falls back to a location-free
runtime message.

Resource counters retain backend-specific units where the execution models
differ: the VM step budget counts logical bytecode instructions (including the
logical work represented by superinstructions), while the native step budget
counts emitted IR operations and terminators. The VM's operand-stack budget and
the native backend's aggregate active-frame-slot budget likewise measure
different storage models. These budgets are configurable and deterministic
within each backend; they are not cross-backend wall-clock or byte-for-byte
equivalence guarantees.

The source compiler currently emits bytecode format v11; its serializer,
verifier, Python VM, debugger, and default `rifai compile` / `rifai run`
workflows form the reference execution contract. The native target compiles a
verified subset of the same typed IR directly to C11; it does not execute the
Python VM bytecode container. The Phase 32 closure metadata and operations are
supported by the native target. Phase 55 task-bearing IR and Phase 56
actor-bearing IR are explicitly rejected with `NativeBackendUnsupported`;
they are not emitted as sequential code and do not silently fall back to VM
execution. Traits, associated types, Result propagation, and Iterator loops
are resolved before IR generation and therefore do not add runtime bytecode
operations. Native compilation is opt-in through `rifai native`.

## API errors

`NativeBackendUnsupported` is raised for unsupported IR operations or
capabilities. `NativeBackendError` reports invalid IR, toolchain failures, or
build failures. Invalid runtime-limit configuration raises `ValueError`.


## Native FFI and external C functions

Phase 29 adds two explicit interop paths. NativeFFICompiler builds a shared
library and generated header for C programs that call Rifa'i functions.
NativeInteropCompiler binds a checked Rifa'i function declaration to an
external C symbol when emitting C source. Both paths currently support
primitive int, float, bool, and string values, plus void returns.

The C ABI uses checked signed 64-bit integers even though Rifa'i integers are
arbitrary precision. C input strings are borrowed UTF-8; strings returned to
C are copied and must be released with rifai_string_free. Strings returned
from external C functions must remain valid while Rifa'i uses them. Stateful
exports and aggregate ABI values are not supported in ABI v1. Runtime traps
crossing the C-to-Rifa'i boundary are reported as status codes. FFI calls are
serialized because the native runtime state is process-global.

See docs/phase29-report.md for complete examples and the ABI contract.


## Cross-backend language parity

The Python VM and native backend consume the same verified, typed IR. The
following modern language constructs are lowered before the backend boundary:

| Language feature | Shared representation |
|---|---|
| Generic functions and nominal types | Concrete monomorphized declarations |
| Trait methods and default methods | Statically resolved ordinary function calls |
| Associated types | Concrete type substitution during specialization |
| Arrays and generalized iterators | Typed array operations, local storage, branches, and ordinary calls |
| Result propagation | Enum tag/payload operations, branches, and function returns |
| Closures | Bytecode v8 closure values and typed native closure adapters |

CI checks an integrated program containing closures, generic custom iterators,
trait default methods, Result propagation, standard-library imports, and
Unicode iteration against both execution targets. The integration is tested
with compiler optimization enabled and disabled, and with low collection
thresholds to exercise reference tracing. Runtime resource traps are also
executed on both backends, and their reported source coordinates are compared
against the reference VM.

Parity does not mean identical host implementation details. The VM uses Python
call frames and bytecode-step accounting; native execution uses C frames and
IR-operation accounting. Debugger integration, host-provided initial globals,
and Python-specific execution hooks remain VM capabilities. Floating-point
math-library results may differ in the final unit in the last place, as
described above. Unsupported native operations fail explicitly with
`NativeBackendUnsupported`; the native target never falls back to the VM.


## Structured concurrency boundary (Phase 55)

The language frontend and Python VM support task fn, scope, spawn, await, and cancel. The Native C11 backend deliberately does not accept task-bearing IR in Phase 55. It raises NativeBackendUnsupported with an explicit explanation before emitting C. This avoids representing a structured task program as an ordinary function call with different lifetime or failure semantics. Native scheduling and any future parallel execution require a separate runtime design and compatibility phase; no Native ABI change is made here.
