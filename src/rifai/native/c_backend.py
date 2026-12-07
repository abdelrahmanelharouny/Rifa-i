"""C11 native-code backend for verified Rifa'i IR.

The backend lowers typed IR, scalar values, and reference-backed aggregates to
structured C functions and control-flow labels. It invokes an installed
Clang/GCC-compatible compiler without using a shell or falling back to the VM.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from importlib.resources import files as package_files
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from rifai.bytecode.instructions import Opcode
from rifai.bytecode.module import ActorDefinition, ActorMethodDefinition
from rifai.capabilities import CapabilityPolicy
from rifai.ir.model import (
    IRBranch,
    IRFunction,
    IRHalt,
    IRJump,
    IRModule,
    IROperation,
    IRReturn,
)
from rifai.ir.verifier import IRVerifier


class NativeBackendError(RuntimeError):
    """Raised when IR cannot be represented or native compilation fails."""


class NativeBackendUnsupported(NativeBackendError):
    """Raised when the IR uses a feature outside the current native target."""


@dataclass(frozen=True, slots=True)
class NativeBuildResult:
    """Metadata for a successfully generated native executable."""

    executable_path: Path
    c_source_path: Path | None
    compiler: str
    compiler_version: str
    command: tuple[str, ...]
    source_bytes: int


@dataclass(frozen=True, slots=True)
class _FunctionTypes:
    values: dict[int, str]
    locals: dict[int, str]


_SUPPORTED_TYPES = frozenset({"int", "float", "bool", "string", "void"})
_SUPPORTED_OPCODES = frozenset(
    {
        Opcode.CONSTANT, Opcode.POP, Opcode.DUP,
        Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL,
        Opcode.LOAD_GLOBAL, Opcode.STORE_GLOBAL,
        Opcode.NEGATE, Opcode.NOT,
        Opcode.ADD, Opcode.SUBTRACT, Opcode.MULTIPLY, Opcode.DIVIDE, Opcode.MODULO,
        Opcode.EQUAL, Opcode.NOT_EQUAL, Opcode.LESS, Opcode.LESS_EQUAL,
        Opcode.GREATER, Opcode.GREATER_EQUAL, Opcode.AND, Opcode.OR,
        Opcode.PRINT, Opcode.CALL, Opcode.MAKE_CLOSURE, Opcode.CALL_INDIRECT,
        Opcode.ARRAY_NEW_INT, Opcode.ARRAY_NEW_FLOAT, Opcode.ARRAY_NEW_BOOL,
        Opcode.ARRAY_NEW_STRING, Opcode.ARRAY_NEW_TYPED, Opcode.ARRAY_GET,
        Opcode.ARRAY_SET, Opcode.LENGTH, Opcode.ARRAY_PUSH, Opcode.ARRAY_POP,
        Opcode.STRUCT_NEW, Opcode.FIELD_GET, Opcode.FIELD_SET,
        Opcode.ENUM_NEW, Opcode.ENUM_NEW_PAYLOAD, Opcode.ENUM_IS, Opcode.ENUM_GET,
        Opcode.TASK_SCOPE_ENTER, Opcode.TASK_SCOPE_EXIT, Opcode.TASK_SPAWN,
        Opcode.TASK_AWAIT, Opcode.TASK_CANCEL,
        Opcode.ACTOR_NEW, Opcode.ACTOR_SEND, Opcode.ACTOR_ASK,
    }
)
_NUMERIC_TYPES = frozenset({"int", "float"})


def _split_signature_types(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    parts: list[str] = []
    start = 0
    paren = square = angle = curly = 0
    for index, character in enumerate(value):
        if character == "(": paren += 1
        elif character == ")": paren -= 1
        elif character == "[": square += 1
        elif character == "]": square -= 1
        elif character == "<": angle += 1
        elif character == ">": angle -= 1
        elif character == "{": curly += 1
        elif character == "}": curly -= 1
        elif character == "," and paren == square == angle == curly == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return tuple(parts)


def _parse_function_type(
    type_name: str,
) -> tuple[tuple[str, ...], str, tuple[str, ...] | None] | None:
    if not isinstance(type_name, str) or not type_name.startswith("fn("):
        return None
    depth = 0
    close = -1
    for index, character in enumerate(type_name[2:], start=2):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if depth == 0:
                close = index
                break
    if close < 0 or not type_name.startswith("->", close + 1):
        return None
    parameters = _split_signature_types(type_name[3:close])
    result = type_name[close + 3:]
    effects: tuple[str, ...] | None = None
    # For a CALL_INDIRECT operand the final effect row bounds the invocation
    # itself, including callables whose result is another function. Parse the
    # row before interpreting the nested result signature.
    marker = result.find("!{")
    if marker >= 0:
        if not result.endswith("}") or result.find("!{", marker + 2) >= 0:
            return None
        raw_effects = result[marker + 2:-1]
        effects = tuple(raw_effects.split(",")) if raw_effects else ()
        allowed = {"ConsoleWrite", "FileRead", "FileWrite", "State"}
        if effects != tuple(sorted(set(effects))) or set(effects) - allowed:
            return None
        result = result[:marker]
    if not result or any(item == "void" or not _is_native_type(item) for item in parameters):
        return None
    if result != "void" and not _is_native_type(result):
        return None
    return parameters, result, effects


def _native_type_compatible(actual: str, expected: str) -> bool:
    """Structural callable compatibility while respecting effect upper bounds."""
    if actual == expected:
        return True
    if actual.endswith("[]") and expected.endswith("[]"):
        return _native_type_compatible(actual[:-2], expected[:-2])
    actual_signature = _parse_function_type(actual)
    expected_signature = _parse_function_type(expected)
    if actual_signature is None or expected_signature is None:
        return False
    actual_parameters, actual_result, actual_effects = actual_signature
    expected_parameters, expected_result, expected_effects = expected_signature
    if len(actual_parameters) != len(expected_parameters):
        return False
    if any(
        not _native_type_compatible(left, right)
        for left, right in zip(actual_parameters, expected_parameters)
    ):
        return False
    if not _native_type_compatible(actual_result, expected_result):
        return False
    if expected_effects is None or actual_effects is None:
        return True
    return set(actual_effects).issubset(expected_effects)


def _native_canonical_type(type_name: str) -> str:
    """Remove effect-only annotations from native storage representation."""
    if type_name.endswith("[]"):
        return _native_canonical_type(type_name[:-2]) + "[]"
    signature = _parse_function_type(type_name)
    if signature is None:
        return type_name
    parameters, result, _effects = signature
    rendered = ",".join(_native_canonical_type(item) for item in parameters)
    return "fn(" + rendered + ")->" + _native_canonical_type(result)


def _is_native_type(type_name: str, *, allow_void: bool = False) -> bool:
    if not isinstance(type_name, str) or not type_name or type_name == "<error>":
        return False
    if type_name == "void":
        return allow_void
    if type_name in {"int", "float", "bool", "string"}:
        return True
    if type_name.startswith("fn("):
        return _parse_function_type(type_name) is not None
    if type_name.endswith("[]"):
        return _is_native_type(type_name[:-2])
    if not (type_name[0].isalpha() or type_name[0] == "_"):
        return False
    return all(character.isalnum() or character in "_<>, " for character in type_name)


def _c_type(type_name: str) -> str:
    mapping = {
        "int": "rif_bigint",
        "float": "double",
        "bool": "bool",
        "string": "const char *",
        "void": "void",
    }
    if type_name in mapping:
        return mapping[type_name]
    if _is_native_type(type_name):
        return "rif_object *"
    raise NativeBackendUnsupported(
        f"Native C11 backend does not support type '{type_name}'."
    )


def _zero(type_name: str) -> str:
    return {
        "int": "rif_i_zero()",
        "float": "0.0",
        "bool": "false",
        "string": '""',
        "void": "0",
    }.get(type_name, "NULL")


def _box_expression(type_name: str, expression: str) -> str:
    helper = {
        "int": "rif_box_int",
        "float": "rif_box_float",
        "bool": "rif_box_bool",
        "string": "rif_box_string",
    }.get(type_name)
    return f"{helper}({expression})" if helper else f"rif_box_object({expression})"


def _unbox_expression(type_name: str, expression: str) -> str:
    helper = {
        "int": "rif_value_int",
        "float": "rif_value_float",
        "bool": "rif_value_bool",
        "string": "rif_value_string",
    }.get(type_name)
    return f"{helper}({expression})" if helper else f"rif_value_object({expression})"


def _split_top_level(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    parts: list[str] = []
    start = 0
    angle = square = paren = curly = 0
    for index, character in enumerate(value):
        if character == "<":
            angle += 1
        elif character == ">":
            angle = max(0, angle - 1)
        elif character == "[":
            square += 1
        elif character == "]":
            square = max(0, square - 1)
        elif character == "(":
            paren += 1
        elif character == ")":
            paren = max(0, paren - 1)
        elif character == "{":
            curly += 1
        elif character == "}":
            curly = max(0, curly - 1)
        elif character == "," and angle == 0 and square == 0 and paren == 0 and curly == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return tuple(part for part in parts if part)


def _identifier(prefix: str, source_name: str) -> str:
    """Return a deterministic C identifier independent of source spelling."""
    encoded = source_name.encode("utf-8").hex()
    return f"{prefix}_{encoded or 'empty'}"


def _c_string(value: str) -> str:
    if "\x00" in value:
        raise NativeBackendUnsupported(
            "Native C11 backend does not support strings containing NUL characters."
        )
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise NativeBackendUnsupported(
            "Native C11 backend requires valid UTF-8 strings."
        ) from exc
    if len(encoded) > 64 * 1024 * 1024:
        raise NativeBackendUnsupported(
            "Native C11 backend string constants are limited to 64 MiB in UTF-8."
        )
    if any(ord(character) < 32 and character not in "\n\r\t" for character in value):
        raise NativeBackendUnsupported(
            "Native C11 backend does not support control characters in string constants."
        )
    return (
        '"'
        + value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        + '"'
    )


def _c_int(value: int) -> str:
    return f"rif_i_from_decimal({_c_string(str(value))})"


def _c_float(value: float) -> str:
    if not math.isfinite(value):
        raise NativeBackendUnsupported(
            "Native C11 backend requires finite floating-point constants."
        )
    rendered = repr(value)
    if rendered == "-0.0":
        return "(-0.0)"
    if "." not in rendered and "e" not in rendered.lower():
        rendered += ".0"
    return rendered


def _c_constant(value: int | float | bool | str) -> str:
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return _c_int(value)
    if type(value) is float:
        return _c_float(value)
    if type(value) is str:
        return _c_string(value)
    raise NativeBackendUnsupported(
        f"Unsupported native constant type '{type(value).__name__}'."
    )


_C_RUNTIME = package_files(__package__).joinpath("runtime.c").read_text(encoding="utf-8")




class NativeCompiler:
    """Emit verified typed IR as a standalone C11 executable."""

    def __init__(
        self,
        *,
        compile_timeout: int = 120,
        allow_file_io: bool = False,
        file_root: str | Path | None = None,
        capabilities: CapabilityPolicy | None = None,
        max_steps: int = 1_000_000,
        max_stack_depth: int = 100_000,
        max_call_depth: int = 1_024,
        max_string_length: int = 16 * 1024 * 1024,
        max_output_chars: int = 16 * 1024 * 1024,
        max_integer_bits: int = 1_000_000,
        max_array_items: int = 1_000_000,
        max_file_bytes: int = 1_048_576,
        max_alloc_bytes: int = 256 * 1024 * 1024,
        gc_threshold: int = 512,
        gc_enabled: bool = True,
        profile_runtime: bool = False,
        worker_count: int | None = None,
        sanitizers: tuple[str, ...] = (),
    ) -> None:
        if type(compile_timeout) is not int or compile_timeout < 1:
            raise ValueError("compile_timeout must be a positive integer.")
        if type(allow_file_io) is not bool:
            raise ValueError("allow_file_io must be a boolean.")
        if type(gc_enabled) is not bool:
            raise ValueError("gc_enabled must be a boolean.")
        if type(profile_runtime) is not bool:
            raise ValueError("profile_runtime must be a boolean.")
        if worker_count is None:
            worker_count = min(64, max(1, os.cpu_count() or 1))
        if type(worker_count) is not int or not 1 <= worker_count <= 64:
            raise ValueError("worker_count must be an integer between 1 and 64.")
        if not isinstance(sanitizers, tuple) or any(
            item not in {"address", "undefined", "thread"} for item in sanitizers
        ) or len(set(sanitizers)) != len(sanitizers):
            raise ValueError("sanitizers must be a tuple of unique address, undefined, and/or thread values.")
        if "thread" in sanitizers and "address" in sanitizers:
            raise ValueError("ThreadSanitizer cannot be combined with AddressSanitizer.")
        limits = {
            "max_steps": max_steps,
            "max_stack_depth": max_stack_depth,
            "max_call_depth": max_call_depth,
            "max_string_length": max_string_length,
            "max_output_chars": max_output_chars,
            "max_integer_bits": max_integer_bits,
            "max_array_items": max_array_items,
            "max_file_bytes": max_file_bytes,
            "max_alloc_bytes": max_alloc_bytes,
            "gc_threshold": gc_threshold,
        }
        for name, value in limits.items():
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
            if value > 2**63 - 1:
                raise ValueError(f"{name} is too large for the native size type.")
        if max_string_length > (2**63 - 1) // 4:
            raise ValueError("max_string_length is too large for native UTF-8 limits.")
        if capabilities is not None:
            if not isinstance(capabilities, CapabilityPolicy):
                raise TypeError("capabilities must be a CapabilityPolicy instance or None.")
            if allow_file_io or file_root is not None:
                raise ValueError("Use either capabilities or the legacy file-I/O arguments, not both.")
            self.capability_policy = capabilities
        else:
            self.capability_policy = CapabilityPolicy.from_legacy_file_io(
                allow_file_io,
                file_root if allow_file_io else None,
            )
        self.allow_file_io = (
            self.capability_policy.allows("FileRead")
            or self.capability_policy.allows("FileWrite")
        )
        self.file_root = (
            self.capability_policy.file_read_root
            if self.capability_policy.file_read_root == self.capability_policy.file_write_root
            else None
        )
        self.compile_timeout = compile_timeout
        self.max_steps = max_steps
        self.max_stack_depth = max_stack_depth
        self.max_call_depth = max_call_depth
        self.max_string_length = max_string_length
        self.max_output_chars = max_output_chars
        self.max_integer_bits = max_integer_bits
        self.max_array_items = max_array_items
        self.max_file_bytes = max_file_bytes
        self.max_alloc_bytes = max_alloc_bytes
        self.gc_threshold = gc_threshold
        self.gc_enabled = gc_enabled
        self.profile_runtime = profile_runtime
        self.worker_count = worker_count
        self.sanitizers = sanitizers
        for root in (
            self.capability_policy.file_read_root,
            self.capability_policy.file_write_root,
        ):
            if root is not None and not root.is_dir():
                raise ValueError("Capability file roots must be existing directories.")

    def emit_c(self, module: IRModule) -> str:
        """Validate and lower an IR module to portable C11 source."""
        if not isinstance(module, IRModule):
            raise TypeError("module must be an IRModule.")
        has_actors = any(
            operation.opcode in {Opcode.ACTOR_NEW, Opcode.ACTOR_SEND, Opcode.ACTOR_ASK}
            for function in (module.main, *module.functions)
            for block in function.blocks
            for operation in block.operations
        )
        has_tasks = any(function.is_task for function in module.functions) or any(
            operation.opcode in {
                Opcode.TASK_SCOPE_ENTER, Opcode.TASK_SCOPE_EXIT,
                Opcode.TASK_SPAWN, Opcode.TASK_AWAIT, Opcode.TASK_CANCEL,
            }
            for function in (module.main, *module.functions)
            for block in function.blocks
            for operation in block.operations
        )
        validation = IRVerifier().verify(module)
        if not validation.is_valid:
            raise NativeBackendError(
                "Native backend requires verified IR: "
                + "; ".join(validation.diagnostics[:5])
            )
        missing_effects = self.capability_policy.missing(module.required_effects)
        if missing_effects:
            raise NativeBackendError(
                "Native execution requires capability grant(s) not provided by the host: "
                + ", ".join(missing_effects)
                + "."
            )
        function_map = {function.name: function for function in module.functions}
        if len(function_map) != len(module.functions):
            raise NativeBackendError("IR module contains duplicate function names.")

        function_types = {
            function.name: self._analyze_function(module, function)
            for function in (module.main, *module.functions)
        }
        task_names = {
            function.name: f"rif_task_entry_{index}"
            for index, function in enumerate(module.functions)
            if function.is_task
        }
        if has_tasks:
            for function in (module.main, *module.functions):
                self._validate_task_scope_flow(function)
            self._validate_parallel_tasks(module, function_types)
        actor_names = {
            actor.name: f"rif_actor_new_{index}"
            for index, actor in enumerate(module.actor_definitions)
        }
        if has_actors:
            self._validate_parallel_actors(module, function_types)
        globals_: dict[str, str] = {}
        for function in (module.main, *module.functions):
            types = function_types[function.name]
            for block in function.blocks:
                for operation in block.operations:
                    if operation.opcode is Opcode.LOAD_GLOBAL:
                        self._merge_type(
                            globals_,
                            str(operation.operand),
                            types.values[operation.outputs[0].value_id],
                            "global",
                        )
                    elif operation.opcode is Opcode.STORE_GLOBAL:
                        self._merge_type(
                            globals_,
                            str(operation.operand),
                            types.values[operation.inputs[0]],
                            "global",
                        )

        global_names = {
            name: _identifier("rif_g", name)
            for name in sorted(globals_)
        }
        function_names = {
            function.name: f"rif_fn_{index}"
            for index, function in enumerate(module.functions)
        }
        closure_names = {
            function.name: f"rif_closure_adapter_{index}"
            for index, function in enumerate(module.functions)
        }
        constants = tuple(module.constants)
        self._active_functions = tuple(module.functions)

        source: list[str] = [
            "/* Generated by Rifa'i Native C11 Backend. Do not edit. */",
            f"#define RIF_NATIVE_ALLOW_FILE_IO {1 if self.allow_file_io else 0}",
            f"#define RIF_NATIVE_ALLOW_FILE_READ {1 if self.capability_policy.allows('FileRead') else 0}",
            f"#define RIF_NATIVE_ALLOW_FILE_WRITE {1 if self.capability_policy.allows('FileWrite') else 0}",
            f"#define RIF_NATIVE_ALLOW_CONSOLE_WRITE {1 if self.capability_policy.allows('ConsoleWrite') else 0}",
            f"#define RIF_NATIVE_ALLOW_STATE {1 if self.capability_policy.allows('State') else 0}",
            f"#define RIF_NATIVE_FILE_ROOT {_c_string(str(self.file_root) if self.file_root is not None else '.')}",
            f"#define RIF_NATIVE_FILE_READ_ROOT {_c_string(str(self.capability_policy.file_read_root) if self.capability_policy.file_read_root is not None else '.')}",
            f"#define RIF_NATIVE_FILE_WRITE_ROOT {_c_string(str(self.capability_policy.file_write_root) if self.capability_policy.file_write_root is not None else '.')}",
            f"#define RIF_NATIVE_MAX_FILE_BYTES ((size_t){self.max_file_bytes})",
            f"#define RIF_NATIVE_MAX_STEPS ((size_t){self.max_steps})",
            f"#define RIF_NATIVE_MAX_STACK_DEPTH ((size_t){self.max_stack_depth})",
            f"#define RIF_NATIVE_MAX_CALL_DEPTH ((size_t){self.max_call_depth})",
            f"#define RIF_NATIVE_MAX_STRING_LENGTH ((size_t){self.max_string_length})",
            f"#define RIF_NATIVE_MAX_STRING_BYTES ((size_t){self.max_string_length * 4})",
            f"#define RIF_NATIVE_MAX_OUTPUT_CHARS ((size_t){self.max_output_chars})",
            f"#define RIF_NATIVE_MAX_INTEGER_BITS ((size_t){self.max_integer_bits})",
            f"#define RIF_NATIVE_MAX_ARRAY_ITEMS ((size_t){self.max_array_items})",
            f"#define RIF_NATIVE_MAX_ALLOC_BYTES ((size_t){self.max_alloc_bytes})",
            f"#define RIF_NATIVE_WORKER_COUNT ((size_t){self.worker_count})",
            f"#define RIF_NATIVE_GC_THRESHOLD ((size_t){self.gc_threshold})",
            f"#define RIF_NATIVE_GC_ENABLED {1 if self.gc_enabled else 0}",
            f"#define RIF_NATIVE_PROFILE {1 if self.profile_runtime else 0}",
            _C_RUNTIME,
        ]
        for name in sorted(globals_):
            if globals_[name] == "int":
                source.append(f"static {_c_type(globals_[name])} {global_names[name]};")
            else:
                source.append(
                    f"static {_c_type(globals_[name])} {global_names[name]} = "
                    f"{_zero(globals_[name])};"
                )
        if globals_:
            source.append("")

        for function in module.functions:
            parameters = ", ".join(
                f"{_c_type(type_name)} arg{index}"
                for index, type_name in enumerate((*function.parameter_types, *function.capture_types))
            ) or "void"
            source.append(
                f"static {_c_type(function.return_type)} "
                f"{function_names[function.name]}({parameters});"
            )
        for function in module.functions:
            source.append(
                f"static rif_value {closure_names[function.name]}(size_t, const rif_value *, size_t, const rif_value *);"
            )
        if module.functions:
            source.append("")

        for function in module.functions:
            if function.is_task:
                source.extend(self._emit_task_adapter(
                    function, function_names[function.name]
                ))
                source.append("")

        if has_actors:
            for actor_index, actor in enumerate(module.actor_definitions):
                source.extend(self._emit_actor_handler(
                    actor, actor_index, function_names, module.functions
                ))
                source.extend(self._emit_actor_factory(actor, actor_index))
                source.append("")

        for function in module.functions:
            source.extend(self._emit_closure_adapter(
                function, closure_names[function.name], function_names[function.name]
            ))
            source.append("")

        for function in module.functions:
            source.extend(
                self._emit_function(
                    function,
                    function_types[function.name],
                    constants,
                    global_names,
                    function_names,
                    closure_names,
                    task_names,
                    actor_names,
                    globals_,
                    is_main=False,
                )
            )
            source.append("")

        source.extend(
            self._emit_function(
                module.main,
                function_types[module.main.name],
                constants,
                global_names,
                function_names,
                closure_names,
                task_names,
                actor_names,
                globals_,
                is_main=True,
            )
        )
        return "\n".join(source).rstrip() + "\n"

    def compile(
        self,
        module: IRModule,
        output_path: str | Path,
        *,
        compiler: str | None = None,
        optimization: int = 2,
        emit_c_path: str | Path | None = None,
    ) -> NativeBuildResult:
        """Compile verified IR to a native executable using Clang/GCC/cc."""
        if type(optimization) is not int or optimization not in (0, 1, 2, 3):
            raise ValueError("optimization must be one of 0, 1, 2, or 3.")
        c_source = self.emit_c(module)
        compiler_command = self._resolve_compiler(compiler)
        compiler_path = compiler_command[0]
        output = Path(output_path)
        if os.name == "nt" and output.suffix.lower() != ".exe":
            output = output.with_name(output.name + ".exe")
        output.parent.mkdir(parents=True, exist_ok=True)
        source_path: Path | None = Path(emit_c_path) if emit_c_path is not None else None
        if source_path is not None:
            if source_path.resolve() == output.resolve():
                raise NativeBackendError(
                    "The emitted C source path must be different from the executable path."
                )
            source_path.parent.mkdir(parents=True, exist_ok=True)
            self._write_text_atomic(source_path, c_source)

        with tempfile.TemporaryDirectory(
            prefix=".rifai-native-",
            dir=str(output.parent.resolve()),
        ) as temporary_directory:
            temporary_root = Path(temporary_directory)
            temporary_source = temporary_root / "program.c"
            temporary_binary = temporary_root / (
                "program.exe" if os.name == "nt" else "program"
            )
            temporary_source.write_text(c_source, encoding="utf-8", newline="\n")
            command = [
                *compiler_command,
                "-std=c11",
                f"-O{optimization}",
                "-Wall",
                "-Wextra",
                *(["-pthread"] if os.name != "nt" else []),
                *(
                    [f"-fsanitize={','.join(self.sanitizers)}", "-fno-omit-frame-pointer"]
                    if self.sanitizers else []
                ),
                str(temporary_source),
                "-o",
                str(temporary_binary),
                "-lm",
            ]
            try:
                completed = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.compile_timeout,
                )
            except subprocess.TimeoutExpired as exc:
                raise NativeBackendError(
                    f"Native compilation exceeded {self.compile_timeout} seconds."
                ) from exc
            except OSError as exc:
                raise NativeBackendError(
                    f"Could not start native compiler '{compiler_path}': {exc}."
                ) from exc
            if completed.returncode != 0:
                details = completed.stderr.strip() or completed.stdout.strip()
                raise NativeBackendError(
                    "Native C11 compilation failed"
                    + (f":\n{details[-8000:]}" if details else ".")
                )
            if not temporary_binary.is_file():
                raise NativeBackendError(
                    "Native compiler returned success but did not create an executable."
                )
            os.replace(temporary_binary, output)

        version = self._compiler_version(compiler_command)
        return NativeBuildResult(
            executable_path=output,
            c_source_path=source_path,
            compiler=compiler_path,
            compiler_version=version,
            command=tuple(command),
            source_bytes=len(c_source.encode("utf-8")),
        )

    @staticmethod
    def _write_text_atomic(path: Path, value: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                handle.write(value)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
        except OSError:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _resolve_compiler(compiler: str | None) -> list[str]:
        configured = compiler or os.environ.get("CC")
        if configured:
            parts = shlex.split(configured)
            if not parts:
                raise NativeBackendError("The configured C compiler command is empty.")
            resolved = shutil.which(parts[0])
            if resolved is None:
                raise NativeBackendError(
                    f"Native compiler '{parts[0]}' was not found on PATH."
                )
            return [resolved, *parts[1:]]
        for candidate in ("clang", "gcc", "cc"):
            resolved = shutil.which(candidate)
            if resolved is not None:
                return [resolved]
        raise NativeBackendError(
            "No supported native C compiler was found. Install Clang or GCC, "
            "or set the CC environment variable."
        )

    @staticmethod
    def _compiler_version(command: list[str]) -> str:
        try:
            completed = subprocess.run(
                [*command, "--version"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            rendered = (completed.stdout or completed.stderr).strip().splitlines()
            return rendered[0] if rendered else "unknown"
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"

    @staticmethod
    def _merge_type(
        mapping: dict[str, str],
        name: str,
        type_name: str,
        subject: str,
    ) -> None:
        if not _is_native_type(type_name):
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support {subject} '{name}' "
                f"with type '{type_name}'."
            )
        existing = mapping.get(name)
        normalized_type = _native_canonical_type(type_name)
        if existing is not None and _native_canonical_type(existing) != normalized_type:
            raise NativeBackendError(
                f"Conflicting native types for {subject} '{name}': "
                f"'{existing}' and '{type_name}'."
            )
        mapping[name] = normalized_type

    @staticmethod
    def _validate_task_scope_flow(function: IRFunction) -> None:
        """Require balanced lexical task scopes along every reachable IR path."""
        blocks = {block.block_id: block for block in function.blocks}
        if 0 not in blocks:
            raise NativeBackendUnsupported(
                f"Native task function '{function.name}' has no entry block."
            )
        incoming_depth = {0: 0}
        pending = [0]
        cursor = 0
        while cursor < len(pending):
            block_id = pending[cursor]
            cursor += 1
            block = blocks[block_id]
            depth = incoming_depth[block_id]
            for operation in block.operations:
                if operation.opcode is Opcode.TASK_SCOPE_ENTER:
                    depth += 1
                elif operation.opcode is Opcode.TASK_SCOPE_EXIT:
                    if depth == 0:
                        raise NativeBackendUnsupported(
                            f"Native function '{function.name}' exits a Task scope that was not entered."
                        )
                    depth -= 1
                elif operation.opcode in {
                    Opcode.TASK_SPAWN, Opcode.TASK_AWAIT, Opcode.TASK_CANCEL,
                } and depth == 0:
                    raise NativeBackendUnsupported(
                        f"Native function '{function.name}' performs {operation.opcode.value} "
                        "outside an active lexical Task scope."
                    )

            term = block.terminator
            if isinstance(term, (IRReturn, IRHalt)):
                if depth != 0:
                    raise NativeBackendUnsupported(
                        f"Native function '{function.name}' leaves a Task scope open at function exit."
                    )
                successors: tuple[int, ...] = ()
            elif isinstance(term, IRJump):
                successors = (term.target,)
            elif isinstance(term, IRBranch):
                successors = tuple(dict.fromkeys((term.false_target, term.true_target)))
            else:
                raise NativeBackendUnsupported(
                    f"Native function '{function.name}' has an unsupported Task control-flow terminator."
                )

            for successor in successors:
                if successor not in blocks:
                    raise NativeBackendUnsupported(
                        f"Native function '{function.name}' branches to a missing IR block."
                    )
                previous_depth = incoming_depth.get(successor)
                if previous_depth is None:
                    incoming_depth[successor] = depth
                    pending.append(successor)
                elif previous_depth != depth:
                    raise NativeBackendUnsupported(
                        f"Native function '{function.name}' reaches block {successor} "
                        "with inconsistent Task scope depth."
                    )

        for block in function.blocks:
            if block.reachable and block.block_id not in incoming_depth:
                raise NativeBackendUnsupported(
                    f"Native function '{function.name}' has a reachable block with no Task scope-flow state."
                )

    def _validate_parallel_tasks(
        self,
        module: IRModule,
        function_types: dict[str, _FunctionTypes],
    ) -> None:
        """Fail closed unless every task call graph is allocation- and effect-free."""
        functions = {function.name: function for function in module.functions}
        safe_types = {"float", "bool"}
        safe_operations = {
            Opcode.CONSTANT, Opcode.POP, Opcode.DUP,
            Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL,
            Opcode.NEGATE, Opcode.NOT,
            Opcode.ADD, Opcode.SUBTRACT, Opcode.MULTIPLY, Opcode.DIVIDE,
            Opcode.EQUAL, Opcode.NOT_EQUAL, Opcode.LESS, Opcode.LESS_EQUAL,
            Opcode.GREATER, Opcode.GREATER_EQUAL, Opcode.AND, Opcode.OR,
            Opcode.CALL,
        }
        checked: set[str] = set()
        pending = [item.name for item in module.functions if item.is_task]
        while pending:
            name = pending.pop()
            if name in checked:
                continue
            function = functions.get(name)
            if function is None:
                raise NativeBackendUnsupported(
                    f"Parallel task call graph references missing function '{name}'."
                )
            checked.add(name)
            if function.capture_types:
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' cannot capture values."
                )
            if function.effects:
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' has side effects: {', '.join(function.effects)}."
                )
            if any(item not in safe_types for item in function.parameter_types):
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' accepts only float and bool parameters."
                )
            if function.return_type not in safe_types | {"void"}:
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' must return float, bool, or void."
                )
            types = function_types[name]
            if any(item not in safe_types for item in types.locals.values()):
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' has a local outside the float/bool subset."
                )
            if any(item not in safe_types for item in types.values.values()):
                raise NativeBackendUnsupported(
                    f"Native parallel function '{name}' creates a value outside the float/bool subset."
                )
            for block in function.blocks:
                for operation in block.operations:
                    if operation.opcode not in safe_operations:
                        raise NativeBackendUnsupported(
                            f"Native parallel function '{name}' uses {operation.opcode.value}; "
                            "parallel tasks currently permit only allocation-free float/bool computation."
                        )
                    if operation.opcode is Opcode.CONSTANT:
                        value = module.constants[operation.operand]
                        if type(value) not in (float, bool):
                            raise NativeBackendUnsupported(
                                f"Native parallel function '{name}' uses a non-float/bool constant."
                            )
                    elif operation.opcode is Opcode.CALL:
                        target_name = str(operation.operand)
                        target = functions.get(target_name)
                        if target is None:
                            raise NativeBackendUnsupported(
                                f"Native parallel function '{name}' calls host or builtin function "
                                f"'{target_name}', which is not allowed."
                            )
                        if target.is_task:
                            raise NativeBackendUnsupported(
                                f"Native parallel function '{name}' cannot call another task directly."
                            )
                        pending.append(target_name)
                    for value_id in operation.inputs:
                        if types.values.get(value_id) not in safe_types:
                            raise NativeBackendUnsupported(
                                f"Native parallel function '{name}' passes a non-float/bool value."
                            )
        for function in (module.main, *module.functions):
            types = function_types[function.name]
            for block in function.blocks:
                for operation in block.operations:
                    if operation.opcode is Opcode.TASK_SPAWN:
                        target = functions.get(str(operation.operand))
                        if target is None or not target.is_task:
                            raise NativeBackendUnsupported(
                                "TASK_SPAWN must target a verified native task function."
                            )
                        if len(operation.inputs) != len(target.parameter_types):
                            raise NativeBackendUnsupported(
                                f"Native task spawn for '{target.name}' has invalid arity."
                            )
                        if any(
                            types.values.get(value_id) != expected
                            for value_id, expected in zip(operation.inputs, target.parameter_types)
                        ):
                            raise NativeBackendUnsupported(
                                f"Native task spawn for '{target.name}' has incompatible arguments."
                            )
                        result_type = target.return_type
                        if result_type not in safe_types | {"void"}:
                            raise NativeBackendUnsupported(
                                f"Native task '{target.name}' has an unsupported result type."
                            )

    @staticmethod
    def _emit_task_adapter(function: IRFunction, function_name: str) -> list[str]:
        parameters = []
        for index, type_name in enumerate(function.parameter_types):
            unbox = "rif_value_float" if type_name == "float" else "rif_value_bool"
            c_type = "double" if type_name == "float" else "bool"
            parameters.append(f"{c_type} arg{index} = {unbox}(rif_arguments[{index}]);")
        call = f"{function_name}({', '.join(f'arg{i}' for i in range(len(parameters)))})"
        lines = [
            f"static void {function_name.replace('rif_fn_', 'rif_task_entry_')}(rif_object *rif_task) {{",
            "    const rif_value *rif_arguments = rif_task_arguments(rif_task);",
            *[f"    {line}" for line in parameters],
        ]
        if function.return_type == "void":
            lines.append(f"    (void){call};")
            lines.append("    rif_task_complete(rif_task, rif_box_bool(false));")
        else:
            lines.append(f"    {_c_type(function.return_type)} rif_result = {call};")
            lines.append("    rif_task_complete(rif_task, " + _box_expression(function.return_type, "rif_result") + ");")
        lines.append("}")
        return lines

    def _validate_parallel_actors(
        self,
        module: IRModule,
        function_types: dict[str, _FunctionTypes],
    ) -> None:
        """Validate isolated actor handlers before enabling native mailbox workers."""
        functions = {function.name: function for function in module.functions}
        actor_by_name = {actor.name: actor for actor in module.actor_definitions}
        scalar_types = {"float", "bool"}
        for actor in module.actor_definitions:
            if not actor.fields or any(
                field.type_name not in scalar_types
                or type(field.default_value) not in (float, bool)
                for field in actor.fields
            ):
                raise NativeBackendUnsupported(
                    f"Native actor '{actor.name}' currently requires float/bool state fields."
                )
            methods = {method.name: method for method in actor.methods}
            for method in actor.methods:
                if any(item not in scalar_types for item in method.parameter_types):
                    raise NativeBackendUnsupported(
                        f"Native actor message '{actor.name}.{method.name}' accepts only float/bool parameters."
                    )
                if method.return_type not in scalar_types | {"void"}:
                    raise NativeBackendUnsupported(
                        f"Native actor message '{actor.name}.{method.name}' must return float, bool, or void."
                    )
                if set(method.effects) - {"State"}:
                    raise NativeBackendUnsupported(
                        f"Native actor message '{actor.name}.{method.name}' has unsupported effects."
                    )
                target = functions.get(method.function_name)
                if target is None or target.is_task or target.capture_types:
                    raise NativeBackendUnsupported(
                        f"Native actor handler '{method.function_name}' is missing or has captures."
                    )
                if not target.parameter_types or target.parameter_types[0] != actor.state_type:
                    raise NativeBackendUnsupported(
                        f"Native actor handler '{method.function_name}' has an invalid state parameter."
                    )
                if tuple(target.parameter_types[1:]) != tuple(method.parameter_types):
                    raise NativeBackendUnsupported(
                        f"Native actor handler '{method.function_name}' has inconsistent message metadata."
                    )
                if target.return_type != method.return_type:
                    raise NativeBackendUnsupported(
                        f"Native actor handler '{method.function_name}' has an inconsistent result type."
                    )

                pending = [target.name]
                checked: set[str] = set()
                while pending:
                    name = pending.pop()
                    if name in checked:
                        continue
                    checked.add(name)
                    current = functions.get(name)
                    if current is None:
                        raise NativeBackendUnsupported(
                            f"Native actor call graph references missing function '{name}'."
                        )
                    if current.capture_types or current.is_task:
                        raise NativeBackendUnsupported(
                            f"Native actor call graph for '{actor.name}.{method.name}' cannot use tasks or closures."
                        )
                    if set(current.effects) - {"State"}:
                        raise NativeBackendUnsupported(
                            f"Native actor call graph for '{actor.name}.{method.name}' has non-State effects."
                        )
                    types = function_types[name]
                    allowed_value_types = scalar_types | {actor.state_type}
                    if any(item not in allowed_value_types for item in types.values.values()):
                        raise NativeBackendUnsupported(
                            f"Native actor call graph for '{actor.name}.{method.name}' creates a non-scalar value."
                        )
                    if any(item not in allowed_value_types for item in types.locals.values()):
                        raise NativeBackendUnsupported(
                            f"Native actor call graph for '{actor.name}.{method.name}' has a non-scalar local."
                        )
                    if any(
                        item not in allowed_value_types
                        for item in (*current.parameter_types, current.return_type)
                        if item != "void"
                    ):
                        raise NativeBackendUnsupported(
                            f"Native actor call graph for '{actor.name}.{method.name}' has an unsupported signature."
                        )
                    for block in current.blocks:
                        for operation in block.operations:
                            if operation.opcode not in {
                                Opcode.CONSTANT, Opcode.POP, Opcode.DUP,
                                Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL,
                                Opcode.NEGATE, Opcode.NOT,
                                Opcode.ADD, Opcode.SUBTRACT, Opcode.MULTIPLY, Opcode.DIVIDE,
                                Opcode.EQUAL, Opcode.NOT_EQUAL, Opcode.LESS, Opcode.LESS_EQUAL,
                                Opcode.GREATER, Opcode.GREATER_EQUAL, Opcode.AND, Opcode.OR,
                                Opcode.FIELD_GET, Opcode.FIELD_SET, Opcode.CALL,
                            }:
                                raise NativeBackendUnsupported(
                                    f"Native actor handler '{name}' uses unsupported operation {operation.opcode.value}."
                                )
                            if operation.opcode is Opcode.CONSTANT:
                                if type(module.constants[operation.operand]) not in (float, bool):
                                    raise NativeBackendUnsupported(
                                        f"Native actor handler '{name}' uses a non-float/bool constant."
                                    )
                            elif operation.opcode in (Opcode.FIELD_GET, Opcode.FIELD_SET):
                                if not operation.inputs or types.values.get(operation.inputs[0]) != actor.state_type:
                                    raise NativeBackendUnsupported(
                                        f"Native actor handler '{name}' may access only its own private state."
                                    )
                                field = next((item for item in actor.fields if item.name == operation.operand), None)
                                if field is None:
                                    raise NativeBackendUnsupported(
                                        f"Native actor handler '{name}' references an unknown state field."
                                    )
                                if operation.opcode is Opcode.FIELD_GET:
                                    if not operation.outputs or operation.outputs[0].type_name != field.type_name:
                                        raise NativeBackendUnsupported(
                                            f"Native actor field read '{name}.{field.name}' has an invalid type."
                                        )
                                elif len(operation.inputs) != 2 or types.values.get(operation.inputs[1]) != field.type_name:
                                    raise NativeBackendUnsupported(
                                        f"Native actor field write '{name}.{field.name}' has an invalid type."
                                    )
                            elif operation.opcode is Opcode.CALL:
                                called_name = str(operation.operand)
                                called = functions.get(called_name)
                                if called is None:
                                    raise NativeBackendUnsupported(
                                        f"Native actor handler '{name}' cannot call built-in or FFI function '{called_name}'."
                                    )
                                if len(operation.inputs) != len(called.parameter_types):
                                    raise NativeBackendUnsupported(
                                        f"Native actor helper call '{called_name}' has invalid arity."
                                    )
                                if any(
                                    types.values.get(value_id) != expected
                                    for value_id, expected in zip(operation.inputs, called.parameter_types)
                                ):
                                    raise NativeBackendUnsupported(
                                        f"Native actor helper call '{called_name}' has incompatible arguments."
                                    )
                                pending.append(called_name)
        for function in (module.main, *module.functions):
            types = function_types[function.name]
            for block in function.blocks:
                for operation in block.operations:
                    if operation.opcode is Opcode.ACTOR_NEW:
                        actor = actor_by_name.get(str(operation.operand))
                        if actor is None:
                            raise NativeBackendUnsupported(
                                f"Native actor '{operation.operand}' is not defined."
                            )
                        if not operation.outputs or types.values.get(operation.outputs[0].value_id) != f"Actor<{actor.name}>":
                            raise NativeBackendUnsupported(
                                f"Native actor constructor '{actor.name}' has an invalid result type."
                            )
                    elif operation.opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
                        parts = str(operation.operand).split("|", 2)
                        if len(parts) != 3 or not parts[2].isdigit():
                            raise NativeBackendUnsupported("Native actor message metadata is malformed.")
                        actor_name, method_name, count_text = parts
                        actor = actor_by_name.get(actor_name)
                        method = next((item for item in actor.methods if item.name == method_name), None) if actor else None
                        count = int(count_text)
                        if method is None or count != len(method.parameter_types) or len(operation.inputs) != count + 1:
                            raise NativeBackendUnsupported("Native actor message target or argument count is invalid.")
                        if types.values.get(operation.inputs[0]) != f"Actor<{actor_name}>":
                            raise NativeBackendUnsupported("Native actor message receiver has an invalid type.")
                        if any(
                            types.values.get(value_id) != expected
                            for value_id, expected in zip(operation.inputs[1:], method.parameter_types)
                        ):
                            raise NativeBackendUnsupported("Native actor message arguments have invalid types.")
                        if operation.opcode is Opcode.ACTOR_ASK:
                            if method.return_type == "void" or not operation.outputs:
                                raise NativeBackendUnsupported("Native actor ask cannot target a void handler.")
                            if types.values.get(operation.outputs[0].value_id) != method.return_type:
                                raise NativeBackendUnsupported("Native actor ask result has an invalid type.")

    @staticmethod
    def _emit_actor_handler(
        actor: ActorDefinition,
        actor_index: int,
        function_names: dict[str, str],
        functions: tuple[IRFunction, ...],
    ) -> list[str]:
        actor_handler_name = f"rif_actor_handler_{actor_index}"
        by_name = {function.name: function for function in functions}
        lines = [
            f"static void {actor_handler_name}(rif_object *rif_actor, const char *rif_method, const rif_value *rif_arguments, size_t rif_argument_count, rif_value *rif_reply, bool *rif_has_reply) {{",
            "    if (rif_actor == NULL || rif_actor->kind != RIF_OBJECT_ACTOR || rif_actor->as.actor == NULL) rif_fail(\"invalid native actor handler receiver\");",
            "    *rif_has_reply = false;",
        ]
        for method in actor.methods:
            function_name = function_names[method.function_name]
            lines.extend([
                f"    if (strcmp(rif_method, {_c_string(method.name)}) == 0) {{",
                f"        if (rif_argument_count != {len(method.parameter_types)}) rif_fail(\"native actor message argument count mismatch\");",
            ])
            arguments = ["rif_actor->as.actor->state"]
            for index, type_name in enumerate(method.parameter_types):
                helper = "rif_value_float" if type_name == "float" else "rif_value_bool"
                ctype = "double" if type_name == "float" else "bool"
                lines.append(f"        {ctype} arg{index} = {helper}(rif_arguments[{index}]);")
                arguments.append(f"arg{index}")
            call = f"{function_name}({', '.join(arguments)})"
            if method.return_type == "void":
                lines.append(f"        (void){call};")
            else:
                ctype = "double" if method.return_type == "float" else "bool"
                lines.append(f"        {ctype} result = {call};")
                box = "rif_box_float" if method.return_type == "float" else "rif_box_bool"
                lines.append(f"        *rif_reply = {box}(result);")
                lines.append("        *rif_has_reply = true;")
            lines.extend(["        return;", "    }"])
        lines.extend([
            "    rif_fail(\"unknown native actor message\");",
            "}",
        ])
        return lines

    @staticmethod
    def _emit_actor_factory(actor: ActorDefinition, actor_index: int) -> list[str]:
        actor_factory_name = f"rif_actor_new_{actor_index}"
        names = ", ".join(_c_string(field.name) for field in actor.fields)
        types = ", ".join(_c_string(field.type_name) for field in actor.fields)
        names_expr = f"(const char *const[]){{{names}}}" if actor.fields else "NULL"
        types_expr = f"(const char *const[]){{{types}}}" if actor.fields else "NULL"
        lines = [
            f"static rif_object *{actor_factory_name}(void) {{",
            f"    rif_object *rif_state = rif_struct_new({_c_string(actor.state_type)}, {len(actor.fields)}, {names_expr}, {types_expr});",
        ]
        for field in actor.fields:
            box = "rif_box_float" if field.type_name == "float" else "rif_box_bool"
            value = _c_float(field.default_value) if field.type_name == "float" else ("true" if field.default_value else "false")
            lines.append(
                f"    rif_struct_set(rif_state, {_c_string(field.name)}, {box}({value}));"
            )
        lines.extend([
            f"    return rif_actor_spawn({_c_string('Actor<' + actor.name + '>')}, rif_state, rif_actor_handler_{actor_index});",
            "}",
        ])
        return lines

    def _analyze_function(
        self,
        module: IRModule,
        function: IRFunction,
    ) -> _FunctionTypes:
        if not _is_native_type(function.return_type, allow_void=True):
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support return type "
                f"'{function.return_type}' in '{function.name}'."
            )
        if len(function.parameter_types) + len(function.capture_types) != function.arity:
            raise NativeBackendError(
                f"Function '{function.name}' has inconsistent parameter metadata."
            )
        if any(not _is_native_type(item) for item in (*function.parameter_types, *function.capture_types)):
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support parameter types in '{function.name}'."
            )

        values: dict[int, str] = {}
        locals_: dict[int, str] = {}

        def add_value(value_id: int, type_name: str | None) -> None:
            if not _is_native_type(type_name):
                raise NativeBackendUnsupported(
                    f"Native C11 backend cannot infer scalar type for value "
                    f"%{value_id} in '{function.name}'."
                )
            existing = values.get(value_id)
            if existing is not None and existing != type_name:
                raise NativeBackendError(
                    f"IR value %{value_id} has conflicting types in '{function.name}'."
                )
            values[value_id] = type_name

        for local in function.local_symbols:
            self._merge_type(locals_, str(local.slot), local.type_name, "local slot")
        for index, type_name in enumerate((*function.parameter_types, *function.capture_types)):
            self._merge_type(locals_, str(index), type_name, "parameter slot")

        block_ids = {block.block_id for block in function.blocks}
        if (
            not function.blocks
            or len(block_ids) != len(function.blocks)
            or function.blocks[0].block_id != 0
        ):
            raise NativeBackendError(
                f"Function '{function.name}' has invalid or missing entry blocks."
            )

        # Reject unsupported operations before examining their output types.
        # VM-only values such as arrays and nominal objects must produce a
        # precise unsupported-opcode diagnostic, not a generic scalar-type error.
        for block in function.blocks:
            for operation in block.operations:
                if operation.opcode not in _SUPPORTED_OPCODES:
                    raise NativeBackendUnsupported(
                        f"Native C11 backend does not yet support opcode "
                        f"'{operation.opcode.value}' in '{function.name}'."
                    )

        # Collect every SSA definition first. Values may be defined in a block
        # that is encountered after a dominated use in the stored block order.
        for block in function.blocks:
            for parameter in block.parameters:
                add_value(parameter.value_id, parameter.type_name)
            for operation in block.operations:
                for output in operation.outputs:
                    add_value(output.value_id, output.type_name)

        for block in function.blocks:
            for operation in block.operations:
                if operation.opcode not in _SUPPORTED_OPCODES:
                    raise NativeBackendUnsupported(
                        f"Native C11 backend does not yet support opcode "
                        f"'{operation.opcode.value}' in '{function.name}'."
                    )
                if operation.opcode is Opcode.CONSTANT:
                    if (
                        type(operation.operand) is not int
                        or operation.operand < 0
                        or operation.operand >= len(module.constants)
                    ):
                        raise NativeBackendError(
                            f"Invalid constant-pool reference in '{function.name}'."
                        )
                    constant = module.constants[operation.operand]
                    _c_constant(constant)
                    if not operation.outputs:
                        raise NativeBackendError("CONSTANT must define an IR value.")
                if operation.opcode in (Opcode.LOAD_LOCAL, Opcode.STORE_LOCAL):
                    if type(operation.operand) is not int or not 0 <= operation.operand < function.local_count:
                        raise NativeBackendError(
                            f"Invalid local slot in '{function.name}'."
                        )
                    if operation.opcode is Opcode.LOAD_LOCAL:
                        local_type = values.get(operation.outputs[0].value_id) if operation.outputs else None
                    else:
                        local_type = values.get(operation.inputs[0]) if operation.inputs else None
                    if local_type is not None:
                        self._merge_type(locals_, str(operation.operand), local_type, "local slot")
                if operation.opcode is Opcode.CALL:
                    self._validate_call(operation, values, module, function)
                elif operation.opcode is Opcode.MAKE_CLOSURE:
                    self._validate_closure_creation(operation, values, module, function)
                elif operation.opcode is Opcode.CALL_INDIRECT:
                    self._validate_indirect_call(operation, values, module, function)

            term = block.terminator
            if isinstance(term, (IRJump, IRBranch)):
                targets = (
                    (term.target,)
                    if isinstance(term, IRJump)
                    else (term.false_target, term.true_target)
                )
                if any(target not in block_ids for target in targets):
                    raise NativeBackendError(
                        f"Function '{function.name}' contains an invalid IR block target."
                    )
                for target, arguments in (
                    ((term.target, term.arguments),)
                    if isinstance(term, IRJump)
                    else (
                        (term.false_target, term.false_arguments),
                        (term.true_target, term.true_arguments),
                    )
                ):
                    target_block = next(item for item in function.blocks if item.block_id == target)
                    if len(arguments) != len(target_block.parameters):
                        raise NativeBackendError(
                            f"IR edge to block {target} has mismatched block arguments."
                        )
            elif isinstance(term, IRReturn):
                if function.return_type == "void" and term.value is not None:
                    raise NativeBackendError(
                        f"Void function '{function.name}' returns a value."
                    )
                if function.return_type != "void" and term.value is None:
                    raise NativeBackendError(
                        f"Non-void function '{function.name}' has a void return."
                    )
            elif isinstance(term, IRHalt) and function.name != "<main>":
                raise NativeBackendError("HALT is only valid in the main IR function.")

        for slot in range(function.local_count):
            if slot not in (int(item) for item in locals_):
                # An unused local slot has no runtime representation in emitted C.
                continue
        return _FunctionTypes(values=values, locals={int(key): value for key, value in locals_.items()})

    def _validate_closure_creation(
        self,
        operation: IROperation,
        value_types: dict[int, str],
        module: IRModule,
        caller: IRFunction,
    ) -> None:
        target = next((item for item in module.functions if item.name == operation.operand), None)
        if target is None:
            raise NativeBackendError(f"Closure target '{operation.operand}' does not exist.")
        if len(operation.inputs) != len(target.capture_types):
            raise NativeBackendError(f"Closure target '{target.name}' has an invalid capture count.")
        for index, (value_id, expected) in enumerate(zip(operation.inputs, target.capture_types), start=1):
            actual = value_types.get(value_id)
            if actual is not None and not _native_type_compatible(actual, expected):
                raise NativeBackendError(
                    f"Closure capture {index} for '{target.name}' has type '{actual}', expected '{expected}'."
                )
        if operation.outputs:
            declared = _parse_function_type(str(operation.outputs[0].type_name))
            if (
                declared is None
                or len(declared[0]) != len(target.parameter_types)
                or any(
                    not _native_type_compatible(actual, expected)
                    for actual, expected in zip(declared[0], target.parameter_types)
                )
                or not _native_type_compatible(target.return_type, declared[1])
            ):
                raise NativeBackendError(
                    f"Closure target '{target.name}' does not match its function type."
                )
            allowed_effects = set(
                declared[2]
                if declared[2] is not None
                else ("ConsoleWrite", "FileRead", "FileWrite", "State")
            )
            if set(target.effects) - allowed_effects:
                raise NativeBackendError(
                    f"Closure target '{target.name}' exceeds its declared effect row."
                )

    def _validate_indirect_call(
        self,
        operation: IROperation,
        value_types: dict[int, str],
        module: IRModule,
        caller: IRFunction,
    ) -> None:
        parsed = _parse_function_type(str(operation.operand))
        if parsed is None:
            raise NativeBackendError("Indirect call has an invalid function signature.")
        parameters, result, declared_effects = parsed
        if len(operation.inputs) != len(parameters) + 1:
            raise NativeBackendError("Indirect call has an invalid argument count.")
        callable_type = value_types.get(operation.inputs[0])
        if callable_type is not None and not _native_type_compatible(
            callable_type, str(operation.operand)
        ):
            raise NativeBackendError(
                "Indirect call operand type does not satisfy its function effect bound."
            )
        for index, (value_id, expected) in enumerate(zip(operation.inputs[1:], parameters), start=1):
            actual = value_types.get(value_id)
            if actual is not None and not _native_type_compatible(actual, expected):
                raise NativeBackendError(
                    f"Indirect call argument {index} has type '{actual}', expected '{expected}'."
                )
        matching_targets = [
            item for item in module.functions
            if len(item.parameter_types) == len(parameters)
            and all(
                _native_type_compatible(actual, expected)
                for actual, expected in zip(item.parameter_types, parameters)
            )
            and _native_type_compatible(item.return_type, result)
            and not (
                set(item.effects) - set(
                    declared_effects
                    if declared_effects is not None
                    else ("ConsoleWrite", "FileRead", "FileWrite", "State")
                )
            )
        ]
        if not matching_targets:
            raise NativeBackendError("Indirect call has no matching compiled function target.")
        if result != "void":
            if not operation.outputs or not _native_type_compatible(
                operation.outputs[0].type_name, result
            ):
                raise NativeBackendError("Indirect call result type does not match its signature.")
        elif operation.outputs:
            raise NativeBackendError("Void indirect call cannot define a result value.")

    def _emit_closure_adapter(
        self,
        function: IRFunction,
        adapter_name: str,
        function_name: str,
    ) -> list[str]:
        explicit = tuple(function.parameter_types)
        captures = tuple(function.capture_types)
        lines = [
            f"static rif_value {adapter_name}(size_t argument_count, const rif_value *arguments, size_t capture_count, const rif_value *captures) {{",
            "    (void)arguments;",
            "    (void)captures;",
            f"    if (argument_count != {len(explicit)} || capture_count != {len(captures)}) rif_fail(\"closure adapter arity mismatch\");",
        ]
        call_arguments = [
            _unbox_expression(type_name, f"arguments[{index}]")
            for index, type_name in enumerate(explicit)
        ]
        call_arguments.extend(
            _unbox_expression(type_name, f"captures[{index}]")
            for index, type_name in enumerate(captures)
        )
        call = f"{function_name}({', '.join(call_arguments)})"
        if function.return_type == "void":
            lines.append(f"    (void){call};")
            lines.append("    return rif_box_bool(false);")
        else:
            lines.append(f"    {_c_type(function.return_type)} result = {call};")
            lines.append(f"    return {_box_expression(function.return_type, 'result')};")
        lines.append("}")
        return lines

    def _validate_call(
        self,
        operation: IROperation,
        value_types: dict[int, str],
        module: IRModule,
        caller: IRFunction,
    ) -> None:
        from rifai.stdlib import BUILTIN_ARITIES

        name = str(operation.operand)
        user_functions = {function.name: function for function in module.functions}
        target = user_functions.get(name)
        if target is not None:
            if target.capture_types:
                raise NativeBackendError(
                    f"Function '{name}' requires an indirect closure call."
                )
            if len(operation.inputs) != target.arity:
                raise NativeBackendError(
                    f"Call to '{name}' has an invalid argument count in '{caller.name}'."
                )
            for index, (value_id, expected) in enumerate(
                zip(operation.inputs, target.parameter_types), start=1
            ):
                actual = value_types.get(value_id)
                if actual is not None and not _native_type_compatible(actual, expected):
                    raise NativeBackendError(
                        f"Argument {index} to '{name}' has type '{actual}', expected '{expected}'."
                    )
            return

        supported_builtins = {
            "abs", "min", "max", "sqrt", "round", "to_int", "to_float",
            "to_string", "contains", "starts_with", "ends_with", "substring",
            "read_text", "write_text", "file_exists",
        }
        if name not in supported_builtins or name not in BUILTIN_ARITIES:
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support call to '{name}'."
            )
        if len(operation.inputs) != BUILTIN_ARITIES[name]:
            raise NativeBackendError(
                f"Call to native builtin '{name}' has an invalid argument count."
            )
        if name in ("contains", "starts_with", "ends_with"):
            if any(value_types.get(item) != "string" for item in operation.inputs):
                raise NativeBackendUnsupported(
                    f"Native builtin '{name}' currently accepts strings only."
                )
        if name == "substring" and (
            value_types.get(operation.inputs[0]) != "string"
            or any(value_types.get(item) != "int" for item in operation.inputs[1:])
        ):
            raise NativeBackendUnsupported("Native substring expects (string, int, int).")
        if name in {"read_text", "file_exists"}:
            if not self.capability_policy.allows("FileRead"):
                raise NativeBackendUnsupported(
                    "Native call to '" + name + "' requires a FileRead capability grant."
                )
            if self.capability_policy.file_read_root is None:
                raise NativeBackendUnsupported("Native FileRead requires a scoped file_read_root.")
        if name == "write_text":
            if not self.capability_policy.allows("FileWrite"):
                raise NativeBackendUnsupported(
                    "Native call to 'write_text' requires a FileWrite capability grant."
                )
            if self.capability_policy.file_write_root is None:
                raise NativeBackendUnsupported("Native FileWrite requires a scoped file_write_root.")
        if name in {"read_text", "file_exists", "write_text"}:
            if any(value_types.get(item) != "string" for item in operation.inputs):
                raise NativeBackendUnsupported(
                    f"Native builtin '{name}' expects string arguments."
                )

    @staticmethod
    def _compute_liveness(
        function: IRFunction,
    ) -> tuple[
        dict[tuple[int, int], set[int]],
        dict[int, set[int]],
        dict[tuple[int, int], set[int]],
        dict[int, set[int]],
    ]:
        """Return live SSA values and locals immediately before each IR operation/terminator."""
        blocks = {block.block_id: block for block in function.blocks}
        all_value_uses: dict[int, set[int]] = {}
        operation_value_defs: dict[int, set[int]] = {}
        parameter_ids: dict[int, set[int]] = {}
        value_term_uses: dict[int, set[int]] = {}
        local_uses: dict[int, set[int]] = {}
        local_defs: dict[int, set[int]] = {}
        successors: dict[int, tuple[int, ...]] = {}

        for block in function.blocks:
            parameters = {item.value_id for item in block.parameters}
            all_uses: set[int] = set()
            defined_operation_values: set[int] = set()
            defined_locals: set[int] = set()
            used_locals: set[int] = set()

            for operation in block.operations:
                all_uses.update(operation.inputs)
                output_ids = {item.value_id for item in operation.outputs}
                defined_operation_values.update(output_ids)

                if operation.opcode is Opcode.LOAD_LOCAL:
                    slot = int(operation.operand)
                    if slot not in defined_locals:
                        used_locals.add(slot)
                elif operation.opcode is Opcode.STORE_LOCAL:
                    defined_locals.add(int(operation.operand))

            term = block.terminator
            direct_term_uses: set[int] = set()
            if isinstance(term, IRBranch):
                direct_term_uses.add(term.condition)
                successors[block.block_id] = (
                    term.false_target,
                    term.true_target,
                )
            elif isinstance(term, IRJump):
                successors[block.block_id] = (term.target,)
            else:
                successors[block.block_id] = ()
                if isinstance(term, IRReturn) and term.value is not None:
                    direct_term_uses.add(term.value)

            all_uses.update(direct_term_uses)
            all_value_uses[block.block_id] = all_uses
            operation_value_defs[block.block_id] = defined_operation_values
            parameter_ids[block.block_id] = parameters
            value_term_uses[block.block_id] = direct_term_uses
            local_uses[block.block_id] = used_locals
            local_defs[block.block_id] = defined_locals

        value_live_in = {block_id: set() for block_id in blocks}
        value_live_entry = {block_id: set() for block_id in blocks}
        value_live_out = {block_id: set() for block_id in blocks}
        local_live_in = {block_id: set() for block_id in blocks}
        local_live_out = {block_id: set() for block_id in blocks}

        def mapped_edge_values(source_id: int, target_id: int) -> set[int]:
            source = blocks[source_id]
            target = blocks[target_id]
            term = source.terminator
            if isinstance(term, IRJump):
                argument_sets = (term.arguments,)
            elif isinstance(term, IRBranch):
                argument_sets = tuple(
                    arguments
                    for edge_target, arguments in (
                        (term.false_target, term.false_arguments),
                        (term.true_target, term.true_arguments),
                    )
                    if edge_target == target_id
                )
            else:
                return set()
            target_live = value_live_entry[target_id]
            parameters = tuple(item.value_id for item in target.parameters)
            live = target_live.difference(parameters)
            for arguments in argument_sets:
                for index, parameter_id in enumerate(parameters):
                    if parameter_id in target_live and index < len(arguments):
                        live.add(arguments[index])
            return live

        changed = True
        while changed:
            changed = False
            for block_id in reversed(tuple(blocks)):
                next_value_out: set[int] = set()
                next_local_out: set[int] = set()
                for target_id in successors[block_id]:
                    next_value_out.update(mapped_edge_values(block_id, target_id))
                    next_local_out.update(local_live_in[target_id])

                # Entry liveness includes values defined by block parameters.
                # Those values are removed only when propagating to predecessors,
                # where the corresponding edge argument replaces the parameter.
                next_value_entry = all_value_uses[block_id].union(
                    next_value_out.difference(operation_value_defs[block_id])
                )
                next_value_in = next_value_entry.difference(parameter_ids[block_id])
                next_local_in = local_uses[block_id].union(
                    next_local_out.difference(local_defs[block_id])
                )
                if (
                    next_value_out != value_live_out[block_id]
                    or next_value_entry != value_live_entry[block_id]
                    or next_value_in != value_live_in[block_id]
                    or next_local_out != local_live_out[block_id]
                    or next_local_in != local_live_in[block_id]
                ):
                    value_live_out[block_id] = next_value_out
                    value_live_entry[block_id] = next_value_entry
                    value_live_in[block_id] = next_value_in
                    local_live_out[block_id] = next_local_out
                    local_live_in[block_id] = next_local_in
                    changed = True

        value_before_operation: dict[tuple[int, int], set[int]] = {}
        local_before_operation: dict[tuple[int, int], set[int]] = {}
        value_before_terminator: dict[int, set[int]] = {}
        local_before_terminator: dict[int, set[int]] = {}

        for block_id, block in blocks.items():
            live_values = set(value_term_uses[block_id])
            live_locals = set(local_live_out[block_id])
            for target_id in successors[block_id]:
                live_values.update(mapped_edge_values(block_id, target_id))
            value_before_terminator[block_id] = set(live_values)
            local_before_terminator[block_id] = set(live_locals)

            for operation_index in range(len(block.operations) - 1, -1, -1):
                operation = block.operations[operation_index]
                definitions = {item.value_id for item in operation.outputs}
                live_values.difference_update(definitions)
                live_values.update(operation.inputs)
                value_before_operation[(block_id, operation_index)] = set(live_values)

                if operation.opcode is Opcode.STORE_LOCAL:
                    live_locals.discard(int(operation.operand))
                elif operation.opcode is Opcode.LOAD_LOCAL:
                    live_locals.add(int(operation.operand))
                local_before_operation[(block_id, operation_index)] = set(live_locals)

        return (
            value_before_operation,
            value_before_terminator,
            local_before_operation,
            local_before_terminator,
        )


    def _emit_function(
        self,
        function: IRFunction,
        types: _FunctionTypes,
        constants: tuple[int | float | bool | str, ...],
        globals_: dict[str, str],
        function_names: dict[str, str],
        closure_names: dict[str, str],
        task_names: dict[str, str],
        actor_names: dict[str, str],
        global_types: dict[str, str],
        *,
        is_main: bool,
    ) -> list[str]:
        name = "main" if is_main else function_names[function.name]
        return_type = "int" if is_main else _c_type(function.return_type)
        if is_main:
            signature = "int main(void)"
        else:
            parameters = ", ".join(
                f"{_c_type(type_name)} arg{index}"
                for index, type_name in enumerate((*function.parameter_types, *function.capture_types))
            ) or "void"
            signature = f"static {return_type} {name}({parameters})"

        lines = [f"{signature} {{"]
        for slot, type_name in sorted(types.locals.items()):
            lines.append(
                f"    {_c_type(type_name)} l{slot} = {_zero(type_name)};"
            )
        for value_id, type_name in sorted(types.values.items()):
            lines.append(
                f"    {_c_type(type_name)} v{value_id} = {_zero(type_name)};"
            )

        for block in function.blocks:
            term = block.terminator
            edges: list[tuple[str, tuple[int, ...]]] = []
            if isinstance(term, IRJump):
                edges.append(("jump", term.arguments))
            elif isinstance(term, IRBranch):
                edges.extend(
                    (("false", term.false_arguments), ("true", term.true_arguments))
                )
            for edge_name, arguments in edges:
                target_types = self._target_parameters(function, term, edge_name)
                for index, type_name in enumerate(target_types):
                    lines.append(
                        f"    {_c_type(type_name)} e{block.block_id}_{edge_name}_{index} = {_zero(type_name)};"
                    )

        (
            value_before_operation,
            value_before_terminator,
            local_before_operation,
            local_before_terminator,
        ) = self._compute_liveness(function)

        root_slots: list[tuple[str, str]] = []
        root_kind = {
            "int": "RIF_ROOT_INT",
            "float": "RIF_ROOT_FLOAT",
            "bool": "RIF_ROOT_BOOL",
            "string": "RIF_ROOT_STRING",
        }
        local_root_indexes: dict[int, int] = {}
        value_root_indexes: dict[int, int] = {}
        global_root_indexes: dict[str, int] = {}

        for slot, type_name in sorted(types.locals.items()):
            local_root_indexes[slot] = len(root_slots)
            root_slots.append((f"&l{slot}", root_kind.get(type_name, "RIF_ROOT_OBJECT")))
        for value_id, type_name in sorted(types.values.items()):
            value_root_indexes[value_id] = len(root_slots)
            root_slots.append((f"&v{value_id}", root_kind.get(type_name, "RIF_ROOT_OBJECT")))

        # Edge-copy temporaries exist in the C frame but are never GC roots:
        # no collection safe point occurs between writing them and their target
        # block parameters.
        for block in function.blocks:
            term = block.terminator
            edges: list[tuple[str, tuple[str, ...]]] = []
            if isinstance(term, IRJump):
                edges.append(("jump", self._target_parameters(function, term, "jump")))
            elif isinstance(term, IRBranch):
                edges.append(("false", self._target_parameters(function, term, "false")))
                edges.append(("true", self._target_parameters(function, term, "true")))
            for edge_name, edge_types in edges:
                for index, type_name in enumerate(edge_types):
                    root_slots.append((
                        f"&e{block.block_id}_{edge_name}_{index}",
                        root_kind.get(type_name, "RIF_ROOT_OBJECT"),
                    ))

        if is_main:
            for global_name, type_name in sorted(global_types.items()):
                global_root_indexes[global_name] = len(root_slots)
                root_slots.append((
                    f"&{globals_[global_name]}",
                    root_kind.get(type_name, "RIF_ROOT_OBJECT"),
                ))

        lines.append("    rif_root_frame rif_frame;")
        if root_slots:
            entries = ", ".join(
                f"{{{address}, {kind}, false}}" for address, kind in root_slots
            )
            lines.append(f"    rif_root_slot rif_roots[{len(root_slots)}] = {{{entries}}};")
            root_pointer = "rif_roots"
        else:
            lines.append("    rif_root_slot rif_roots[1] = {{NULL, RIF_ROOT_FLOAT, false}};")
            root_pointer = "rif_roots"
        lines.append(
            f"    rif_enter_function(&rif_frame, {root_pointer}, {len(root_slots)}, "
            f"{'true' if is_main else 'false'});"
        )
        if self.profile_runtime:
            lines.append(f"    rif_profile_record({_c_string(function.name)}, 0);")
        if not is_main:
            for index, _ in enumerate((*function.parameter_types, *function.capture_types)):
                lines.append(f"    l{index} = arg{index};")
        else:
            lines.append("    atexit(rif_cleanup);")
            if self.profile_runtime:
                lines.append("    atexit(rif_profile_write);")
        lines.append("    goto rif_block_0;")

        def emit_step(
            live_values: set[int],
            live_locals: set[int],
            location: object | None,
        ) -> str:
            indexes = {
                local_root_indexes[slot]
                for slot in live_locals
                if slot in local_root_indexes
            }
            indexes.update(
                value_root_indexes[value_id]
                for value_id in live_values
                if value_id in value_root_indexes
            )
            indexes.update(global_root_indexes.values())
            ordered = sorted(indexes)
            line = getattr(location, "line", 0) if location is not None else 0
            column = getattr(location, "column", 0) if location is not None else 0
            profile_record = (
                f"rif_profile_record({_c_string(function.name)}, {line}); "
                if self.profile_runtime else ""
            )
            if not ordered:
                return profile_record + f"rif_step(&rif_frame, NULL, 0, {line}, {column});"
            rendered = ", ".join(str(index) for index in ordered)
            return profile_record + (
                f"rif_step(&rif_frame, (const size_t[]){{{rendered}}}, "
                f"{len(ordered)}, {line}, {column});"
            )

        for block in function.blocks:
            lines.append(f"rif_block_{block.block_id}:")
            for operation_index, operation in enumerate(block.operations):
                lines.append(
                    "    " + emit_step(
                        value_before_operation[(block.block_id, operation_index)],
                        local_before_operation[(block.block_id, operation_index)],
                        operation.location,
                    )
                )
                lines.extend(
                    "    " + line
                    for line in self._emit_operation(
                        operation,
                        types.values,
                        types.locals,
                        constants,
                        globals_,
                        function_names,
                        closure_names,
                        task_names,
                        actor_names,
                    )
                )
            term = block.terminator
            lines.append(
                "    " + emit_step(
                    value_before_terminator[block.block_id],
                    local_before_terminator[block.block_id],
                    term.location,
                )
            )
            if isinstance(term, IRJump):
                lines.extend(
                    "    " + line
                    for line in self._emit_edge(
                        function,
                        block.block_id,
                        "jump",
                        term.arguments,
                        term.target,
                    )
                )
            elif isinstance(term, IRBranch):
                lines.append(f"    if (v{term.condition}) {{")
                lines.extend(
                    "        " + line
                    for line in self._emit_edge(
                        function,
                        block.block_id,
                        "true",
                        term.true_arguments,
                        term.true_target,
                    )
                )
                lines.append("    } else {")
                lines.extend(
                    "        " + line
                    for line in self._emit_edge(
                        function,
                        block.block_id,
                        "false",
                        term.false_arguments,
                        term.false_target,
                    )
                )
                lines.append("    }")
            elif isinstance(term, IRReturn):
                if term.value is None:
                    if is_main:
                        lines.append("    return 0;")
                    else:
                        lines.append("    rif_leave_function(&rif_frame);")
                        lines.append("    return;")
                else:
                    if not is_main:
                        lines.append("    rif_leave_function(&rif_frame);")
                    lines.append(f"    return v{term.value};")
            elif isinstance(term, IRHalt):
                lines.append("    rif_actor_drain_all();")
                lines.append("    return 0;")
            else:
                raise NativeBackendError(
                    f"Unsupported terminator in '{function.name}'."
                )
        lines.append("}")
        return lines


    @staticmethod
    def _target_parameters(
        function: IRFunction,
        term: IRJump | IRBranch,
        edge_name: str,
    ) -> tuple[str, ...]:
        target_id = (
            term.target
            if isinstance(term, IRJump)
            else term.true_target if edge_name == "true" else term.false_target
        )
        for block in function.blocks:
            if block.block_id == target_id:
                return tuple(item.type_name or "" for item in block.parameters)
        raise NativeBackendError(
            f"IR function '{function.name}' references missing block {target_id}."
        )

    def _emit_edge(
        self,
        function: IRFunction,
        source_block: int,
        edge_name: str,
        arguments: tuple[int, ...],
        target_id: int,
    ) -> list[str]:
        target = next(
            (item for item in function.blocks if item.block_id == target_id),
            None,
        )
        if target is None:
            raise NativeBackendError(
                f"IR function '{function.name}' references missing block {target_id}."
            )
        if len(arguments) != len(target.parameters):
            raise NativeBackendError(
                f"IR edge to block {target_id} has mismatched argument count."
            )
        lines: list[str] = []
        for index, value_id in enumerate(arguments):
            lines.append(
                f"e{source_block}_{edge_name}_{index} = v{value_id};"
            )
        for index, parameter in enumerate(target.parameters):
            lines.append(
                f"v{parameter.value_id} = e{source_block}_{edge_name}_{index};"
            )
        lines.append(f"goto rif_block_{target_id};")
        return lines

    def _emit_operation(
        self,
        operation: IROperation,
        value_types: dict[int, str],
        local_types: dict[int, str],
        constants: tuple[int | float | bool | str, ...],
        globals_: dict[str, str],
        function_names: dict[str, str],
        closure_names: dict[str, str],
        task_names: dict[str, str],
        actor_names: dict[str, str],
    ) -> list[str]:
        opcode = operation.opcode
        inputs = operation.inputs
        output_id = operation.outputs[0].value_id if operation.outputs else None
        output_type = value_types.get(output_id) if output_id is not None else None

        if opcode is Opcode.CONSTANT:
            assignment = f"v{output_id} = {_c_constant(constants[operation.operand])};"
            if output_type == "string":
                return [assignment, f"rif_validate_string(v{output_id});"]
            return [assignment]
        if opcode is Opcode.POP:
            return ["(void)0;"]
        if opcode is Opcode.DUP:
            return [f"v{output_id} = v{inputs[0]};"]
        if opcode is Opcode.LOAD_LOCAL:
            return [f"v{output_id} = l{operation.operand};"]
        if opcode is Opcode.STORE_LOCAL:
            return [f"l{operation.operand} = v{inputs[0]};"]
        if opcode is Opcode.LOAD_GLOBAL:
            return [f"v{output_id} = {globals_[str(operation.operand)]};"]
        if opcode is Opcode.STORE_GLOBAL:
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_STATE, "State");',
                f"{globals_[str(operation.operand)]} = v{inputs[0]};",
            ]
        if opcode is Opcode.PRINT:
            source_type = value_types[inputs[0]]
            boxed = _box_expression(source_type, f"v{inputs[0]}")
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_CONSOLE_WRITE, "ConsoleWrite");',
                f"rif_print_value({boxed});",
            ]
        if opcode is Opcode.NEGATE:
            if output_type == "int":
                expression = f"rif_i_neg(v{inputs[0]})"
            elif output_type == "float":
                expression = f"rif_f_result(-v{inputs[0]})"
            else:
                raise NativeBackendUnsupported(f"Native negation does not support '{output_type}'.")
            return [f"v{output_id} = {expression};"]
        if opcode is Opcode.NOT:
            return [f"v{output_id} = !v{inputs[0]};"]

        if opcode in (
            Opcode.ADD, Opcode.SUBTRACT, Opcode.MULTIPLY,
            Opcode.DIVIDE, Opcode.MODULO,
        ):
            left_type = value_types[inputs[0]]
            right_type = value_types[inputs[1]]
            if left_type != right_type and not (
                opcode is Opcode.DIVIDE
                and left_type in _NUMERIC_TYPES
                and right_type in _NUMERIC_TYPES
            ):
                raise NativeBackendError(
                    f"Native arithmetic '{opcode.value}' has inconsistent operand types."
                )
            left, right = f"v{inputs[0]}", f"v{inputs[1]}"
            if opcode is Opcode.ADD and left_type == "string":
                expression = f"rif_str_concat({left}, {right})"
            elif left_type == "int" and opcode is Opcode.ADD:
                expression = f"rif_i_add({left}, {right})"
            elif left_type == "int" and opcode is Opcode.SUBTRACT:
                expression = f"rif_i_sub({left}, {right})"
            elif left_type == "int" and opcode is Opcode.MULTIPLY:
                expression = f"rif_i_mul({left}, {right})"
            elif left_type == "int" and opcode is Opcode.DIVIDE:
                expression = f"rif_i_div_to_float({left}, {right})"
            elif left_type == "int" and opcode is Opcode.MODULO:
                expression = f"rif_i_mod({left}, {right})"
            elif left_type == "float" and opcode is Opcode.ADD:
                expression = f"rif_f_result({left} + {right})"
            elif left_type == "float" and opcode is Opcode.SUBTRACT:
                expression = f"rif_f_result({left} - {right})"
            elif left_type == "float" and opcode is Opcode.MULTIPLY:
                expression = f"rif_f_result({left} * {right})"
            elif left_type == "float" and opcode is Opcode.DIVIDE:
                expression = f"rif_f_div({left}, {right})"
            else:
                raise NativeBackendUnsupported(
                    f"Native backend does not support {opcode.value} for '{left_type}'."
                )
            return [f"v{output_id} = {expression};"]

        if opcode in (
            Opcode.EQUAL, Opcode.NOT_EQUAL, Opcode.LESS,
            Opcode.LESS_EQUAL, Opcode.GREATER, Opcode.GREATER_EQUAL,
        ):
            left_type = value_types[inputs[0]]
            right_type = value_types[inputs[1]]
            left, right = f"v{inputs[0]}", f"v{inputs[1]}"
            if left_type != right_type:
                raise NativeBackendError(
                    f"Native comparison '{opcode.value}' has inconsistent operand types."
                )
            operators = {
                Opcode.EQUAL: "==", Opcode.NOT_EQUAL: "!=",
                Opcode.LESS: "<", Opcode.LESS_EQUAL: "<=",
                Opcode.GREATER: ">", Opcode.GREATER_EQUAL: ">=",
            }
            if left_type == "string":
                if opcode not in (Opcode.EQUAL, Opcode.NOT_EQUAL):
                    raise NativeBackendUnsupported("Native string ordering comparisons are not supported.")
                expression = f"(strcmp({left}, {right}) {operators[opcode]} 0)"
            elif left_type == "int":
                expression = f"(rif_i_cmp(&{left}, &{right}) {operators[opcode]} 0)"
            elif left_type == "float":
                expression = f"({left} {operators[opcode]} {right})"
            elif left_type == "bool":
                if opcode not in (Opcode.EQUAL, Opcode.NOT_EQUAL):
                    raise NativeBackendUnsupported("Boolean ordering comparisons are not supported.")
                expression = f"({left} {operators[opcode]} {right})"
            elif opcode in (Opcode.EQUAL, Opcode.NOT_EQUAL) and not left_type.endswith("[]"):
                left_boxed = _box_expression(left_type, left)
                right_boxed = _box_expression(right_type, right)
                comparison = f"rif_value_equal({left_boxed}, {right_boxed}, 0)"
                expression = comparison if opcode is Opcode.EQUAL else f"!({comparison})"
            else:
                raise NativeBackendUnsupported(f"Native comparison is not supported for '{left_type}'.")
            return [f"v{output_id} = {expression};"]

        if opcode in (Opcode.AND, Opcode.OR):
            operator = "&&" if opcode is Opcode.AND else "||"
            return [f"v{output_id} = (v{inputs[0]} {operator} v{inputs[1]});"]

        if opcode in (
            Opcode.ARRAY_NEW_INT, Opcode.ARRAY_NEW_FLOAT, Opcode.ARRAY_NEW_BOOL,
            Opcode.ARRAY_NEW_STRING, Opcode.ARRAY_NEW_TYPED,
        ):
            if output_type is None or not output_type.endswith("[]"):
                raise NativeBackendError("Array constructor must produce an array-typed value.")
            element_type = output_type[:-2]
            count = len(inputs)
            if opcode is Opcode.ARRAY_NEW_TYPED:
                try:
                    operand_element, count_text = str(operation.operand).rsplit("|", 1)
                    declared_count = int(count_text)
                except (ValueError, TypeError) as exc:
                    raise NativeBackendError("Malformed ARRAY_NEW_TYPED operand.") from exc
                if operand_element != element_type or declared_count != count:
                    raise NativeBackendError("ARRAY_NEW_TYPED metadata does not match its typed inputs.")
            elif type(operation.operand) is not int or operation.operand != count:
                raise NativeBackendError(f"{opcode.value} has an invalid element count.")
            lines = [f"v{output_id} = rif_array_new({_c_string(element_type)}, {count});"]
            for index, value_id in enumerate(inputs):
                boxed = _box_expression(value_types[value_id], f"v{value_id}")
                lines.append(f"rif_array_set_initial(v{output_id}, {index}, {boxed});")
            return lines

        if opcode is Opcode.ARRAY_GET:
            array_id, index_id = inputs
            index_expression = f"rif_i_to_size(v{index_id}, {_c_string('array index out of bounds')})"
            expression = f"rif_array_get(v{array_id}, {index_expression})"
            return [f"v{output_id} = {_unbox_expression(output_type or '', expression)};"]
        if opcode is Opcode.ARRAY_SET:
            array_id, index_id, value_id = inputs
            index_expression = f"rif_i_to_size(v{index_id}, {_c_string('array index out of bounds')})"
            boxed = _box_expression(value_types[value_id], f"v{value_id}")
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_STATE, "State");',
                f"rif_array_set(v{array_id}, {index_expression}, {boxed});",
            ]
        if opcode is Opcode.LENGTH:
            input_id = inputs[0]
            source_type = value_types[input_id]
            if source_type == "string":
                expression = f"rif_i_from_size(rif_utf8_length(v{input_id}))"
            elif source_type.endswith("[]"):
                expression = f"rif_i_from_size(rif_array_length(v{input_id}))"
            else:
                raise NativeBackendUnsupported(f"Native len does not support '{source_type}'.")
            return [f"v{output_id} = {expression};"]
        if opcode is Opcode.ARRAY_PUSH:
            array_id, value_id = inputs
            boxed = _box_expression(value_types[value_id], f"v{value_id}")
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_STATE, "State");',
                f"rif_array_push(v{array_id}, {boxed});",
            ]
        if opcode is Opcode.ARRAY_POP:
            array_id = inputs[0]
            expression = f"rif_array_pop(v{array_id})"
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_STATE, "State");',
                f"v{output_id} = {_unbox_expression(output_type or '', expression)};",
            ]

        if opcode is Opcode.STRUCT_NEW:
            try:
                type_name, schema_text = str(operation.operand).split("|", 1)
            except ValueError as exc:
                raise NativeBackendError("Malformed STRUCT_NEW schema.") from exc
            fields: list[tuple[str, str]] = []
            for item in _split_top_level(schema_text):
                field_name, separator, field_type = item.partition(":")
                if not separator or not field_name or not _is_native_type(field_type):
                    raise NativeBackendError("Malformed STRUCT_NEW field schema.")
                fields.append((field_name, field_type))
            names = ", ".join(_c_string(name) for name, _ in fields)
            field_types = ", ".join(_c_string(item_type) for _, item_type in fields)
            names_expression = f"(const char *const[]){{{names}}}" if fields else "NULL"
            types_expression = f"(const char *const[]){{{field_types}}}" if fields else "NULL"
            return [f"v{output_id} = rif_struct_new({_c_string(type_name)}, {len(fields)}, {names_expression}, {types_expression});"]
        if opcode is Opcode.FIELD_GET:
            expression = f"rif_struct_get(v{inputs[0]}, {_c_string(str(operation.operand))})"
            return [f"v{output_id} = {_unbox_expression(output_type or '', expression)};"]
        if opcode is Opcode.FIELD_SET:
            boxed = _box_expression(value_types[inputs[1]], f"v{inputs[1]}")
            return [
                'rif_require_capability(RIF_NATIVE_ALLOW_STATE, "State");',
                f"rif_struct_set(v{inputs[0]}, {_c_string(str(operation.operand))}, {boxed});",
            ]

        if opcode is Opcode.ENUM_NEW:
            try:
                enum_name, variants_text, variant = str(operation.operand).split("|", 2)
            except ValueError as exc:
                raise NativeBackendError("Malformed ENUM_NEW operand.") from exc
            variants = tuple(item for item in variants_text.split(",") if item)
            if variant not in variants:
                raise NativeBackendError("ENUM_NEW variant is missing from its declared variant list.")
            return [f"v{output_id} = rif_enum_new({_c_string(enum_name)}, {_c_string(variant)}, 0, NULL, NULL);"]
        if opcode is Opcode.ENUM_NEW_PAYLOAD:
            try:
                enum_name, variant, types_text = str(operation.operand).split("|", 2)
            except ValueError as exc:
                raise NativeBackendError("Malformed ENUM_NEW_PAYLOAD operand.") from exc
            payload_types = _split_top_level(types_text)
            if len(payload_types) != len(inputs):
                raise NativeBackendError("ENUM_NEW_PAYLOAD payload metadata does not match its inputs.")
            type_expression = f"(const char *const[]){{{', '.join(_c_string(item) for item in payload_types)}}}" if payload_types else "NULL"
            value_expression = f"(const rif_value[]){{{', '.join(_box_expression(value_types[value_id], f'v{value_id}') for value_id in inputs)}}}" if inputs else "NULL"
            return [f"v{output_id} = rif_enum_new({_c_string(enum_name)}, {_c_string(variant)}, {len(inputs)}, {type_expression}, {value_expression});"]
        if opcode is Opcode.ENUM_IS:
            enum_name, variant = str(operation.operand).split("|", 1)
            return [f"v{output_id} = rif_enum_is(v{inputs[0]}, {_c_string(enum_name)}, {_c_string(variant)});"]
        if opcode is Opcode.ENUM_GET:
            enum_name, variant, index_text, payload_type = str(operation.operand).split("|", 3)
            expression = f"rif_enum_get(v{inputs[0]}, {_c_string(enum_name)}, {_c_string(variant)}, {int(index_text)})"
            return [f"v{output_id} = {_unbox_expression(payload_type, expression)};"]

        if opcode is Opcode.ACTOR_NEW:
            actor_factory = actor_names.get(str(operation.operand))
            if actor_factory is None:
                raise NativeBackendUnsupported(
                    f"Native actor '{operation.operand}' is not defined in this module."
                )
            return [f"v{output_id} = {actor_factory}();"]
        if opcode in (Opcode.ACTOR_SEND, Opcode.ACTOR_ASK):
            actor_name, method_name, count_text = str(operation.operand).split("|", 2)
            argument_ids = inputs[1:]
            arguments = [
                _box_expression(value_types[value_id], f"v{value_id}")
                for value_id in argument_ids
            ]
            values = f"(const rif_value[]){{{', '.join(arguments)}}}" if arguments else "NULL"
            call = (
                f"rif_actor_ask(v{inputs[0]}, {_c_string(method_name)}, {values}, {len(arguments)})"
                if opcode is Opcode.ACTOR_ASK
                else f"rif_actor_send(v{inputs[0]}, {_c_string(method_name)}, {values}, {len(arguments)})"
            )
            if opcode is Opcode.ACTOR_SEND:
                return [f"{call};"]
            return [f"v{output_id} = {_unbox_expression(output_type or '', call)};"]

        if opcode is Opcode.TASK_SCOPE_ENTER:
            return ["rif_task_scope_enter();"]
        if opcode is Opcode.TASK_SCOPE_EXIT:
            return ["rif_task_scope_exit();"]
        if opcode is Opcode.TASK_SPAWN:
            target = str(operation.operand)
            entry = task_names.get(target)
            if entry is None:
                raise NativeBackendUnsupported(f"Native task target '{target}' is not supported.")
            arguments = [
                _box_expression(value_types[value_id], f"v{value_id}")
                for value_id in inputs
            ]
            values = f"(const rif_value[]){{{', '.join(arguments)}}}" if arguments else "NULL"
            result_type = output_type[5:-1]
            return [
                f'v{output_id} = rif_task_spawn({entry}, {values}, {len(arguments)}, {_c_string(result_type)});'
            ]
        if opcode is Opcode.TASK_AWAIT:
            handle = f"v{inputs[0]}"
            if output_id is None:
                return [f"rif_task_wait({handle});"]
            return [
                f"rif_task_wait({handle});",
                f"v{output_id} = {_unbox_expression(output_type or '', f'rif_task_result({handle})')};",
            ]
        if opcode is Opcode.TASK_CANCEL:
            return [f"rif_task_cancel(v{inputs[0]});"]

        if opcode is Opcode.MAKE_CLOSURE:
            target = str(operation.operand)
            adapter = closure_names.get(target)
            target_function = next(
                (item for item in self._active_functions if item.name == target),
                None,
            )
            if adapter is None or target_function is None:
                raise NativeBackendError(f"Missing native closure adapter for '{target}'.")
            signature = "fn(" + ",".join(target_function.parameter_types) + ")->" + target_function.return_type
            capture_values = [
                _box_expression(value_types[value_id], f"v{value_id}")
                for value_id in inputs
            ]
            captures_expression = (
                f"(const rif_value[]){{{', '.join(capture_values)}}}"
                if capture_values else "NULL"
            )
            return [
                f"v{output_id} = rif_closure_new({_c_string(signature)}, {adapter}, {len(target_function.parameter_types)}, {len(inputs)}, {captures_expression});"
            ]
        if opcode is Opcode.CALL_INDIRECT:
            signature = _native_canonical_type(str(operation.operand))
            closure_id, *argument_ids = inputs
            boxed_arguments = [
                _box_expression(value_types[value_id], f"v{value_id}")
                for value_id in argument_ids
            ]
            arguments_expression = (
                f"(const rif_value[]){{{', '.join(boxed_arguments)}}}"
                if boxed_arguments else "NULL"
            )
            call = (
                f"rif_closure_call(v{closure_id}, {_c_string(signature)}, "
                f"{len(argument_ids)}, {arguments_expression})"
            )
            if output_id is None:
                return [f"(void){call};"]
            return [f"v{output_id} = {_unbox_expression(output_type or '', call)};"]
        if opcode is Opcode.CALL:
            expression = self._call_expression(operation, value_types, function_names)
            return [f"v{output_id} = {expression};"] if output_id is not None else [f"(void){expression};"]
        raise NativeBackendUnsupported(f"Native C11 backend does not support opcode '{opcode.value}'.")

    def _call_expression(
        self,
        operation: IROperation,
        value_types: dict[int, str],
        function_names: dict[str, str],
    ) -> str:
        name = str(operation.operand)
        arguments = [f"v{value_id}" for value_id in operation.inputs]
        types = [value_types[value_id] for value_id in operation.inputs]
        if name in function_names:
            return f"{function_names[name]}({', '.join(arguments)})"
        if name == "abs":
            return f"rif_i_abs({arguments[0]})" if types[0] == "int" else f"fabs({arguments[0]})"
        if name in ("min", "max"):
            if types[0] == "int":
                return f"rif_i_{name}({arguments[0]}, {arguments[1]})"
            operator = "<" if name == "min" else ">"
            return f"(({arguments[0]} {operator} {arguments[1]}) ? {arguments[0]} : {arguments[1]})"
        if name == "sqrt":
            value = f"rif_i_to_double({arguments[0]})" if types[0] == "int" else arguments[0]
            return f"rif_sqrt({value})"
        if name == "round":
            return arguments[0] if types[0] == "int" else f"rif_i_from_double({arguments[0]}, true)"
        if name == "to_int":
            return arguments[0] if types[0] == "int" else f"rif_i_from_double({arguments[0]}, false)"
        if name == "to_float":
            return f"rif_i_to_double({arguments[0]})" if types[0] == "int" else f"((double){arguments[0]})"
        if name == "to_string":
            boxed = _box_expression(types[0], arguments[0])
            return f"rif_value_to_string({boxed})"
        if name == "contains":
            return f"rif_contains({arguments[0]}, {arguments[1]})"
        if name == "starts_with":
            return f"rif_starts_with({arguments[0]}, {arguments[1]})"
        if name == "ends_with":
            return f"rif_ends_with({arguments[0]}, {arguments[1]})"
        if name == "substring":
            return f"rif_substring({arguments[0]}, {arguments[1]}, {arguments[2]})"
        if name == "read_text":
            return f"rif_read_text({arguments[0]})"
        if name == "write_text":
            return f"rif_write_text({arguments[0]}, {arguments[1]})"
        if name == "file_exists":
            return f"rif_file_exists({arguments[0]})"
        raise NativeBackendUnsupported(f"Native C11 backend does not support call to '{name}'.")



__all__ = [
    "NativeBackendError",
    "NativeBackendUnsupported",
    "NativeBuildResult",
    "NativeCompiler",
]
