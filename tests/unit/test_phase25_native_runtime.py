from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeBackendUnsupported, NativeCompiler, VirtualMachine


def _has_native_compiler() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


def _assert_native_vm_parity(
    source: str,
    output_path: Path,
    *,
    allow_file_io: bool = False,
    optimize: bool = False,
) -> tuple[str, ...]:
    compilation = Compiler(optimize=optimize).compile(
        source,
        source_name="phase25-native.rif",
    )
    assert compilation.is_success, compilation.diagnostics
    assert compilation.ir_module is not None

    vm = VirtualMachine(
        allow_file_io=allow_file_io,
        file_root=output_path.parent if allow_file_io else None,
    )
    expected = vm.execute(compilation.module).output

    native = NativeCompiler(
        allow_file_io=allow_file_io,
        file_root=output_path.parent if allow_file_io else None,
    )
    built = native.compile(compilation.ir_module, output_path, optimization=0)
    completed = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=output_path.parent,
    )
    assert completed.returncode == 0, completed.stderr
    actual = tuple(completed.stdout.splitlines())
    assert actual == expected
    return actual


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_big_integer_arithmetic_matches_vm_beyond_64_bits(tmp_path: Path):
    source = """\
let left: int = 12345678901234567890123456789012345678901234567890;
let right: int = 98765432109876543210987654321;
print(left + right);
print(left - right);
print(left * right);
print(left % right);
print(-left % right);
print(left % -right);
print(abs(-left));
print(min(left, right));
print(max(-left, right));
print(left / left);
print(left / (left * 2));
print(to_string(left));
"""
    output = _assert_native_vm_parity(source, tmp_path / "big-integers")
    assert len(output) == 12
    assert output[9:11] == ("1.0", "0.5")
    assert output[-1] == "12345678901234567890123456789012345678901234567890"


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
@pytest.mark.parametrize(
    ("left", "right"),
    [
        (12345678901234567890, 9876543210987654321),
        (-12345678901234567890, 9876543210987654321),
        (12345678901234567890, -9876543210987654321),
        (-12345678901234567890, -9876543210987654321),
        (2**250 + 17, 2**129 + 9),
        (-(2**250 + 17), 2**129 + 9),
        (2**250 + 17, -(2**129 + 9)),
    ],
)
def test_native_multi_limb_modulo_matches_python_semantics(
    left: int,
    right: int,
    tmp_path: Path,
):
    source = f"print({left} % {right});"
    _assert_native_vm_parity(source, tmp_path / "big-modulo")


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_arrays_preserve_reference_aliasing_and_collection_behavior(tmp_path: Path):
    source = """\
let values: int[] = [1, 2, 3];
let alias: int[] = values;
alias[1] = 9;
push(values, 4);
print(pop(alias));
print(len(values));
print(values[1]);
fn last(items: int[]) -> int {
    return items[len(items) - 1];
}
print(last(values));
let nested: int[][] = [[5], [6, 7]];
print(nested[1][0]);
"""
    output = _assert_native_vm_parity(source, tmp_path / "arrays")
    assert output == ("4", "3", "9", "3", "6")


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_structs_support_construction_fields_and_aliases(tmp_path: Path):
    source = """\
struct Counter {
    value: int,
    label: string,
}
let counter = Counter(3, "ticks");
let alias: Counter = counter;
alias.value = 42;
print(counter.value);
print(counter);
print(to_string(counter));
"""
    output = _assert_native_vm_parity(source, tmp_path / "structs")
    assert output == (
        "42",
        "Counter{value: 42, label: ticks}",
        "Counter{value: 42, label: ticks}",
    )


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_enums_payloads_matching_and_equality_match_vm(tmp_path: Path):
    source = """\
enum Result {
    Ok(int),
    Error(string),
    Empty,
}
enum Boxed {
    Items(int[]),
}
fn describe(result: Result) -> string {
    return match (result) {
        Result.Ok(number) => "ok=" + to_string(number),
        Result.Error(message) => "error=" + message,
        Result.Empty => "empty",
    };
}
let first = Result.Ok(42);
let second = Result.Ok(42);
print(first == second);
print(describe(first));
print(describe(Result.Error("offline")));
print(describe(Result.Empty));
let one = Boxed.Items([1, 2, 3]);
let two = Boxed.Items([1, 2, 3]);
print(one == two);
print(to_string(one));
"""
    output = _assert_native_vm_parity(source, tmp_path / "enums")
    assert output == (
        "true",
        "ok=42",
        "error=offline",
        "empty",
        "true",
        "Boxed.Items([1, 2, 3])",
    )


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_string_length_and_substring_are_unicode_aware(tmp_path: Path):
    source = """\
let text: string = "A🙂éZ";
print(len(text));
print(substring(text, 1, 3));
print(substring(text, 0, len(text)));
"""
    output = _assert_native_vm_parity(source, tmp_path / "unicode")
    assert output == ("4", "🙂é", "A🙂éZ")


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_file_io_requires_capability_and_stays_inside_root(tmp_path: Path):
    source = """\
let written: bool = write_text("notes/data.txt", "Rifa'i native");
print(written);
print(file_exists("notes/data.txt"));
print(read_text("notes/data.txt"));
"""
    project = tmp_path / "project"
    project.mkdir()
    (project / "notes").mkdir()
    compilation = Compiler(optimize=False).compile(source, source_name="file-io.rif")
    assert compilation.is_success and compilation.ir_module is not None
    with pytest.raises(NativeBackendUnsupported, match="FileWrite capability grant"):
        NativeCompiler().emit_c(compilation.ir_module)

    executable = project / "file-io"
    native = NativeCompiler(allow_file_io=True, file_root=project)
    built = native.compile(compilation.ir_module, executable, optimization=0)
    completed = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project,
    )
    assert completed.returncode == 0, completed.stderr

    vm = VirtualMachine(allow_file_io=True, file_root=project)
    expected = vm.execute(compilation.module).output
    assert tuple(completed.stdout.splitlines()) == expected
    assert (project / "notes" / "data.txt").read_text(encoding="utf-8") == "Rifa'i native"


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_file_io_rejects_parent_directory_traversal(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    source = 'print(read_text("../outside.txt"));'
    compilation = Compiler(optimize=False).compile(source)
    assert compilation.is_success and compilation.ir_module is not None
    executable = project / "escape"
    built = NativeCompiler(allow_file_io=True, file_root=project).compile(
        compilation.ir_module,
        executable,
        optimization=0,
    )
    completed = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project,
    )
    assert completed.returncode == 70
    assert "invalid or escaping path segment" in completed.stderr
