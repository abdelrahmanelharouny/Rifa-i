from __future__ import annotations

import pytest

from rifai import Compiler, VirtualMachine
from rifai.bytecode import (
    BytecodeModule,
    CodeChunk,
    Instruction,
    Opcode,
    SourceLocation,
)
from rifai.vm import VMRuntimeError


def counter_module() -> BytecodeModule:
    """A verified loop with one integer compare/branch and one local update."""
    return BytecodeModule(
        constants=(0, 6, 1),
        main=CodeChunk(
            "<main>",
            (
                Instruction(Opcode.CONSTANT, 0),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 1),
                Instruction(Opcode.LESS),
                Instruction(Opcode.JUMP_IF_FALSE, 11),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 2),
                Instruction(Opcode.ADD),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.JUMP, 2),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.HALT),
            ),
            local_count=1,
        ),
    )


def test_runtime_superinstructions_preserve_results_and_logical_instruction_count():
    module = counter_module()
    optimized = VirtualMachine(enable_superinstructions=True).execute(module)
    canonical = VirtualMachine(enable_superinstructions=False).execute(module)

    assert optimized.output == canonical.output == ("6",)
    assert optimized.final_stack == canonical.final_stack == ()
    assert optimized.globals == canonical.globals
    assert optimized.instructions_executed == canonical.instructions_executed
    assert canonical.superinstructions_executed == 0
    assert canonical.dispatches_executed == canonical.instructions_executed
    assert optimized.superinstructions_executed > 0
    assert optimized.dispatches_executed < canonical.dispatches_executed
    assert (
        optimized.instructions_executed - optimized.dispatches_executed
        == optimized.superinstructions_executed * 3
    )


def test_jump_into_a_candidate_sequence_prevents_unsafe_fusion():
    module = BytecodeModule(
        constants=(10, 20, 5),
        main=CodeChunk(
            "<main>",
            (
                Instruction(Opcode.CONSTANT, 0),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 1),
                Instruction(Opcode.JUMP, 5),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 2),
                Instruction(Opcode.ADD),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.HALT),
            ),
            local_count=1,
        ),
    )
    result = VirtualMachine().execute(module)
    assert result.output == ("25",)
    assert result.superinstructions_executed == 0
    assert result.dispatches_executed == result.instructions_executed


def test_debugger_observation_keeps_original_instruction_stream():
    module = counter_module()
    snapshots = []
    result = VirtualMachine().execute(module, on_instruction=snapshots.append)

    assert result.output == ("6",)
    assert result.superinstructions_executed == 0
    assert result.dispatches_executed == result.instructions_executed
    assert len(snapshots) == result.instructions_executed
    assert all(isinstance(snapshot.instruction, Instruction) for snapshot in snapshots)


def test_superinstruction_deoptimizes_near_instruction_budget_with_precise_location():
    module = counter_module()
    instructions = list(module.main.instructions)
    instructions[4] = Instruction(
        Opcode.LESS,
        location=SourceLocation(7, 4, 20, 21),
    )
    module = BytecodeModule(
        constants=module.constants,
        main=CodeChunk("<main>", tuple(instructions), local_count=1),
    )

    errors = []
    for enabled in (False, True):
        with pytest.raises(VMRuntimeError, match="Instruction limit") as error:
            VirtualMachine(
                max_steps=4,
                enable_superinstructions=enabled,
            ).execute(module)
        errors.append(error.value.diagnostic)

    assert (errors[0].line, errors[0].column) == (7, 4)
    assert (errors[1].line, errors[1].column) == (7, 4)


def test_superinstruction_preserves_intermediate_stack_limit_error_location():
    module = counter_module()
    instructions = list(module.main.instructions)
    instructions[3] = Instruction(
        Opcode.CONSTANT,
        1,
        location=SourceLocation(8, 3, 24, 25),
    )
    module = BytecodeModule(
        constants=module.constants,
        main=CodeChunk("<main>", tuple(instructions), local_count=1),
    )

    errors = []
    for enabled in (False, True):
        with pytest.raises(VMRuntimeError, match="Operand stack limit") as error:
            VirtualMachine(
                max_stack_depth=1,
                enable_superinstructions=enabled,
            ).execute(module)
        errors.append(error.value.diagnostic)

    assert (errors[0].line, errors[0].column) == (8, 3)
    assert (errors[1].line, errors[1].column) == (8, 3)


def test_uninitialized_local_is_checked_at_the_original_load_instruction():
    module = BytecodeModule(
        constants=(1,),
        main=CodeChunk(
            "<main>",
            (
                Instruction(
                    Opcode.LOAD_LOCAL,
                    0,
                    location=SourceLocation(3, 2, 4, 5),
                ),
                Instruction(Opcode.CONSTANT, 0),
                Instruction(Opcode.ADD),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.HALT),
            ),
            local_count=1,
        ),
    )
    with pytest.raises(VMRuntimeError, match="before initialization") as error:
        VirtualMachine().execute(module)
    assert (error.value.diagnostic.line, error.value.diagnostic.column) == (3, 2)


def test_user_call_frames_preserve_argument_and_return_semantics_with_both_dispatch_modes():
    source = (
        "fn combine(left: int, right: int) -> int {\n"
        "    let total: int = left + right;\n"
        "    return total;\n"
        "}\n"
        "print(combine(20, 22));\n"
    )
    compiled = Compiler().compile(source)
    assert compiled.is_success and compiled.module is not None

    optimized = VirtualMachine(enable_superinstructions=True).execute(compiled.module)
    canonical = VirtualMachine(enable_superinstructions=False).execute(compiled.module)
    assert optimized.output == canonical.output == ("42",)
    assert optimized.instructions_executed == canonical.instructions_executed


def test_recursive_calls_work_with_runtime_execution_streams():
    source = (
        "fn sum(value: int) -> int {\n"
        "    if (value <= 1) { return value; }\n"
        "    return value + sum(value - 1);\n"
        "}\n"
        "print(sum(6));\n"
    )
    compiled = Compiler().compile(source)
    assert compiled.is_success and compiled.module is not None

    optimized = VirtualMachine(enable_superinstructions=True).execute(compiled.module)
    canonical = VirtualMachine(enable_superinstructions=False).execute(compiled.module)
    assert optimized.output == canonical.output == ("21",)
    assert optimized.instructions_executed == canonical.instructions_executed


def test_materialized_ir_integer_update_fuses_and_preserves_temporary_and_destination_slots():
    module = BytecodeModule(
        constants=(10, 5),
        main=CodeChunk(
            "<main>",
            (
                Instruction(Opcode.CONSTANT, 0),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 1),
                Instruction(Opcode.STORE_LOCAL, 2),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.LOAD_LOCAL, 2),
                Instruction(Opcode.ADD),
                Instruction(Opcode.STORE_LOCAL, 3),
                Instruction(Opcode.LOAD_LOCAL, 3),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.LOAD_LOCAL, 3),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.HALT),
            ),
            local_count=4,
        ),
    )
    fused = VirtualMachine(enable_superinstructions=True).execute(module)
    canonical = VirtualMachine(enable_superinstructions=False).execute(module)

    assert fused.output == canonical.output == ("15", "15")
    assert fused.instructions_executed == canonical.instructions_executed
    assert fused.superinstructions_executed == 1
    assert fused.dispatches_executed == canonical.dispatches_executed - 5


def test_materialized_ir_integer_compare_fuses_and_preserves_boolean_temporary():
    module = BytecodeModule(
        constants=(5, 10, 42),
        main=CodeChunk(
            "<main>",
            (
                Instruction(Opcode.CONSTANT, 0),
                Instruction(Opcode.STORE_LOCAL, 0),
                Instruction(Opcode.CONSTANT, 1),
                Instruction(Opcode.STORE_LOCAL, 2),
                Instruction(Opcode.LOAD_LOCAL, 0),
                Instruction(Opcode.LOAD_LOCAL, 2),
                Instruction(Opcode.LESS),
                Instruction(Opcode.STORE_LOCAL, 3),
                Instruction(Opcode.LOAD_LOCAL, 3),
                Instruction(Opcode.JUMP_IF_FALSE, 12),
                Instruction(Opcode.CONSTANT, 2),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.LOAD_LOCAL, 3),
                Instruction(Opcode.PRINT),
                Instruction(Opcode.HALT),
            ),
            local_count=4,
        ),
    )
    fused = VirtualMachine(enable_superinstructions=True).execute(module)
    canonical = VirtualMachine(enable_superinstructions=False).execute(module)

    assert fused.output == canonical.output == ("42", "true")
    assert fused.instructions_executed == canonical.instructions_executed
    assert fused.superinstructions_executed == 1
    assert fused.dispatches_executed == canonical.dispatches_executed - 5


def test_superinstruction_option_requires_a_boolean():
    with pytest.raises(ValueError, match="enable_superinstructions"):
        VirtualMachine(enable_superinstructions=1)
