# Native Runtime Parity — Implementation Report

## Objective

Expand the initial scalar-only C11 target so that native execution supports
the core runtime value model and semantics used by the Rifa'i VM, without
changing bytecode v7 or the default VM workflows.

## Delivered in this phase

- Replaced the native signed-64-bit integer representation with bounded
  arbitrary-precision integers using base-2^32 limbs, supporting the VM's
  default one-million-bit integer limit.
- Added a tagged native runtime value representation for primitive values and
  references.
- Added reference-backed homogeneous arrays, including nested and nominal
  element types, indexing, mutation, length, push, and pop.
- Added mutable struct objects with typed field schemas and reference aliasing.
- Added unit and payload enums, recursive enum equality, payload extraction,
  and native lowering for pattern matching.
- Added Unicode-code-point-aware string length and substring.
- Added optional, root-confined file I/O for the standard text file built-ins.
- Added a packaged C runtime resource and CLI capability flag
  `--allow-file-io`.
- Preserved bytecode format v7 and the bytecode/VM compiler path.

## Runtime limits and compatibility

| Area | Native contract |
|---|---|
| Integers | Arbitrary precision, maximum 1,000,000 bits |
| Arrays | Maximum 1,000,000 items |
| Strings | Maximum 16 MiB per string; embedded NUL unsupported |
| Allocation | 256 MiB cumulative allocation cap; cleanup at process exit |
| Call depth | 1,024 frames |
| File I/O | Disabled by default; 1 MiB file limit; explicit root |
| File API | POSIX-based; root traversal and symlink escapes rejected |
| Floats | C `double`; final decimal rendering may differ from Python |

Unlike the VM, the current native runtime does not use managed-heap collection
and does not expose configurable instruction, stack, output, or integer-bit
budgets. These are explicit target differences, not silent fallbacks.

## Validation

The phase test suite compares native output with the reference VM for
large-integer arithmetic and modulo signs, nested arrays and alias mutation,
struct field mutation, enum payloads and matching, aggregate formatting,
Unicode substring/length, and capability-gated file I/O. File path traversal
is tested as a runtime failure.

The build continues to use the existing C11 compilation path and runs the
same repository CI suite. Bytecode v7 serialization, verification, and
execution remain unchanged.
