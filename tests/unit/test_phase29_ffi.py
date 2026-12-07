from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil

import pytest

from rifai import Compiler
from rifai.native import NativeBackendUnsupported, NativeFFICompiler


class _ValueUnion(ctypes.Union):
    _fields_ = [
        ("integer", ctypes.c_int64),
        ("floating", ctypes.c_double),
        ("boolean", ctypes.c_bool),
        ("string", ctypes.c_void_p),
    ]


class _Value(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_int32), ("as_", _ValueUnion)]


def _has_native_compiler() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


def _build(source: str, tmp_path):
    compilation = Compiler().compile(source, source_name="ffi-test.rif")
    assert compilation.is_success, compilation.diagnostics
    assert compilation.ir_module is not None
    library_name = "rifai_ffi.dll" if os.name == "nt" else "librifai_ffi.so"
    result = NativeFFICompiler().compile_shared_library(
        compilation.ir_module, tmp_path / library_name
    )
    # A MinGW DLL may depend on runtime DLLs located beside gcc.exe.
    # Add that toolchain directory only while Windows loads the shared module.
    dll_directory = None
    if os.name == "nt" and hasattr(os, "add_dll_directory"):
        configured = os.environ.get("CC")
        compiler_name = configured.split()[0] if configured and configured.split() else "gcc"
        compiler_path = shutil.which(compiler_name)
        if compiler_path is not None:
            dll_directory = os.add_dll_directory(
                str(Path(compiler_path).resolve().parent)
            )
    try:
        library = ctypes.CDLL(str(result.library_path))
    finally:
        if dll_directory is not None:
            dll_directory.close()
    return result, library


def _call(library, name: str, args: list[_Value]):
    function = getattr(library, NativeFFICompiler._symbol(name))
    function.argtypes = [
        ctypes.POINTER(_Value),
        ctypes.c_size_t,
        ctypes.POINTER(_Value),
    ]
    function.restype = ctypes.c_int32
    array_type = _Value * len(args)
    array = array_type(*args) if args else None
    output = _Value()
    status = function(array, len(args), ctypes.byref(output))
    return status, output


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_ffi_exports_primitive_functions_and_checked_integer_results(tmp_path):
    source = """
fn add(left: int, right: int) -> int { return left + right; }
fn positive(value: int) -> bool { return value > 0; }
fn greeting(name: string) -> string { return "Hello, " + name; }
fn too_big() -> int { return 9223372036854775808; }
fn divide(value: int) -> int { return 10 % value; }
"""
    result, library = _build(source, tmp_path)
    assert result.exported_functions == ("add", "positive", "greeting", "too_big", "divide")
    assert result.header_path.is_file()
    assert library.rifai_ffi_abi_version() == 1

    left, right = _Value(), _Value()
    left.kind, left.as_.integer = 1, 19
    right.kind, right.as_.integer = 1, 23
    status, output = _call(library, "add", [left, right])
    assert status == 0
    assert output.kind == 1 and output.as_.integer == 42

    flag = _Value()
    flag.kind, flag.as_.integer = 1, 7
    status, output = _call(library, "positive", [flag])
    assert status == 0 and output.kind == 3 and output.as_.boolean is True

    greeting_arg = _Value()
    greeting_arg.kind = 4
    greeting_arg.as_.string = ctypes.cast(ctypes.c_char_p(b"Rifa'i"), ctypes.c_void_p).value
    status, output = _call(library, "greeting", [greeting_arg])
    assert status == 0 and output.kind == 4
    assert ctypes.string_at(output.as_.string) == b"Hello, Rifa'i"
    library.rifai_string_free.argtypes = [ctypes.c_void_p]
    library.rifai_string_free(output.as_.string)

    status, output = _call(library, "too_big", [])
    assert status == 4  # RIFAI_E_RANGE

    # The exported ABI serializes access to the process-global native Runtime
    # State. Exercise the same entry point from independent host threads.
    from concurrent.futures import ThreadPoolExecutor

    concurrent_add = getattr(library, NativeFFICompiler._symbol("add"))
    concurrent_add.argtypes = [
        ctypes.POINTER(_Value),
        ctypes.c_size_t,
        ctypes.POINTER(_Value),
    ]
    concurrent_add.restype = ctypes.c_int32

    def add_from_host_thread(value: int) -> int:
        first, second = _Value(), _Value()
        first.kind, first.as_.integer = 1, value
        second.kind, second.as_.integer = 1, 100
        array_type = _Value * 2
        arguments = array_type(first, second)
        output_value = _Value()
        status_code = concurrent_add(arguments, 2, ctypes.byref(output_value))
        assert status_code == 0
        return output_value.as_.integer

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(add_from_host_thread, range(64)))
    assert results == [value + 100 for value in range(64)]

    zero = _Value()
    zero.kind, zero.as_.integer = 1, 0
    status, output = _call(library, "divide", [zero])
    assert status == 5  # RIFAI_E_RUNTIME: the host process remains alive.


def test_native_ffi_rejects_global_state_and_aggregate_signatures():
    stateful = Compiler().compile(
        "let count: int = 0; fn next() -> int { count = count + 1; return count; }"
    )
    assert stateful.is_success and stateful.ir_module is not None
    with pytest.raises(NativeBackendUnsupported, match="stateless functions"):
        NativeFFICompiler().header_text(stateful.ir_module)

    aggregate = Compiler().compile(
        "struct Point { x: int, y: int, } fn get_x(point: Point) -> int { return point.x; }"
    )
    assert aggregate.is_success and aggregate.ir_module is not None
    with pytest.raises(NativeBackendUnsupported, match="parameter type"):
        NativeFFICompiler().header_text(aggregate.ir_module)


def test_native_ffi_header_uses_stable_ascii_symbols():
    compilation = Compiler().compile("fn sum(value: int) -> int { return value; }")
    assert compilation.is_success and compilation.ir_module is not None
    header = NativeFFICompiler().header_text(compilation.ir_module)
    assert "rifai_call_73756d" in header
    assert "RIFAI_E_RUNTIME" in header


def test_rifai_can_bind_a_typed_function_to_an_external_c_symbol(tmp_path):
    import subprocess

    from rifai.native import NativeInteropCompiler

    compilation = Compiler().compile(
        "fn host_abs(value: int) -> int { return value; } "
        "print(host_abs(-42));",
        source_name="c-interop.rif",
    )
    assert compilation.is_success and compilation.ir_module is not None
    source = NativeInteropCompiler({"host_abs": "host_abs_impl"}).emit_c(
        compilation.ir_module
    )
    generated = tmp_path / "program.c"
    helper = tmp_path / "host.c"
    executable = tmp_path / ("program.exe" if os.name == "nt" else "program")
    generated.write_text(source, encoding="utf-8")
    helper.write_text(
        "#include <stdint.h>\n"
        "int64_t host_abs_impl(int64_t value) { return value < 0 ? -value : value; }\n",
        encoding="utf-8",
    )
    configured = os.environ.get("CC")
    compiler = (
        shutil.which(configured.split()[0])
        if configured and configured.split()
        else None
    )
    if compiler is None:
        compiler = next(
            (shutil.which(name) for name in ("clang", "gcc", "cc") if shutil.which(name)),
            None,
        )
    if compiler is None:
        pytest.skip("Clang/GCC C compiler is not installed")
    built = subprocess.run(
        [
            compiler, "-std=c11", "-O0", str(generated), str(helper),
            *(["-lm"] if os.name != "nt" else []),
            "-o", str(executable),
        ],
        check=False, capture_output=True, text=True, encoding="utf-8",
    )
    assert built.returncode == 0, built.stderr
    completed = subprocess.run(
        [str(executable)], check=False, capture_output=True, text=True, encoding="utf-8"
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["42"]
