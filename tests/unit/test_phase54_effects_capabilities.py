from __future__ import annotations

from dataclasses import replace
import shutil
import subprocess
from pathlib import Path

import pytest

from rifai import Compiler, VirtualMachine
from rifai.bytecode import (
    BytecodeModule,
    BytecodeSerializer,
    CodeChunk,
    Instruction,
    Opcode,
    BytecodeVerifier,
)
from rifai.bytecode.module import CLOSURES_FORMAT_VERSION, EFFECTS_FORMAT_VERSION
from rifai.capabilities import CapabilityError, CapabilityPolicy
from rifai.cli import main
from rifai.native import NativeBackendError, NativeCompiler
from rifai.ir.effects import infer_ir_effects
from rifai.vm.runtime import BytecodeValidationError, VMRuntimeError


def _compile(source: str):
    result = Compiler(optimize=False).compile(
        source,
        source_name="phase54-effects.rif",
    )
    assert result.is_success, result.diagnostics
    assert result.module is not None
    assert result.ir_module is not None
    return result


def _native_available() -> bool:
    return any(shutil.which(name) for name in ("clang", "gcc", "cc"))


def _read_policy(root: Path) -> CapabilityPolicy:
    return CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileRead"}),
        file_read_root=root,
    )


def _write_policy(root: Path) -> CapabilityPolicy:
    return CapabilityPolicy(
        grants=frozenset({"ConsoleWrite", "State", "FileWrite"}),
        file_write_root=root,
    )


def test_effect_rows_are_inferred_and_written_to_bytecode_v9_or_newer() -> None:
    compiled = _compile(
        """
fn load_secret(path: string) -> string!{FileRead} {
    return read_text(path);
}
let content: string = load_secret("secret.txt");
print(content);
"""
    )

    module = compiled.module
    assert module.format_version >= EFFECTS_FORMAT_VERSION
    assert "FileRead" in module.required_effects
    assert "ConsoleWrite" in module.required_effects
    loader = next(item for item in module.functions if item.name == "load_secret")
    assert loader.effects == ("FileRead",)

    encoded = BytecodeSerializer.to_bytes(module)
    decoded = BytecodeSerializer.from_bytes(encoded)
    assert decoded == module
    assert decoded.required_effects == module.required_effects


def test_trait_method_effect_contract_is_preserved_after_static_dispatch() -> None:
    compiled = _compile(
        """
trait ConfigReader {
    fn load(self: Self, path: string) -> string !{FileRead};
}
struct DiskConfig {
    label: string
}
impl ConfigReader for DiskConfig {
    fn load(self: DiskConfig, path: string) -> string {
        return read_text(path);
    }
}
let reader = DiskConfig("config");
let value: string = reader.load("config.txt");
"""
    )
    generated = [
        function for function in compiled.module.functions
        if function.name.startswith("__rifai_trait_")
    ]
    assert len(generated) == 1
    assert generated[0].effects == ("FileRead",)
    assert "FileRead" in compiled.module.required_effects


def test_trait_method_implementation_cannot_exceed_its_effect_contract() -> None:
    result = Compiler(optimize=False).compile(
        """
trait ConfigReader {
    fn load(self: Self) -> string !{FileRead};
}
struct DiskConfig {
    label: string
}
impl ConfigReader for DiskConfig {
    fn load(self: DiskConfig) -> string {
        print("unexpected output");
        return read_text("config.txt");
    }
}
let reader = DiskConfig("config");
print(reader.load());
""",
        source_name="trait-effect-contract.rif",
    )
    assert not result.is_success
    assert any(
        "Effect contract violation" in diagnostic.message
        and "ConsoleWrite" in diagnostic.message
        for diagnostic in result.diagnostics
    )


def test_host_can_deny_state_in_both_vm_and_native_backends(tmp_path: Path) -> None:
    compiled = _compile(
        """
let values: int[] = [1];
push(values, 2);
"""
    )
    console_only = CapabilityPolicy(grants=frozenset({"ConsoleWrite"}))

    with pytest.raises(VMRuntimeError, match="State"):
        VirtualMachine(capabilities=console_only).execute(compiled.module)

    with pytest.raises(NativeBackendError, match="State"):
        NativeCompiler(capabilities=console_only).compile(
            compiled.ir_module,
            tmp_path / "state-denied",
        )


def test_effect_contract_rejects_a_function_that_performs_an_undeclared_effect() -> None:
    result = Compiler(optimize=False).compile(
        """
fn noisy() -> void!{} {
    print("not pure");
}
noisy();
""",
        source_name="invalid-effect-contract.rif",
    )

    assert not result.is_success
    assert any(
        "Effect contract violation" in diagnostic.message
        and "ConsoleWrite" in diagnostic.message
        for diagnostic in result.diagnostics
    )


def test_generic_higher_order_callback_accepts_a_callback_within_its_effect_bound() -> None:
    compiled = _compile(
        """
fn apply<T>(
    operation: fn(T)->T!{FileRead},
    value: T
) -> T!{FileRead} {
    return operation(value);
}
fn read_config(path: string) -> string!{FileRead} {
    return read_text(path);
}
let value: string = apply(read_config, "config.txt");
"""
    )
    apply = next(
        item for item in compiled.module.functions
        if "apply" in item.name and item.effects == ("FileRead",)
    )
    assert apply.effects == ("FileRead",)
    assert "FileRead" in compiled.module.required_effects


def test_nested_closure_factory_targets_are_resolved_without_dynamic_effects() -> None:
    compiled = Compiler(optimize=False).compile(
        """
fn make_composer(seed: int) -> fn(int)->fn(int)->int {
    return fn(first: int) -> fn(int)->int {
        return fn(second: int) -> int {
            return seed + first + second;
        };
    };
}
fn run() -> int {
    let compose = make_composer(10);
    let with_twenty = compose(20);
    return with_twenty(12);
}
print(run());
""",
        source_name="nested-closure-factory.rif",
    )
    assert compiled.is_success, compiled.diagnostics
    assert compiled.effect_analysis is not None
    evidence = compiled.effect_analysis.as_dict()
    assert not any(item["unknown"] for item in evidence["indirect_calls"]), evidence
    assert compiled.module.required_effects == ("ConsoleWrite",), evidence
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_unannotated_closure_effects_are_inferred_from_the_known_target(
    tmp_path: Path,
) -> None:
    (tmp_path / "config.txt").write_text("inferred read", encoding="utf-8")
    compiled = _compile(
        """
fn read_config(path: string) -> string {
    return read_text(path);
}
let reader = read_config;
print(reader("config.txt"));
"""
    )
    assert "FileRead" in compiled.module.required_effects

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)

    execution = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(
        compiled.module
    )
    assert execution.output == ("inferred read",)


def test_generic_higher_order_callback_cannot_exceed_its_effect_row() -> None:
    result = Compiler(optimize=False).compile(
        """
fn apply<T>(operation: fn(T)->T!{}, value: T) -> T {
    return operation(value);
}
fn load_text(path: string) -> string {
    return read_text(path);
}
let value: string = apply(load_text, "secret.txt");
""",
        source_name="generic-effect-bound.rif",
    )

    assert not result.is_success
    assert any(
        "Effect constraint violation" in diagnostic.message
        and "FileRead" in diagnostic.message
        for diagnostic in result.diagnostics
    )


def test_unannotated_pure_callback_does_not_acquire_dynamic_effects() -> None:
    compiled = _compile(
        """
fn increment(value: int) -> int {
    return value + 1;
}
fn run() -> int {
    let callback = increment;
    return callback(41);
}
print(run());
"""
    )
    assert compiled.module.required_effects == ("ConsoleWrite",)
    execution = VirtualMachine().execute(compiled.module)
    assert execution.output == ("42",)


def test_pure_closure_factory_does_not_request_unrelated_capabilities() -> None:
    compiled = _compile(
        """
fn make_incrementer() -> fn(int)->int {
    return fn(value: int) -> int {
        return value + 1;
    };
}
fn run() -> int {
    let increment = make_incrementer();
    return increment(41);
}
print(run());
"""
    )
    assert compiled.module.required_effects == ("ConsoleWrite",)
    assert VirtualMachine().execute(compiled.module).output == ("42",)


def test_effectful_closure_returned_from_factory_is_inferred_and_scoped(
    tmp_path: Path,
) -> None:
    (tmp_path / "secret.txt").write_text("factory read", encoding="utf-8")
    compiled = _compile(
        """
fn make_reader() -> fn(string)->string {
    return fn(path: string) -> string {
        return read_text(path);
    };
}
fn run() -> string {
    let reader = make_reader();
    return reader("secret.txt");
}
print(run());
"""
    )
    assert compiled.module.required_effects == ("ConsoleWrite", "FileRead")

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)

    result = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(
        compiled.module
    )
    assert result.output == ("factory read",)


def test_standard_library_generic_map_rejects_effectful_callbacks() -> None:
    result = Compiler(optimize=False).compile(
        """
import "@std/collections" as collections;
fn load_text(path: string) -> string {
    return read_text(path);
}
let paths: string[] = ["secret.txt"];
let values: string[] = collections::map(paths, load_text);
""",
        source_name="stdlib-effect-bound.rif",
    )
    assert not result.is_success
    assert any(
        "Effect constraint violation" in diagnostic.message
        and "FileRead" in diagnostic.message
        for diagnostic in result.diagnostics
    )


def test_ir_effect_inference_rebuilds_function_and_entry_rows() -> None:
    compiled = _compile(
        """
fn load_config(path: string) -> string!{FileRead} {
    return read_text(path);
}
print(load_config("config.txt"));
"""
    )
    tampered_ir = replace(
        compiled.ir_module,
        functions=tuple(
            replace(function, effects=()) for function in compiled.ir_module.functions
        ),
        required_effects=(),
    )
    inferred = infer_ir_effects(tampered_ir)
    assert inferred.is_valid, inferred.diagnostics
    loader = next(
        item for item in inferred.module.functions if item.name == "load_config"
    )
    assert loader.effects == ("FileRead",)
    assert inferred.module.required_effects == ("ConsoleWrite", "FileRead")


def test_vm_closure_accepts_effect_annotated_function_type_and_enforces_grant(
    tmp_path: Path,
) -> None:
    (tmp_path / "secret.txt").write_text("closure secret", encoding="utf-8")
    compiled = _compile(
        """
fn load_secret(path: string) -> string!{FileRead} {
    return read_text(path);
}
let reader: fn(string)->string!{FileRead} = load_secret;
print(reader("secret.txt"));
"""
    )

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)

    execution = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(
        compiled.module
    )
    assert execution.output == ("closure secret",)


def test_vm_denies_file_read_by_default_and_allows_only_the_granted_root(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("scoped secret", encoding="utf-8")
    compiled = _compile(
        """
fn load_secret(path: string) -> string!{FileRead} {
    return read_text(path);
}
print(load_secret("secret.txt"));
"""
    )

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)

    result = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(compiled.module)
    assert result.output == ("scoped secret",)


def test_bytecode_verifier_rejects_tampered_entry_effect_metadata(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    compiled = _compile('print(read_text("secret.txt"));')
    tampered = replace(compiled.module, required_effects=())

    # Effect metadata is verified against the bytecode body; removing the
    # entry header cannot turn a file-reading program into a pure one.
    verification = BytecodeVerifier().verify(tampered)
    assert any(
        "required_effects under-reports" in diagnostic.message
        for diagnostic in verification.diagnostics
    )
    with pytest.raises(BytecodeValidationError):
        VirtualMachine(capabilities=CapabilityPolicy.default()).execute(tampered)


def test_vm_file_read_and_file_write_are_separate_capabilities(tmp_path: Path) -> None:
    compiled = _compile('write_text("result.txt", "written");')

    with pytest.raises(VMRuntimeError, match="FileWrite"):
        VirtualMachine(capabilities=_read_policy(tmp_path)).execute(compiled.module)

    result = VirtualMachine(capabilities=_write_policy(tmp_path)).execute(compiled.module)
    assert result.output == ()
    assert (tmp_path / "result.txt").read_text(encoding="utf-8") == "written"


def test_bytecode_v8_remains_readable_without_effect_metadata() -> None:
    legacy = BytecodeModule(
        constants=(),
        main=CodeChunk(
            name="<main>",
            instructions=(Instruction(Opcode.HALT),),
        ),
        format_version=CLOSURES_FORMAT_VERSION,
    )

    encoded = BytecodeSerializer.to_bytes(legacy)
    decoded = BytecodeSerializer.from_bytes(encoded)
    assert decoded == legacy
    assert decoded.format_version == CLOSURES_FORMAT_VERSION
    assert decoded.required_effects == ()
    assert VirtualMachine().execute(decoded).output == ()


def test_cli_requires_an_explicit_read_root_for_file_access(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "program.rif"
    source.write_text('print(read_text("secret.txt"));', encoding="utf-8")
    (tmp_path / "secret.txt").write_text("cli secret", encoding="utf-8")

    assert main(["run", str(source)]) == 1
    denied = capsys.readouterr()
    assert "FileRead" in denied.err

    assert main(["run", str(source), "--file-read-root", str(tmp_path)]) == 0
    granted = capsys.readouterr()
    assert granted.out.strip() == "cli secret"


@pytest.mark.skipif(not _native_available(), reason="Clang/GCC C compiler is not installed")
def test_native_file_read_uses_a_separate_scoped_root(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("native secret", encoding="utf-8")
    compiled = _compile('print(read_text("secret.txt"));')
    output = tmp_path / ("phase54-native.exe" if __import__("os").name == "nt" else "phase54-native")

    built = NativeCompiler(capabilities=_read_policy(tmp_path)).compile(
        compiled.ir_module,
        output,
        optimization=0,
    )
    completed = subprocess.run(
        [str(built.executable_path)],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == ["native secret"]


@pytest.mark.skipif(not _native_available(), reason="Clang/GCC C compiler is not installed")
def test_native_file_write_does_not_require_or_grant_file_read(tmp_path: Path) -> None:
    compiled = _compile('write_text("created.txt", "native write");')
    output = tmp_path / ("phase54-write.exe" if __import__("os").name == "nt" else "phase54-write")

    with pytest.raises(NativeBackendError, match="FileWrite"):
        NativeCompiler(capabilities=_read_policy(tmp_path)).compile(
            compiled.ir_module,
            output,
            optimization=0,
        )

    built = NativeCompiler(capabilities=_write_policy(tmp_path)).compile(
        compiled.ir_module,
        output,
        optimization=0,
    )
    completed = subprocess.run(
        [str(built.executable_path)],
        cwd=tmp_path,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert completed.returncode == 0, completed.stderr
    assert (tmp_path / "created.txt").read_text(encoding="utf-8") == "native write"


def test_nested_factory_effect_row_does_not_leak_into_returned_curried_closures(
    tmp_path: Path,
) -> None:
    (tmp_path / "factory.txt").write_text("factory input", encoding="utf-8")
    compiled = _compile(
        """
fn make_composer(path: string) -> fn(int)->fn(int)->int {
    let contents: string = read_text(path);
    return fn(first: int) -> fn(int)->int {
        return fn(second: int) -> int {
            return first + second;
        };
    };
}
fn run() -> int {
    let compose = make_composer("factory.txt");
    let add_ten = compose(10);
    return add_ten(32);
}
print(run());
"""
    )

    # Only the factory performs FileRead. Both returned closures are pure.
    assert compiled.module.required_effects == ("ConsoleWrite", "FileRead")
    functions = {item.name: item.effects for item in compiled.module.functions}
    assert functions["make_composer"] == ("FileRead",)
    assert all(
        not effects
        for name, effects in functions.items()
        if name.startswith("__rifai_lambda_")
    )

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)
    result = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(compiled.module)
    assert result.output == ("42",)

    if _native_available():
        output = tmp_path / (
            "nested-factory-native.exe"
            if __import__("os").name == "nt"
            else "nested-factory-native"
        )
        built = NativeCompiler(capabilities=_read_policy(tmp_path)).compile(
            compiled.ir_module, output, optimization=0
        )
        completed = subprocess.run(
            [str(built.executable_path)],
            cwd=tmp_path,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.splitlines() == ["42"]


def test_effects_on_innermost_returned_closure_survive_curried_factory_calls(
    tmp_path: Path,
) -> None:
    (tmp_path / "secret.txt").write_text("nested read", encoding="utf-8")
    compiled = _compile(
        """
fn make_reader() -> fn(int)->fn(string)->string {
    return fn(seed: int) -> fn(string)->string {
        return fn(path: string) -> string {
            return read_text(path);
        };
    };
}
fn run() -> string {
    let factory = make_reader();
    let reader = factory(1);
    return reader("secret.txt");
}
print(run());
"""
    )

    assert compiled.module.required_effects == ("ConsoleWrite", "FileRead")
    lambda_effects = [
        item.effects
        for item in compiled.module.functions
        if item.name.startswith("__rifai_lambda_")
    ]
    assert () in lambda_effects
    assert ("FileRead",) in lambda_effects

    with pytest.raises(VMRuntimeError, match="FileRead"):
        VirtualMachine().execute(compiled.module)
    result = VirtualMachine(capabilities=_read_policy(tmp_path)).execute(compiled.module)
    assert result.output == ("nested read",)

    if _native_available():
        output = tmp_path / (
            "nested-reader-native.exe"
            if __import__("os").name == "nt"
            else "nested-reader-native"
        )
        built = NativeCompiler(capabilities=_read_policy(tmp_path)).compile(
            compiled.ir_module, output, optimization=0
        )
        completed = subprocess.run(
            [str(built.executable_path)],
            cwd=tmp_path,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.splitlines() == ["nested read"]


@pytest.mark.parametrize(
    "raw_path",
    [
        ".",
        "./secret.txt",
        "nested/../secret.txt",
        "/absolute/secret.txt",
        "nested\\secret.txt",
        "C:/secret.txt",
        "nested//secret.txt",
        "nested/",
    ],
)
def test_capability_paths_use_the_same_portable_vm_and_native_grammar(
    tmp_path: Path,
    raw_path: str,
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    policy = _read_policy(root)

    with pytest.raises(CapabilityError):
        policy.resolve_file_path("FileRead", raw_path)


def test_capability_path_resolution_rejects_symlink_escape(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")
    link = root / "escape"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation is unavailable on this runner: {exc}")

    with pytest.raises(CapabilityError, match="escapes"):
        _read_policy(root).resolve_file_path("FileRead", "escape/secret.txt")


def test_cli_file_write_requires_an_explicit_write_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = tmp_path / "writer.rif"
    output_root = tmp_path / "output"
    output_root.mkdir()
    source.write_text(
        'write_text("result.txt", "cli output");',
        encoding="utf-8",
    )

    assert main(["run", str(source)]) == 1
    denied = capsys.readouterr()
    assert "FileWrite" in denied.err
    assert not (output_root / "result.txt").exists()
    assert not (tmp_path / "result.txt").exists()

    assert main([
        "run",
        str(source),
        "--file-write-root",
        str(output_root),
    ]) == 0
    granted = capsys.readouterr()
    assert granted.err == ""
    assert (output_root / "result.txt").read_text(encoding="utf-8") == "cli output"
    assert not (tmp_path / "result.txt").exists()
