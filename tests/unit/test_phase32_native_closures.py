from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine


def _has_native_compiler() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            """
fn increment(value: int) -> int { return value + 1; }
fn apply(operation: fn(int)->int!{}, value: int) -> int {
    return operation(value);
}
let callback: fn(int)->int!{} = increment;
print(apply(callback, 41));
""",
            ("42",),
        ),
        (
            """
fn make_composer(seed: int) -> fn(int)->fn(int)->int {
    return fn(first: int) -> fn(int)->int {
        return fn(second: int) -> int {
            return seed + first + second;
        };
    };
}
let compose = make_composer(10);
let with_twenty = compose(20);
print(with_twenty(12));
""",
            ("42",),
        ),
        (
            """
fn make_reader() -> fn()->int {
    let values: int[] = [1];
    let reader = fn() -> int { return values[0]; };
    values[0] = 42;
    return reader;
}
let read_value = make_reader();
print(read_value());
""",
            ("42",),
        ),
        (
            """
fn make_reader<T>(value: T) -> fn()->T {
    return fn() -> T { return value; };
}
let read_int = make_reader<int>(42);
let read_string = make_reader<string>("Rifa'i");
print(read_int());
print(read_string());
""",
            ("42", "Rifa'i"),
        ),
    ],
)
def test_native_closure_execution_matches_vm(tmp_path: Path, source: str, expected: tuple[str, ...]):
    compiled = Compiler(optimize=False).compile(source, source_name="phase32-native.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.ir_module is not None
    assert compiled.module is not None

    vm_output = VirtualMachine().execute(compiled.module).output
    assert vm_output == expected

    output = tmp_path / "phase32-native-closure"
    built = NativeCompiler(gc_threshold=1).compile(
        compiled.ir_module,
        output,
        optimization=0,
    )
    completed = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    assert tuple(completed.stdout.splitlines()) == vm_output
