from __future__ import annotations

import pytest

from rifai import Compiler, VirtualMachine


@pytest.mark.parametrize("optimize", [False, True])
def test_array_for_in_loop_supports_continue_break_and_single_evaluation(optimize: bool):
    source = """
fn make_values() -> int[] {
    return [1, 2, 3, 4, 5];
}
let calls: int = 0;
fn values() -> int[] {
    calls = calls + 1;
    return make_values();
}
for (value in values()) {
    if (value == 2) {
        continue;
    }
    if (value == 5) {
        break;
    }
    print(value);
}
print(calls);
"""
    compiled = Compiler(optimize=optimize).compile(source, source_name="phase30-iterators.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    result = VirtualMachine().execute(compiled.module)
    assert result.output == ("1", "3", "4", "1")


def test_array_for_in_loop_supports_nested_and_nominal_element_types():
    source = """
struct Point { x: int, }
let points: Point[] = [Point(7), Point(9)];
for (point in points) {
    print(point.x);
}
let rows: int[][] = [[1, 2], [3, 4]];
for (row in rows) {
    print(row[1]);
}
"""
    compiled = Compiler().compile(source, source_name="phase30-typed-iterators.rif")
    assert compiled.is_success, compiled.diagnostics
    assert compiled.module is not None
    assert VirtualMachine().execute(compiled.module).output == ("7", "9", "2", "4")


@pytest.mark.parametrize(
    "source",
    [
        "for (item in 42) { print(item); }",
        "for (item in true) { print(item); }",
    ],
)
def test_for_in_rejects_non_iterable_values(source: str):
    compiled = Compiler().compile(source, source_name="phase30-invalid-iterator.rif")
    assert not compiled.is_success
    assert any("Indexing requires an array" in item.message for item in compiled.diagnostics)
