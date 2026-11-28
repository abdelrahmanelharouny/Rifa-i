"""C11 native-code backend for the scalar Rifa'i IR subset.

The backend lowers verified IR to structured C functions and control-flow labels,
then invokes an installed Clang/GCC-compatible C compiler. It never shells out
through a command string and never silently falls back to the Python VM.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

from rifai.bytecode.instructions import Opcode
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
        Opcode.CONSTANT,
        Opcode.POP,
        Opcode.DUP,
        Opcode.LOAD_LOCAL,
        Opcode.STORE_LOCAL,
        Opcode.LOAD_GLOBAL,
        Opcode.STORE_GLOBAL,
        Opcode.NEGATE,
        Opcode.NOT,
        Opcode.ADD,
        Opcode.SUBTRACT,
        Opcode.MULTIPLY,
        Opcode.DIVIDE,
        Opcode.MODULO,
        Opcode.EQUAL,
        Opcode.NOT_EQUAL,
        Opcode.LESS,
        Opcode.LESS_EQUAL,
        Opcode.GREATER,
        Opcode.GREATER_EQUAL,
        Opcode.AND,
        Opcode.OR,
        Opcode.PRINT,
        Opcode.CALL,
    }
)
_NUMERIC_TYPES = frozenset({"int", "float"})


def _c_type(type_name: str) -> str:
    mapping = {
        "int": "int64_t",
        "float": "double",
        "bool": "bool",
        "string": "const char *",
        "void": "void",
    }
    try:
        return mapping[type_name]
    except KeyError as exc:
        raise NativeBackendUnsupported(
            f"Native C11 backend does not support type '{type_name}'."
        ) from exc


def _zero(type_name: str) -> str:
    return {
        "int": "INT64_C(0)",
        "float": "0.0",
        "bool": "false",
        "string": '""',
        "void": "0",
    }[type_name]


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
    if len(encoded) > 16777216:
        raise NativeBackendUnsupported(
            "Native C11 backend string constants are limited to 16 MiB in UTF-8."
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
    if value < -(1 << 63) or value > (1 << 63) - 1:
        raise NativeBackendUnsupported(
            "Native C11 backend uses signed 64-bit integers; "
            f"constant {value} is outside that range."
        )
    if value == -(1 << 63):
        return "(INT64_MIN)"
    if value < 0:
        return f"(-INT64_C({-value}))"
    return f"INT64_C({value})"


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


_C_RUNTIME = r"""
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <inttypes.h>
#include <limits.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RIF_NATIVE_MAX_ALLOC_BYTES ((size_t)67108864)
#define RIF_NATIVE_MAX_STRING_BYTES ((size_t)16777216)

static void rif_fail(const char *message);
static size_t rif_call_depth = 0;

static void rif_enter_function(void) {
    if (rif_call_depth >= 1023) {
        rif_fail("function call-depth limit (1024) exceeded");
    }
    ++rif_call_depth;
}

static void rif_leave_function(void) {
    if (rif_call_depth == 0) {
        rif_fail("invalid native call-frame state");
    }
    --rif_call_depth;
}

static void **rif_allocations = NULL;
static size_t rif_allocation_count = 0;
static size_t rif_allocation_capacity = 0;
static size_t rif_allocated_bytes = 0;

static void rif_fail(const char *message) {
    fprintf(stderr, "Rifa'i native runtime error: %s\n", message);
    exit(70);
}

static void rif_cleanup(void) {
    for (size_t index = 0; index < rif_allocation_count; ++index) {
        free(rif_allocations[index]);
    }
    free(rif_allocations);
    rif_allocations = NULL;
    rif_allocation_count = 0;
    rif_allocation_capacity = 0;
    rif_allocated_bytes = 0;
}

static void *rif_alloc(size_t size) {
    if (size == 0) {
        size = 1;
    }
    if (size > RIF_NATIVE_MAX_ALLOC_BYTES - rif_allocated_bytes) {
        rif_fail("native string allocation limit exceeded");
    }
    void *memory = malloc(size);
    if (memory == NULL) {
        rif_fail("native memory allocation failed");
    }
    if (rif_allocation_count == rif_allocation_capacity) {
        size_t next_capacity = rif_allocation_capacity == 0
            ? 16
            : rif_allocation_capacity * 2;
        if (next_capacity < rif_allocation_capacity ||
            next_capacity > SIZE_MAX / sizeof(void *)) {
            free(memory);
            rif_fail("native allocation registry overflow");
        }
        void **next = (void **)realloc(
            rif_allocations,
            next_capacity * sizeof(void *)
        );
        if (next == NULL) {
            free(memory);
            rif_fail("native allocation registry exhausted");
        }
        rif_allocations = next;
        rif_allocation_capacity = next_capacity;
    }
    rif_allocations[rif_allocation_count++] = memory;
    rif_allocated_bytes += size;
    return memory;
}

static int64_t rif_i_add(int64_t left, int64_t right) {
    if ((right > 0 && left > INT64_MAX - right) ||
        (right < 0 && left < INT64_MIN - right)) {
        rif_fail("integer addition overflowed signed 64-bit range");
    }
    return left + right;
}

static int64_t rif_i_sub(int64_t left, int64_t right) {
    if ((right < 0 && left > INT64_MAX + right) ||
        (right > 0 && left < INT64_MIN + right)) {
        rif_fail("integer subtraction overflowed signed 64-bit range");
    }
    return left - right;
}

static int64_t rif_i_mul(int64_t left, int64_t right) {
#if defined(__GNUC__) || defined(__clang__)
    int64_t result;
    if (__builtin_mul_overflow(left, right, &result)) {
        rif_fail("integer multiplication overflowed signed 64-bit range");
    }
    return result;
#else
    if (left == 0 || right == 0) {
        return 0;
    }
    if ((left == -1 && right == INT64_MIN) ||
        (right == -1 && left == INT64_MIN)) {
        rif_fail("integer multiplication overflowed signed 64-bit range");
    }
    if (left > 0) {
        if ((right > 0 && left > INT64_MAX / right) ||
            (right < 0 && right < INT64_MIN / left)) {
            rif_fail("integer multiplication overflowed signed 64-bit range");
        }
    } else {
        if ((right > 0 && left < INT64_MIN / right) ||
            (right < 0 && left < INT64_MAX / right)) {
            rif_fail("integer multiplication overflowed signed 64-bit range");
        }
    }
    return left * right;
#endif
}

static int64_t rif_i_div(int64_t left, int64_t right) {
    if (right == 0) {
        rif_fail("division by zero");
    }
    if (left == INT64_MIN && right == -1) {
        rif_fail("integer division overflowed signed 64-bit range");
    }
    return left / right;
}

static int64_t rif_i_mod(int64_t left, int64_t right) {
    if (right == 0) {
        rif_fail("modulo by zero");
    }
    if (left == INT64_MIN && right == -1) {
        return 0;
    }
    int64_t remainder = left % right;
    if (remainder != 0 && ((remainder < 0) != (right < 0))) {
        remainder += right;
    }
    return remainder;
}

static int64_t rif_i_neg(int64_t value) {
    if (value == INT64_MIN) {
        rif_fail("integer negation overflowed signed 64-bit range");
    }
    return -value;
}

static int64_t rif_i_abs(int64_t value) {
    if (value == INT64_MIN) {
        rif_fail("absolute value overflowed signed 64-bit range");
    }
    return value < 0 ? -value : value;
}

static double rif_f_result(double value) {
    if (!isfinite(value)) {
        rif_fail("floating-point result is not finite");
    }
    return value;
}

static double rif_f_div(double left, double right) {
    if (right == 0.0) {
        rif_fail("division by zero");
    }
    return rif_f_result(left / right);
}

static int64_t rif_double_to_i64(double value) {
    if (!isfinite(value) || value < -0x1p63 || value >= 0x1p63) {
        rif_fail("float-to-int conversion is outside signed 64-bit range");
    }
    return (int64_t)value;
}

static int64_t rif_round_to_i64(double value) {
    if (!isfinite(value)) {
        rif_fail("round expects a finite float");
    }
    return rif_double_to_i64(nearbyint(value));
}

static double rif_sqrt(double value) {
    if (value < 0.0) {
        rif_fail("sqrt expects a non-negative value");
    }
    return rif_f_result(sqrt(value));
}

static const char *rif_str_concat(const char *left, const char *right) {
    size_t left_length = strlen(left);
    size_t right_length = strlen(right);
    if (right_length > SIZE_MAX - left_length - 1) {
        rif_fail("string concatenation length overflow");
    }
    size_t string_length = left_length + right_length;
    if (string_length > RIF_NATIVE_MAX_STRING_BYTES) {
        rif_fail("string length limit (16777216 bytes) exceeded");
    }
    size_t length = string_length + 1;
    char *result = (char *)rif_alloc(length);
    memcpy(result, left, left_length);
    memcpy(result + left_length, right, right_length + 1);
    return result;
}

static const char *rif_to_string_i64(int64_t value) {
    int length = snprintf(NULL, 0, "%" PRId64, value);
    if (length < 0) {
        rif_fail("could not format integer as string");
    }
    char *result = (char *)rif_alloc((size_t)length + 1);
    (void)snprintf(result, (size_t)length + 1, "%" PRId64, value);
    return result;
}

static const char *rif_to_string_f64(double value) {
    if (!isfinite(value)) {
        rif_fail("cannot format a non-finite float");
    }
    char buffer[64];
    int length = snprintf(buffer, sizeof(buffer), "%.17g", value);
    if (length < 0 || (size_t)length >= sizeof(buffer)) {
        rif_fail("could not format float as string");
    }
    bool has_fraction = false;
    for (int index = 0; index < length; ++index) {
        if (buffer[index] == '.' || buffer[index] == 'e' || buffer[index] == 'E') {
            has_fraction = true;
            break;
        }
    }
    if (!has_fraction) {
        buffer[length++] = '.';
        buffer[length++] = '0';
        buffer[length] = '\0';
    }
    char *result = (char *)rif_alloc((size_t)length + 1);
    memcpy(result, buffer, (size_t)length + 1);
    return result;
}

static const char *rif_to_string_bool(bool value) {
    return value ? "true" : "false";
}

static bool rif_contains(const char *source, const char *needle) {
    return strstr(source, needle) != NULL;
}

static bool rif_starts_with(const char *source, const char *prefix) {
    size_t length = strlen(prefix);
    return strncmp(source, prefix, length) == 0;
}

static bool rif_ends_with(const char *source, const char *suffix) {
    size_t source_length = strlen(source);
    size_t suffix_length = strlen(suffix);
    return suffix_length <= source_length &&
        memcmp(source + source_length - suffix_length, suffix, suffix_length) == 0;
}

static void rif_print_i64(int64_t value) {
    (void)printf("%" PRId64 "\n", value);
}

static void rif_print_f64(double value) {
    if (!isfinite(value)) {
        rif_fail("cannot print a non-finite float");
    }
    char buffer[64];
    int length = snprintf(buffer, sizeof(buffer), "%.17g", value);
    if (length < 0 || (size_t)length >= sizeof(buffer)) {
        rif_fail("could not format float for output");
    }
    bool has_fraction = false;
    for (int index = 0; index < length; ++index) {
        if (buffer[index] == '.' || buffer[index] == 'e' || buffer[index] == 'E') {
            has_fraction = true;
            break;
        }
    }
    if (has_fraction) {
        (void)printf("%s\n", buffer);
    } else {
        (void)printf("%s.0\n", buffer);
    }
}

static void rif_print_bool(bool value) {
    (void)printf("%s\n", value ? "true" : "false");
}

static void rif_print_string(const char *value) {
    (void)printf("%s\n", value);
}
"""


class NativeCompiler:
    """Emit C11 from scalar IR and compile it to a standalone native executable.

    Native integers are signed 64-bit values. The implementation traps overflow
    instead of inheriting C's undefined signed-overflow behavior. Arrays, nominal
    values, payload enums, and file-I/O capabilities remain VM-only in this
    initial target and produce explicit unsupported-feature diagnostics.
    """

    def __init__(self, *, compile_timeout: int = 120) -> None:
        if type(compile_timeout) is not int or compile_timeout < 1:
            raise ValueError("compile_timeout must be a positive integer.")
        self.compile_timeout = compile_timeout

    def emit_c(self, module: IRModule) -> str:
        """Validate and lower an IR module to portable C11 source."""
        if not isinstance(module, IRModule):
            raise TypeError("module must be an IRModule.")
        validation = IRVerifier().verify(module)
        if not validation.is_valid:
            raise NativeBackendError(
                "Native backend requires verified IR: "
                + "; ".join(validation.diagnostics[:5])
            )
        function_map = {function.name: function for function in module.functions}
        if len(function_map) != len(module.functions):
            raise NativeBackendError("IR module contains duplicate function names.")

        function_types = {
            function.name: self._analyze_function(module, function)
            for function in (module.main, *module.functions)
        }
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
        constants = tuple(module.constants)

        source: list[str] = [
            "/* Generated by Rifa'i Native C11 Backend. Do not edit. */",
            _C_RUNTIME,
        ]
        for name in sorted(globals_):
            source.append(
                f"static {_c_type(globals_[name])} {global_names[name]} = "
                f"{_zero(globals_[name])};"
            )
        if globals_:
            source.append("")

        for function in module.functions:
            types = function_types[function.name]
            parameters = ", ".join(
                f"{_c_type(type_name)} arg{index}"
                for index, type_name in enumerate(function.parameter_types)
            ) or "void"
            source.append(
                f"static {_c_type(function.return_type)} "
                f"{function_names[function.name]}({parameters});"
            )
        if module.functions:
            source.append("")

        for function in module.functions:
            source.extend(
                self._emit_function(
                    function,
                    function_types[function.name],
                    constants,
                    global_names,
                    function_names,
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
        if type_name not in _SUPPORTED_TYPES - {"void"}:
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support {subject} '{name}' "
                f"with type '{type_name}'."
            )
        existing = mapping.get(name)
        if existing is not None and existing != type_name:
            raise NativeBackendError(
                f"Conflicting native types for {subject} '{name}': "
                f"'{existing}' and '{type_name}'."
            )
        mapping[name] = type_name

    def _analyze_function(
        self,
        module: IRModule,
        function: IRFunction,
    ) -> _FunctionTypes:
        if function.return_type not in _SUPPORTED_TYPES:
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support return type "
                f"'{function.return_type}' in '{function.name}'."
            )
        if len(function.parameter_types) != function.arity:
            raise NativeBackendError(
                f"Function '{function.name}' has inconsistent parameter metadata."
            )
        if any(item not in _SUPPORTED_TYPES - {"void"} for item in function.parameter_types):
            raise NativeBackendUnsupported(
                f"Native C11 backend does not support parameter types in '{function.name}'."
            )

        values: dict[int, str] = {}
        locals_: dict[int, str] = {}

        def add_value(value_id: int, type_name: str | None) -> None:
            if type_name not in _SUPPORTED_TYPES - {"void"}:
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
        for index, type_name in enumerate(function.parameter_types):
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
            if len(operation.inputs) != target.arity:
                raise NativeBackendError(
                    f"Call to '{name}' has an invalid argument count in '{caller.name}'."
                )
            for index, (value_id, expected) in enumerate(
                zip(operation.inputs, target.parameter_types), start=1
            ):
                actual = value_types.get(value_id)
                if actual is not None and actual != expected:
                    raise NativeBackendError(
                        f"Argument {index} to '{name}' has type '{actual}', expected '{expected}'."
                    )
            return

        supported_builtins = {
            "abs", "min", "max", "sqrt", "round", "to_int", "to_float",
            "to_string", "contains", "starts_with", "ends_with",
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

    def _emit_function(
        self,
        function: IRFunction,
        types: _FunctionTypes,
        constants: tuple[int | float | bool | str, ...],
        globals_: dict[str, str],
        function_names: dict[str, str],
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
                for index, type_name in enumerate(function.parameter_types)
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

        max_edge_values = max(
            (len(block.parameters) for block in function.blocks),
            default=0,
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

        if not is_main:
            lines.append("    rif_enter_function();")
            for index, _ in enumerate(function.parameter_types):
                lines.append(f"    l{index} = arg{index};")
        if is_main:
            lines.append("    atexit(rif_cleanup);")
        lines.append("    goto rif_block_0;")

        for block in function.blocks:
            lines.append(f"rif_block_{block.block_id}:")
            for operation in block.operations:
                lines.extend(
                    "    " + line
                    for line in self._emit_operation(
                        operation,
                        types.values,
                        types.locals,
                        constants,
                        globals_,
                        function_names,
                    )
                )
            term = block.terminator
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
                        lines.append("    rif_leave_function();")
                        lines.append("    return;")
                else:
                    if not is_main:
                        lines.append("    rif_leave_function();")
                    lines.append(f"    return v{term.value};")
            elif isinstance(term, IRHalt):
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
    ) -> list[str]:
        opcode = operation.opcode
        inputs = operation.inputs
        output_id = operation.outputs[0].value_id if operation.outputs else None
        output_type = value_types.get(output_id) if output_id is not None else None

        if opcode is Opcode.CONSTANT:
            value = constants[operation.operand]
            return [f"v{output_id} = {_c_constant(value)};"]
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
            return [f"{globals_[str(operation.operand)]} = v{inputs[0]};"]
        if opcode is Opcode.PRINT:
            source_type = value_types[inputs[0]]
            helper = {
                "int": "rif_print_i64",
                "float": "rif_print_f64",
                "bool": "rif_print_bool",
                "string": "rif_print_string",
            }[source_type]
            return [f"{helper}(v{inputs[0]});"]
        if opcode is Opcode.NEGATE:
            if output_type == "int":
                return [f"v{output_id} = rif_i_neg(v{inputs[0]});"]
            return [f"v{output_id} = rif_f_result(-v{inputs[0]});"]
        if opcode is Opcode.NOT:
            return [f"v{output_id} = !v{inputs[0]};"]
        if opcode in (
            Opcode.ADD,
            Opcode.SUBTRACT,
            Opcode.MULTIPLY,
            Opcode.DIVIDE,
            Opcode.MODULO,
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
                expression = f"rif_f_div((double){left}, (double){right})"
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
            Opcode.EQUAL,
            Opcode.NOT_EQUAL,
            Opcode.LESS,
            Opcode.LESS_EQUAL,
            Opcode.GREATER,
            Opcode.GREATER_EQUAL,
        ):
            left_type = value_types[inputs[0]]
            right_type = value_types[inputs[1]]
            left, right = f"v{inputs[0]}", f"v{inputs[1]}"
            operator = {
                Opcode.EQUAL: "==",
                Opcode.NOT_EQUAL: "!=",
                Opcode.LESS: "<",
                Opcode.LESS_EQUAL: "<=",
                Opcode.GREATER: ">",
                Opcode.GREATER_EQUAL: ">=",
            }[opcode]
            if left_type != right_type:
                raise NativeBackendError(
                    f"Native comparison '{opcode.value}' has inconsistent operand types."
                )
            if left_type == "string":
                if opcode not in (Opcode.EQUAL, Opcode.NOT_EQUAL):
                    raise NativeBackendUnsupported(
                        "Native string ordering comparisons are not supported."
                    )
                expression = f"(strcmp({left}, {right}) {operator} 0)"
            elif left_type in _NUMERIC_TYPES or left_type == "bool":
                expression = f"({left} {operator} {right})"
            else:
                raise NativeBackendUnsupported(
                    f"Native comparison is not supported for '{left_type}'."
                )
            return [f"v{output_id} = {expression};"]
        if opcode in (Opcode.AND, Opcode.OR):
            operator = "&&" if opcode is Opcode.AND else "||"
            return [f"v{output_id} = (v{inputs[0]} {operator} v{inputs[1]});"]
        if opcode is Opcode.CALL:
            return [
                f"v{output_id} = {self._call_expression(operation, value_types, function_names)};"
            ] if output_id is not None else [
                f"(void){self._call_expression(operation, value_types, function_names)};"
            ]
        raise NativeBackendUnsupported(
            f"Native C11 backend does not support opcode '{opcode.value}'."
        )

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
            return (
                f"rif_i_abs({arguments[0]})"
                if types[0] == "int"
                else f"fabs({arguments[0]})"
            )
        if name in ("min", "max"):
            operator = "<" if name == "min" else ">"
            return f"(({arguments[0]} {operator} {arguments[1]}) ? {arguments[0]} : {arguments[1]})"
        if name == "sqrt":
            return f"rif_sqrt((double){arguments[0]})"
        if name == "round":
            return (
                arguments[0]
                if types[0] == "int"
                else f"rif_round_to_i64({arguments[0]})"
            )
        if name == "to_int":
            return (
                arguments[0]
                if types[0] == "int"
                else f"rif_double_to_i64({arguments[0]})"
            )
        if name == "to_float":
            return f"((double){arguments[0]})"
        if name == "to_string":
            if types[0] == "string":
                return arguments[0]
            helper = {
                "int": "rif_to_string_i64",
                "float": "rif_to_string_f64",
                "bool": "rif_to_string_bool",
            }[types[0]]
            return f"{helper}({arguments[0]})"
        if name == "contains":
            return f"rif_contains({arguments[0]}, {arguments[1]})"
        if name == "starts_with":
            return f"rif_starts_with({arguments[0]}, {arguments[1]})"
        if name == "ends_with":
            return f"rif_ends_with({arguments[0]}, {arguments[1]})"
        raise NativeBackendUnsupported(
            f"Native C11 backend does not support call to '{name}'."
        )


__all__ = [
    "NativeBackendError",
    "NativeBackendUnsupported",
    "NativeBuildResult",
    "NativeCompiler",
]
