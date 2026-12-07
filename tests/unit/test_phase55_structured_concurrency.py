from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from rifai import Compiler, VirtualMachine
from rifai.bytecode import BytecodeSerializer, BytecodeVerifier, Instruction, Opcode
from rifai.bytecode.module import FORMAT_VERSION
from rifai.capabilities import CapabilityPolicy
from rifai.native.c_backend import NativeBackendUnsupported, NativeCompiler


def _compile(source: str):
    result = Compiler(optimize=False).compile(
        source,
        source_name="phase55-structured-concurrency.rif",
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None
    assert result.ir_module is not None
    return result


def test_spawn_await_returns_typed_result_and_roundtrips_current_bytecode_v11() -> None:
    compiled = _compile(
        """
task fn double(value: int) -> int {
    return value * 2;
}
scope {
    let handle: Task<int> = spawn double(21);
    print(await handle);
}
"""
    )

    assert compiled.module.format_version == FORMAT_VERSION
    task_function = next(item for item in compiled.module.functions if item.name == "double")
    assert task_function.is_task is True
    assert VirtualMachine().execute(compiled.module).output == ("42",)

    encoded = BytecodeSerializer.to_bytes(compiled.module)
    decoded = BytecodeSerializer.from_bytes(encoded)
    assert decoded == compiled.module
    assert next(item for item in decoded.functions if item.name == "double").is_task is True


def test_scheduler_runs_ready_tasks_in_deterministic_fifo_order() -> None:
    compiled = _compile(
        """
task fn first() -> int {
    print("first");
    return 1;
}
task fn second() -> int {
    print("second");
    return 2;
}
scope {
    let first_handle: Task<int> = spawn first();
    let second_handle: Task<int> = spawn second();
    print(await second_handle);
}
"""
    )

    assert VirtualMachine().execute(compiled.module).output == (
        "first",
        "second",
        "2",
    )


def test_nested_scope_await_does_not_run_parent_scope_tasks() -> None:
    compiled = _compile(
        """
task fn outer_work() -> void {
    print("outer");
}
task fn inner_work() -> int {
    print("inner");
    return 7;
}
scope {
    let outer: Task<void> = spawn outer_work();
    scope {
        let inner: Task<int> = spawn inner_work();
        print(await inner);
    }
    print("after-inner");
}
print("after-outer");
"""
    )

    assert VirtualMachine().execute(compiled.module).output == (
        "inner",
        "7",
        "after-inner",
        "outer",
        "after-outer",
    )


def test_scope_exit_joins_unawaited_children() -> None:
    compiled = _compile(
        """
task fn child() -> void {
    print("child");
}
scope {
    let handle: Task<void> = spawn child();
    print("parent");
}
print("after");
"""
    )

    assert VirtualMachine().execute(compiled.module).output == (
        "parent",
        "child",
        "after",
    )


def test_cancel_before_first_schedule_prevents_task_body_from_running() -> None:
    compiled = _compile(
        """
task fn child() -> void {
    print("must-not-run");
}
scope {
    let handle: Task<void> = spawn child();
    cancel handle;
}
print("done");
"""
    )

    assert VirtualMachine().execute(compiled.module).output == ("done",)


def test_task_failure_propagates_to_awaiting_parent() -> None:
    compiled = _compile(
        """
task fn fail() -> int {
    print("started");
    return 10 % 0;
}
scope {
    let handle: Task<int> = spawn fail();
    print(await handle);
}
"""
    )

    with pytest.raises(Exception) as error:
        VirtualMachine().execute(compiled.module)
    assert "Task" in str(error.value)
    assert "fail" in str(error.value)


def test_task_effects_require_host_capabilities_and_are_inherited(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("permitted", encoding="utf-8")
    compiled = _compile(
        """
task fn load(path: string) -> string !{FileRead} {
    return read_text(path);
}
scope {
    let handle: Task<string> = spawn load("secret.txt");
    print(await handle);
}
"""
    )

    with pytest.raises(Exception, match="FileRead"):
        VirtualMachine().execute(compiled.module)

    policy = CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileRead"}),
        file_read_root=tmp_path,
    )
    assert VirtualMachine(capabilities=policy).execute(compiled.module).output == (
        "permitted",
    )


def test_break_and_continue_close_task_scopes_they_leave() -> None:
    break_program = _compile(
        """
task fn child() -> void {
    print("joined-before-break");
}
while (true) {
    scope {
        let handle: Task<void> = spawn child();
        break;
    }
}
print("after-break");
"""
    )
    assert VirtualMachine().execute(break_program.module).output == (
        "joined-before-break",
        "after-break",
    )

    continue_program = _compile(
        """
task fn child(value: int) -> void {
    print(value);
}
let index: int = 0;
while (index < 2) {
    index = index + 1;
    scope {
        let handle: Task<void> = spawn child(index);
        continue;
    }
}
print("after-continue");
"""
    )
    assert VirtualMachine().execute(continue_program.module).output == (
        "1",
        "2",
        "after-continue",
    )


def test_return_unwinds_and_joins_function_owned_task_scopes() -> None:
    compiled = _compile(
        """
task fn child() -> void {
    print("joined-on-return");
}
fn parent() -> void {
    scope {
        let handle: Task<void> = spawn child();
        return;
    }
}
parent();
print("after-return");
"""
    )

    assert VirtualMachine().execute(compiled.module).output == (
        "joined-on-return",
        "after-return",
    )


def test_nested_tasks_respect_the_vm_task_depth_limit() -> None:
    compiled = _compile(
        """
task fn first(depth: int) -> void {
    if (depth > 0) {
        scope {
            let handle: Task<void> = spawn second(depth - 1);
            await handle;
        }
    }
}
task fn second(depth: int) -> void {
    if (depth > 0) {
        scope {
            let handle: Task<void> = spawn first(depth - 1);
            await handle;
        }
    }
}
scope {
    let root: Task<void> = spawn first(4);
    await root;
}
"""
    )

    with pytest.raises(Exception, match="Task nesting limit"):
        VirtualMachine(max_task_depth=1).execute(compiled.module)


def test_task_handles_cannot_escape_scope_or_cross_value_boundaries() -> None:
    invalid_sources = (
        """
task fn child() -> int { return 1; }
let handle: Task<int> = spawn child();
""",
        """
task fn child() -> int { return 1; }
scope {
    let handle: Task<int> = spawn child();
    let handles: Task<int>[] = [handle];
}
""",
        """
task fn child() -> int { return 1; }
scope {
    let handle: Task<int> = spawn child();
    let alias: Task<int> = handle;
}
""",
        """
task fn child() -> int { return 1; }
scope {
    let handle: Task<int> = spawn child();
    let callback: fn() -> int = fn() -> int { return await handle; };
}
""",
        """
task fn child() -> int { return 1; }
let result: int = child();
""",
    )
    for source in invalid_sources:
        result = Compiler(optimize=False).compile(
            source,
            source_name="invalid-task-ownership.rif",
        )
        assert not result.is_success
        assert result.diagnostics


def test_vm_rejects_forged_bytecode_that_stores_task_handles_globally() -> None:
    compiled = _compile(
        """
task fn child() -> void { }
scope {
    let handle: Task<void> = spawn child();
}
"""
    )
    main = replace(
        compiled.module.main,
        instructions=tuple(
            Instruction(Opcode.STORE_GLOBAL, "escaped")
            if item.opcode is Opcode.STORE_LOCAL
            else item
            for item in compiled.module.main.instructions
        ),
    )
    forged = replace(
        compiled.module,
        main=main,
        required_effects=("State",),
    )

    assert BytecodeVerifier().verify(forged).is_valid
    with pytest.raises(Exception, match="cannot escape their owning scope"):
        VirtualMachine().execute(forged)


def test_native_backend_rejects_non_scalar_task_programs_with_explicit_boundary() -> None:
    compiled = _compile(
        """
task fn child() -> int { return 1; }
scope {
    let handle: Task<int> = spawn child();
    print(await handle);
}
"""
    )

    with pytest.raises(NativeBackendUnsupported, match="float, bool, or void"):
        NativeCompiler().emit_c(compiled.ir_module)
