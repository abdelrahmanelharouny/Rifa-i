from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, NativeCompiler, VirtualMachine


def _has_native_compiler() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


def _compile(source: str):
    result = Compiler(optimize=False).compile(source, source_name="phase26-native.rif")
    assert result.is_success, result.diagnostics
    assert result.ir_module is not None
    return result


def _run_native(
    source: str,
    output: Path,
    *,
    native_options: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    compilation = _compile(source)
    built = NativeCompiler(**(native_options or {})).compile(
        compilation.ir_module,
        output,
        optimization=0,
    )
    return subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=output.parent,
    )


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_float_formatting_matches_python_shortest_roundtrip(tmp_path: Path):
    source = """\
let values: float[] = [
    1.0,
    0.0001,
    0.00001,
    1000000000000000.0,
    10000000000000000.0,
    -0.0,
    0.1 + 0.2,
    1.0 / 10.0,
    sqrt(2.0),
    1.2345678901234567
];
print(values);
print(1 / 10);
print(to_string(0.1 + 0.2));
"""
    compiled = _compile(source)
    expected = VirtualMachine().execute(compiled.module).output
    result = _run_native(source, tmp_path / "float-parity")
    assert result.returncode == 0, result.stderr
    assert tuple(result.stdout.splitlines()) == expected
    assert expected[0] == (
        "[1.0, 0.0001, 1e-05, 1000000000000000.0, 1e+16, -0.0, "
        "0.30000000000000004, 0.1, 1.4142135623730951, 1.2345678901234567]"
    )


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_mark_sweep_reclaims_unreachable_arrays_during_loops(tmp_path: Path):
    values = ", ".join(str(index) for index in range(1, 81))
    source = f"""\
let scratch: int[] = [];
let index: int = 0;
while (index < 500) {{
    scratch = [{values}];
    index = index + 1;
}}
print(index);
print(len(scratch));
"""
    result = _run_native(
        source,
        tmp_path / "gc-arrays",
        native_options={"max_alloc_bytes": 32 * 1024, "gc_threshold": 1},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["500", "80"]


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_mark_sweep_reclaims_dead_ssa_values_in_straight_line_code(tmp_path: Path):
    values = ", ".join(str(index) for index in range(1, 81))
    assignments = "\n".join(
        f"scratch = [{values}];"
        for _ in range(24)
    )
    source = (
        "let scratch: int[] = [];\n"
        + assignments
        + "\nprint(len(scratch));\n"
    )
    result = _run_native(
        source,
        tmp_path / "gc-straight-line",
        native_options={"max_alloc_bytes": 32 * 1024, "gc_threshold": 1},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["80"]


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_mark_sweep_handles_unreachable_reference_cycles(tmp_path: Path):
    source = """\
struct Node {
    children: Node[],
}
let current: Node = Node([]);
let index: int = 0;
while (index < 500) {
    current = Node([]);
    push(current.children, current);
    index = index + 1;
}
print(len(current.children));
"""
    result = _run_native(
        source,
        tmp_path / "gc-cycles",
        native_options={"max_alloc_bytes": 32 * 1024, "gc_threshold": 1},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["1"]


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_gc_preserves_caller_values_across_callee_collections(tmp_path: Path):
    values = ", ".join(str(index) for index in range(1, 41))
    source = f"""
fn churn(kept: int[]) -> int[] {{
    let scratch: int[] = [];
    let index: int = 0;
    while (index < 300) {{
        scratch = [{values}];
        index = index + 1;
    }}
    return kept;
}}
let retained: int[] = [7, 8, 9];
let result: int[] = churn(retained);
print(len(retained));
print(result[1]);
"""
    result = _run_native(
        source,
        tmp_path / "gc-call-frames",
        native_options={"max_alloc_bytes": 32 * 1024, "gc_threshold": 1},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["3", "8"]


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_gc_can_be_disabled_but_allocation_limit_still_applies(tmp_path: Path):
    values = ", ".join(str(index) for index in range(1, 81))
    source = f"""\
let scratch: int[] = [];
let index: int = 0;
while (index < 500) {{
    scratch = [{values}];
    index = index + 1;
}}
print(index);
"""
    result = _run_native(
        source,
        tmp_path / "gc-disabled",
        native_options={
            "max_alloc_bytes": 32 * 1024,
            "gc_threshold": 1,
            "gc_enabled": False,
        },
    )
    assert result.returncode == 70
    assert "native live allocation limit exceeded" in result.stderr


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
@pytest.mark.parametrize(
    ("source", "options", "message"),
    [
        ('print("ab🙂");', {"max_string_length": 2}, "string length limit"),
        ("print(256);", {"max_integer_bits": 8}, "integer bit limit"),
        ("let values: int[] = [1, 2, 3]; print(len(values));", {"max_array_items": 2}, "array item limit"),
        ('print("abcd");', {"max_output_chars": 3}, "captured output limit"),
        ('print(1);', {"max_steps": 1}, "instruction budget (1) exceeded"),
        ("print(1 + 2);", {"max_stack_depth": 1}, "native frame-slot stack budget exceeded"),
    ],
)
def test_native_execution_budgets_are_enforced(
    source: str,
    options: dict,
    message: str,
    tmp_path: Path,
):
    result = _run_native(source, tmp_path / "limited", native_options=options)
    assert result.returncode == 70
    assert message in result.stderr


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_call_depth_is_configurable(tmp_path: Path):
    source = """\
fn recurse(depth: int) -> int {
    if (depth == 0) { return 0; }
    return recurse(depth - 1) + 1;
}
print(recurse(20));
"""
    result = _run_native(
        source,
        tmp_path / "call-depth",
        native_options={"max_call_depth": 4},
    )
    assert result.returncode == 70
    assert "function call-depth limit exceeded" in result.stderr


@pytest.mark.skipif(not _has_native_compiler(), reason="Clang/GCC C compiler is not installed")
def test_native_file_size_limit_is_configurable(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "input.txt").write_text("five!", encoding="utf-8")
    source = 'print(read_text("input.txt"));'
    compilation = _compile(source)
    executable = project / "file-limit"
    built = NativeCompiler(
        allow_file_io=True,
        file_root=project,
        max_file_bytes=4,
    ).compile(compilation.ir_module, executable, optimization=0)
    result = subprocess.run(
        [str(built.executable_path)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=project,
    )
    assert result.returncode == 70
    assert "configured read limit" in result.stderr


def test_native_runtime_limits_validate_positive_exact_integers():
    for name in (
        "max_steps",
        "max_stack_depth",
        "max_call_depth",
        "max_string_length",
        "max_output_chars",
        "max_integer_bits",
        "max_array_items",
        "max_file_bytes",
        "max_alloc_bytes",
        "gc_threshold",
    ):
        with pytest.raises(ValueError, match=name):
            NativeCompiler(**{name: 0})
        with pytest.raises(ValueError, match=name):
            NativeCompiler(**{name: True})

    with pytest.raises(ValueError, match="gc_enabled"):
        NativeCompiler(gc_enabled=1)
