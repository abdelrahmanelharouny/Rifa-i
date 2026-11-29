# Phase 29 — Native Interoperability & FFI

## Status

Implemented as an opt-in native interoperability layer. The ordinary parser,
semantic analyzer, bytecode v7 format, VM, and default native executable path
remain unchanged.

## C calling Rifa'i

    from rifai import Compiler, NativeFFICompiler

    compiled = Compiler().compile("""
    fn add(left: int, right: int) -> int {
        return left + right;
    }
    fn greeting(name: string) -> string {
        return "Hello, " + name;
    }
    """)
    if not compiled.is_success or compiled.ir_module is None:
        raise RuntimeError(compiled.diagnostics)

    built = NativeFFICompiler().compile_shared_library(
        compiled.ir_module,
        "build/librifai.so",
    )
    print(built.header_path)

The build emits a platform shared library and a matching C header. Each
Rifa'i function gets a deterministic ASCII export symbol. C callers pass a
tagged rifai_value argument array and receive a tagged result plus a status
code. ABI version 1 supports int, float, bool, string, and void returns.

Example C call:

    #include "librifai.h"

    int main(void) {
        rifai_value args[2] = {0};
        rifai_value result = {0};
        args[0].kind = RIFAI_VALUE_INT;
        args[0].as.integer = 19;
        args[1].kind = RIFAI_VALUE_INT;
        args[1].as.integer = 23;

        int32_t status = rifai_call_616464(args, 2, &result); /* Rifa'i add */
        if (status != RIFAI_OK) return (int)status;
        return result.kind == RIFAI_VALUE_INT && result.as.integer == 42 ? 0 : 1;
    }

The actual symbol is derived from the UTF-8 bytes of the Rifa'i function name;
the generated header contains the exact declaration and symbol.

## Rifa'i calling C

    from rifai import Compiler, NativeInteropCompiler

    compiled = Compiler().compile("""
    fn host_abs(value: int) -> int {
        return value; // replaced by the explicitly bound C implementation
    }
    print(host_abs(-42));
    """)
    assert compiled.is_success and compiled.ir_module is not None

    backend = NativeInteropCompiler({"host_abs": "host_abs_impl"})
    c_source = backend.emit_c(compiled.ir_module)
    open("program.c", "w", encoding="utf-8").write(c_source)

Compile the emitted C source together with the C implementation and the
platform math library, for example:

    cc -std=c11 -O2 program.c host.c -lm -o program

A Rifa'i declaration supplies the signature checked by the regular compiler.
The explicit mapping selects the external C symbol. The implementation
supports primitive arguments and results: int maps to checked int64_t,
float to double, bool to C bool, and string to const char *. The mapping
must reference a function present in the compiled Rifa'i module; unknown
names and invalid C identifiers are rejected.

## ABI and ownership rules

- Rifa'i int is arbitrary precision. The C ABI deliberately uses signed
  64-bit integers. Incoming values are always representable; an outgoing
  Rifa'i integer outside the int64_t range returns RIFAI_E_RANGE.
- Input strings passed from C are borrowed, NUL-terminated UTF-8 pointers and
  must remain valid for the duration of the call.
- Strings returned to C are copied into caller-owned memory. Release them with
  rifai_string_free; do not use the Rifa'i runtime's internal allocator.
- When Rifa'i calls C, string arguments are borrowed for the call. A C string
  returned to Rifa'i must remain valid for every later use; use static storage
  or another lifetime that outlives the Rifa'i operation.
- Aggregate types, arrays, structs, enums, generic runtime values, and pointer
  types are intentionally not part of ABI version 1.
- Exported C-callable Rifa'i functions must be stateless: module-global reads
  and writes are rejected because the generated shared library does not run
  the program's main initializer.
- Runtime traps during a C-to-Rifa'i call are caught and reported as
  RIFAI_E_RUNTIME; they do not call exit on the embedding process.
- The native runtime and FFI call state are process-global. Calls into one
  generated library must be serialized; concurrent calls from multiple host
  threads are not supported in ABI v1.

## Security and compatibility boundaries

C bindings are explicit; arbitrary source identifiers are never interpolated
as C symbols. External symbol names must be ASCII C identifiers and cannot be
main. C compilation continues to use argument-vector process invocation,
bounded compile time, and the native backend's verified IR input. The FFI does
not enable file I/O implicitly.

The FFI is opt-in and does not change bytecode v7, serialized modules, the VM,
or ordinary rifai native output. ABI version 1 is intentionally small so
that ownership and numeric conversion are explicit before aggregate or
zero-copy interop is considered.

## Tests

    python -m pytest tests/unit/test_phase29_ffi.py -q
    python -m pytest -q

Coverage includes shared-library generation, C-to-Rifa'i calls, Rifa'i-to-C
bindings, integer overflow, invalid aggregate signatures, runtime trap
containment, deterministic symbols, and string ownership.
