from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler
from rifai.native import NativeBackendError, NativeCompiler


def _native_compiler_available() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


def _build(source: str, output: Path, *, optimize: bool = True):
    compiled = Compiler(optimize=optimize).compile(source, source_name="native-test.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.ir_module is not None
    return NativeCompiler().compile(compiled.ir_module, output)


@pytest.mark.skipif(not _native_compiler_available(), reason="Clang/GCC C compiler is not installed")
def test_native_backend_compiles_functions_globals_loops_and_branches(tmp_path: Path):
    source = (
        "let seed: int = 20;\n"
        "fn add_seed(value: int) -> int {\n"
        "    if (value > 0) { return seed + value; }\n"
        "    return seed;\n"
        "}\n"
        "let total: int = 0;\n"
        "let index: int = 0;\n"
        "while (index < 5) {\n"
        "    total = total + index;\n"
        "    index = index + 1;\n"
        "}\n"
        "print(add_seed(total + 12));\n"
    )
    executable = tmp_path / "native-program"
    built = _build(source, executable)
    assert built.executable_path == executable
    assert built.compiler_version != "unknown"
    assert built.source_bytes > 1000

    result = subprocess.run(
        [str(executable)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["42"]


@pytest.mark.skipif(not _native_compiler_available(), reason="Clang/GCC C compiler is not installed")
def test_native_backend_supports_recursion_short_circuit_and_strings(tmp_path: Path):
    source = (
        "fn sum(value: int) -> int {\n"
        "    if (value <= 0) { return 0; }\n"
        "    return value + sum(value - 1);\n"
        "}\n"
        "let prefix: string = \"Rifa\";\n"
        "let suffix: string = \"'i\";\n"
        "let complete: string = prefix + suffix;\n"
        "let enabled: bool = true and (sum(5) == 15);\n"
        "print(complete);\n"
        "print(enabled);\n"
        "print(sum(5));\n"
        "print(abs(-3));\n"
        "print(min(4, 2));\n"
        "print(max(4, 2));\n"
        "print(round(2.5));\n"
        "print(to_int(-2.8));\n"
        "print(to_float(3));\n"
        "print(sqrt(9));\n"
        "print(contains(complete, \"fa'i\"));\n"
        "print(starts_with(complete, \"Ri\"));\n"
        "print(ends_with(complete, \"'i\"));\n"
        "print(to_string(3.5));\n"
    )
    executable = tmp_path / "native-recursive"
    _build(source, executable)
    result = subprocess.run(
        [str(executable)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["Rifa'i", "true", "15", "3", "2", "4", "2", "-2", "3.0", "3.0", "true", "true", "true", "3.5"]


@pytest.mark.skipif(not _native_compiler_available(), reason="Clang/GCC C compiler is not installed")
def test_native_backend_emits_c_source_and_supports_big_integers(tmp_path: Path):
    source = (
        "let maximum: int = 9223372036854775807;\n"
        "print(maximum + 1);\n"
    )
    compiled = Compiler(optimize=False).compile(source)
    assert compiled.is_success and compiled.ir_module is not None
    executable = tmp_path / "overflow"
    c_source = tmp_path / "overflow.c"
    NativeCompiler().compile(
        compiled.ir_module,
        executable,
        optimization=0,
        emit_c_path=c_source,
    )
    assert c_source.is_file()
    assert "rif_i_add" in c_source.read_text(encoding="utf-8")

    result = subprocess.run(
        [str(executable)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["9223372036854775808"]


@pytest.mark.skipif(not _native_compiler_available(), reason="Clang/GCC C compiler is not installed")
def test_native_backend_compiles_array_operations(tmp_path: Path):
    source = """\\
let values: int[] = [1, 2, 3];
let alias: int[] = values;
alias[1] = 9;
push(values, 4);
print(pop(alias));
print(len(values));
print(values[1]);
"""
    executable = tmp_path / "native-array"
    _build(source, executable)
    result = subprocess.run(
        [str(executable)], check=False, capture_output=True, text=True, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["4", "3", "9"]


def test_native_backend_reports_missing_compiler():
    with pytest.raises(NativeBackendError, match="not found"):
        NativeCompiler._resolve_compiler("rifai-nonexistent-c-compiler")


@pytest.mark.skipif(not _native_compiler_available(), reason="Clang/GCC C compiler is not installed")
def test_native_modulo_matches_rifai_negative_operand_semantics(tmp_path: Path):
    source = (
        "print(-7 % 4);\n"
        "print(7 % -4);\n"
        "print(-7 % -4);\n"
    )
    executable = tmp_path / "native-modulo"
    _build(source, executable)
    result = subprocess.run(
        [str(executable)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["1", "-1", "-3"]
