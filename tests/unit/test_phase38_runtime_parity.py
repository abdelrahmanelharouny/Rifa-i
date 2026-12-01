from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VMRuntimeError, VirtualMachine


pytestmark = pytest.mark.skipif(
    not any(shutil.which(name) for name in ("clang", "gcc", "cc")),
    reason="Clang/GCC C compiler is not installed",
)


def _assert_native_vm_source_location_parity(
    source: str,
    output: Path,
    *,
    runtime_options: dict[str, int],
) -> tuple[int, int]:
    compiled = Compiler(optimize=False).compile(
        source,
        source_name="phase38_runtime_parity.rif",
    )
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None and compiled.ir_module is not None

    with pytest.raises(VMRuntimeError) as vm_error:
        VirtualMachine(**runtime_options).execute(compiled.module)
    expected = (
        vm_error.value.diagnostic.line,
        vm_error.value.diagnostic.column,
    )

    built = NativeCompiler(**runtime_options).compile(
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
        cwd=output.parent,
    )
    assert completed.returncode == 70, completed.stdout
    match = re.search(
        r"Rifa'i native runtime error at line (\d+), column (\d+):",
        completed.stderr,
    )
    assert match is not None, completed.stderr
    actual = (int(match.group(1)), int(match.group(2)))
    assert actual == expected, (completed.stderr, vm_error.value.diagnostic)
    return actual


@pytest.mark.parametrize(
    ("source", "runtime_options"),
    [
        (
            'let message: string = "long";\nprint(message);\n',
            {"max_string_length": 3},
        ),
        (
            "print(256);\n",
            {"max_integer_bits": 8},
        ),
        (
            "let items: int[] = [1, 2, 3];\nprint(len(items));\n",
            {"max_array_items": 2},
        ),
        (
            'print("abc");\n',
            {"max_output_chars": 2},
        ),
    ],
)
def test_native_runtime_resource_traps_match_vm_source_coordinates(
    source: str,
    runtime_options: dict[str, int],
    tmp_path: Path,
):
    _assert_native_vm_source_location_parity(
        source,
        tmp_path / "resource-trap",
        runtime_options=runtime_options,
    )


def test_native_call_depth_trap_points_to_the_recursive_call_site(tmp_path: Path):
    source = """\
fn recurse(depth: int) -> int {
    if (depth == 0) {
        return 0;
    }
    return recurse(depth - 1);
}
print(recurse(8));
"""
    line, _ = _assert_native_vm_source_location_parity(
        source,
        tmp_path / "call-depth",
        runtime_options={"max_call_depth": 3},
    )
    assert line == 5
