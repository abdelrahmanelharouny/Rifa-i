from __future__ import annotations

from dataclasses import replace

import pytest

from rifai import Compiler, VirtualMachine
from rifai.bytecode import BytecodeSerializer
from rifai.bytecode.module import FORMAT_VERSION
from rifai.ir import BytecodeToIR, IRToBytecode, IRVerifier


def _compile(source: str):
    result = Compiler(optimize=False).compile(source, source_name="phase32.rif")
    assert result.is_success, result.diagnostics
    assert result.module is not None
    return result


def test_named_functions_are_first_class_values_and_indirect_calls_work():
    source = """
fn increment(value: int) -> int {
    return value + 1;
}

fn apply(operation: fn(int)->int!{}, value: int) -> int {
    return operation(value);
}

let callback: fn(int)->int!{} = increment;
print(callback(41));
print(apply(increment, 20));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42", "21")


def test_lambda_closure_captures_primitive_values_at_creation_time():
    source = """
fn make_adder(seed: int) -> fn(int)->int {
    let base: int = seed;
    let add = fn(value: int) -> int {
        return base + value;
    };
    base = 100;
    return add;
}

let add_seven = make_adder(7);
print(add_seven(3));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("10",)


def test_nested_closures_forward_captures_through_enclosing_environments():
    source = """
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
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_closure_captures_keep_shared_array_references():
    source = """
fn make_reader() -> fn()->int {
    let values: int[] = [1];
    let reader = fn() -> int {
        return values[0];
    };
    values[0] = 42;
    return reader;
}

let read_value = make_reader();
print(read_value());
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_nested_closure_can_capture_and_call_an_outer_callable():
    source = """
fn make_dispatcher(operation: fn(int)->int) -> fn(int)->int {
    return fn(value: int) -> int {
        return operation(value);
    };
}

fn triple(value: int) -> int {
    return value * 3;
}

let dispatch = make_dispatcher(triple);
print(dispatch(14));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_captured_variables_cannot_be_reassigned_inside_a_closure():
    source = """
fn make_bad() -> fn()->int {
    let value: int = 1;
    return fn() -> int {
        value = 2;
        return value;
    };
}
"""
    result = Compiler().compile(source, source_name="captured-assignment.rif")
    assert not result.is_success
    assert any(
        "value snapshot and cannot be reassigned" in item.message
        for item in result.diagnostics
    )


def test_function_value_signature_mismatches_are_diagnostics():
    source = """
let invalid: fn(int)->int = fn(flag: bool) -> int {
    return 1;
};
"""
    result = Compiler().compile(source, source_name="function-type-mismatch.rif")
    assert not result.is_success
    assert any("Cannot initialize variable" in item.message for item in result.diagnostics)


def test_bytecode_v9_round_trip_preserves_closure_metadata_and_execution():
    source = """
fn make(value: int) -> fn()->int {
    return fn() -> int {
        return value;
    };
}
let get_value = make(42);
print(get_value());
"""
    compiled = _compile(source)
    encoded = BytecodeSerializer.to_bytes(compiled.module)
    decoded = BytecodeSerializer.from_bytes(encoded)
    assert decoded == compiled.module
    assert decoded.format_version == FORMAT_VERSION
    assert any(function.capture_types for function in decoded.functions)
    assert VirtualMachine().execute(decoded).output == ("42",)


def test_closure_opcodes_are_rejected_by_older_bytecode_versions():
    source = """
fn make(value: int) -> fn()->int {
    return fn() -> int { return value; };
}
let callback = make(42);
print(callback());
"""
    compiled = _compile(source)
    legacy = compiled.module.__class__(
        constants=compiled.module.constants,
        main=compiled.module.main,
        source_name=compiled.module.source_name,
        format_version=7,
        functions=tuple(
            replace(function, effects=()) for function in compiled.module.functions
        ),
        debug_info=None,
        required_effects=(),
    )
    from rifai.bytecode import BytecodeVerifier

    result = BytecodeVerifier().verify(legacy)
    assert not result.is_valid
    assert any("requires bytecode version 8" in item.message for item in result.diagnostics)



def test_inner_closure_captures_parent_local_snapshot_without_freezing_parent_binding():
    source = """
fn make_reader(seed: int) -> fn()->int {
    let value: int = seed;
    let read = fn() -> int {
        return value;
    };
    value = 99;
    return read;
}
let read = make_reader(7);
print(read());
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("7",)


def test_generic_function_specializations_get_distinct_lambda_targets():
    source = """
fn make_reader<T>(value: T) -> fn()->T {
    return fn() -> T {
        return value;
    };
}
let read_int = make_reader<int>(42);
let read_string = make_reader<string>("Rifa'i");
print(read_int());
print(read_string());
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42", "Rifa'i")


def test_generic_function_can_infer_types_from_function_values():
    source = """
fn apply<T>(operation: fn(T)->T!{}, value: T) -> T {
    let invoke = fn(item: T) -> T {
        return operation(item);
    };
    return invoke(value);
}
fn increment(value: int) -> int {
    return value + 1;
}
print(apply(increment, 41));
"""
    compiled = _compile(source)
    assert VirtualMachine().execute(compiled.module).output == ("42",)



def test_bytecode_v9_closures_round_trip_through_ir():
    source = """
fn make(seed: int) -> fn(int)->int {
    return fn(value: int) -> int {
        return seed + value;
    };
}
let add = make(40);
print(add(2));
"""
    compiled = _compile(source)
    lifted = BytecodeToIR().build(compiled.module)
    assert IRVerifier().verify(lifted).is_valid

    rebuilt = IRToBytecode().lower(lifted)
    assert rebuilt.format_version == FORMAT_VERSION
    assert any(function.capture_types for function in rebuilt.functions)
    assert VirtualMachine().execute(rebuilt).output == ("42",)


def test_optimized_compilation_preserves_closure_capture_and_indirect_calls():
    source = """
fn make(seed: int) -> fn(int)->int {
    return fn(value: int) -> int {
        return seed + value;
    };
}
let add = make(40);
print(add(2));
"""
    result = Compiler().compile(source, source_name="phase32-optimized.rif")
    assert result.is_success, result.diagnostics
    assert result.module is not None
    assert VirtualMachine().execute(result.module).output == ("42",)



def test_v7_debug_metadata_keeps_recursive_arrays_but_rejects_callable_types():
    from dataclasses import replace

    from rifai.bytecode import (
        BytecodeDebugInfo,
        BytecodeDebugLocal,
        BytecodeFormatError,
        BytecodeModule,
        CodeChunk,
        Instruction,
        Opcode,
    )

    legacy = BytecodeModule(
        constants=(),
        main=CodeChunk("<main>", (Instruction(Opcode.HALT),), local_count=1),
        format_version=7,
        debug_info=BytecodeDebugInfo(
            local_symbols=(
                ("<main>", (BytecodeDebugLocal(0, "nested", "int[][]"),)),
            )
        ),
    )
    restored = BytecodeSerializer.from_bytes(BytecodeSerializer.to_bytes(legacy))
    assert restored == legacy

    invalid_v7 = replace(
        legacy,
        debug_info=BytecodeDebugInfo(
            local_symbols=(
                ("<main>", (BytecodeDebugLocal(0, "callback", "fn(int)->int"),)),
            )
        ),
    )
    with pytest.raises(BytecodeFormatError, match="Invalid or duplicate debug local-symbol entry"):
        BytecodeSerializer.to_bytes(invalid_v7)
