from __future__ import annotations

from rifai import Compiler, VirtualMachine
from rifai.vm.heap import ManagedHeap
from rifai.vm.runtime import ArrayValue, StructValue


def test_vm_primitive_stack_values_bypass_managed_heap_tracking(monkeypatch) -> None:
    tracked: list[object] = []
    original = ManagedHeap.track

    def record(self, value, roots):
        tracked.append(value)
        return original(self, value, roots)

    monkeypatch.setattr(ManagedHeap, "track", record)
    compiled = Compiler().compile(
        "let index: int = 0;\n"
        "while (index < 100) { index = index + 1; }\n"
        "print(index);\n"
    )
    assert compiled.is_success and compiled.module is not None
    result = VirtualMachine().execute(compiled.module)
    assert result.output == ("100",)
    assert tracked == []


def test_vm_heap_fast_path_tracks_unique_compound_objects(monkeypatch) -> None:
    tracked: list[object] = []
    original = ManagedHeap.track

    def record(self, value, roots):
        tracked.append(value)
        return original(self, value, roots)

    monkeypatch.setattr(ManagedHeap, "track", record)
    compiled = Compiler().compile(
        "struct Point { x: int }\n"
        "let values: int[] = [1, 2];\n"
        "let point: Point = Point(3);\n"
        "print(values[0] + point.x);\n"
    )
    assert compiled.is_success and compiled.module is not None
    result = VirtualMachine().execute(compiled.module)
    assert result.output == ("4",)
    assert len(tracked) > 2  # Existing references are pushed more than once.
    assert all(isinstance(value, (ArrayValue, StructValue)) for value in tracked)
    assert len({id(value) for value in tracked}) == 2
    assert result.heap_statistics is not None
    assert result.heap_statistics.allocations == 2


def test_heap_disabled_path_preserves_output_and_unique_allocation_accounting() -> None:
    source = (
        "let values: int[] = [];\n"
        "push(values, 10);\n"
        "push(values, 20);\n"
        "print(len(values));\n"
    )
    compiled = Compiler().compile(source)
    assert compiled.is_success and compiled.module is not None
    enabled = VirtualMachine(gc_enabled=True).execute(compiled.module)
    disabled = VirtualMachine(gc_enabled=False).execute(compiled.module)
    assert enabled.output == disabled.output == ("2",)
    assert enabled.heap_statistics is not None
    assert disabled.heap_statistics is not None
    assert enabled.heap_statistics.allocations == disabled.heap_statistics.allocations == 1
    assert disabled.heap_statistics.collections == 0
