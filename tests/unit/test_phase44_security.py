from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import json
import random

from rifai import ArrayValue, BytecodeSerializer, BytecodeVerifier, Compiler, VirtualMachine
from rifai.bytecode.serializer import BytecodeFormatError
from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.lsp import read_message, serve
from rifai.json_limits import JSONNestingError, MAX_JSON_NESTING, enforce_json_nesting_limit
from rifai.vm.dap import DAPProtocolError, RifaIDebugAdapter
from rifai.vm.machine import MAX_RUNTIME_VALUE_NESTING


def _parse(source: str):
    return Parser(Lexer(source).scan_tokens().tokens).parse()


def test_parser_reports_deep_parentheses_without_host_recursion_error() -> None:
    source = "print(" + "(" * 240 + "1" + ")" * 240 + ");"
    result = _parse(source)

    assert result.has_errors
    assert any("Maximum parser nesting depth" in item.message for item in result.diagnostics)


def test_parser_reports_deep_unary_chains_without_host_recursion_error() -> None:
    source = "print(" + "not " * 240 + "true);"
    result = _parse(source)

    assert result.has_errors
    assert any("Maximum parser nesting depth" in item.message for item in result.diagnostics)


def test_parser_reports_deep_generic_types_without_host_recursion_error() -> None:
    nested_type = "Box<" * 180 + "int" + ">" * 180
    result = _parse(
        f"fn consume(value: {nested_type}) -> int {{ return 1; }}"
    )

    assert result.has_errors
    assert any("Maximum parser nesting depth" in item.message for item in result.diagnostics)


def test_parser_reports_deep_blocks_without_host_recursion_error() -> None:
    source = (
        "fn nested() -> void { "
        + "if (true) { " * 160
        + "print(1); "
        + "} " * 160
        + "}"
    )
    result = _parse(source)

    assert result.has_errors
    assert any("Maximum parser nesting depth" in item.message for item in result.diagnostics)


def test_verifier_rejects_extremely_deep_type_metadata_after_round_trip() -> None:
    compilation = Compiler().compile(
        "fn identity(value: int) -> int { return value; } print(identity(42));"
    )
    assert compilation.is_success and compilation.module is not None
    original = compilation.module.functions[0]
    hostile_type = "int" + "[]" * 4_000
    hostile_function = replace(original, parameter_types=(hostile_type,))
    hostile_module = replace(compilation.module, functions=(hostile_function,))

    encoded = BytecodeSerializer.to_bytes(hostile_module)
    decoded = BytecodeSerializer.from_bytes(encoded)
    validation = BytecodeVerifier().verify(decoded)

    assert not validation.is_valid
    assert any("parameter" in item.message.lower() or "type" in item.message.lower()
               for item in validation.diagnostics)


def test_vm_nested_runtime_value_validation_has_a_depth_limit() -> None:
    value: object = 42
    nested_type = "int"
    for _ in range(MAX_RUNTIME_VALUE_NESTING + 16):
        value = ArrayValue(element_type=nested_type, items=[value])
        nested_type += "[]"

    assert not VirtualMachine._matches_type(value, nested_type)


def test_lsp_rejects_excessively_nested_json_and_recovers_for_next_message() -> None:
    nested = "[" * 1_400 + "0" + "]" * 1_400
    payload = (
        '{"jsonrpc":"2.0","id":7,"method":"initialize","params":'
        + nested
        + "}"
    ).encode("utf-8")
    follow_up = '{"jsonrpc":"2.0","id":8,"method":"unknown-method","params":{}}'.encode("utf-8")
    framed = (
        f"Content-Length: {len(payload)}\\r\\n\\r\\n".encode("ascii")
        + payload
        + f"Content-Length: {len(follow_up)}\\r\\n\\r\\n".encode("ascii")
        + follow_up
    )
    output = BytesIO()

    assert serve(BytesIO(framed), output) == 0
    responses = BytesIO(output.getvalue())
    parse_error_body = read_message(responses)
    follow_up_body = read_message(responses)
    assert parse_error_body is not None and follow_up_body is not None
    parse_error = json.loads(parse_error_body.decode("utf-8"))
    follow_up_response = json.loads(follow_up_body.decode("utf-8"))
    assert parse_error["error"]["code"] == -32700
    assert follow_up_response["id"] == 8
    assert follow_up_response["error"]["code"] == -32601


def test_dap_rejects_excessively_nested_json_before_decoding() -> None:
    nested = "[" * 1_400 + "0" + "]" * 1_400
    payload = (
        '{"seq":1,"type":"request","command":"initialize","arguments":'
        + nested
        + "}"
    ).encode("utf-8")
    framed = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
    adapter = RifaIDebugAdapter(BytesIO(framed), BytesIO())

    try:
        adapter._read_message()
    except DAPProtocolError as exc:
        assert "nesting exceeds the limit" in str(exc)
    else:
        raise AssertionError("Deeply nested DAP JSON unexpectedly decoded.")

def test_json_depth_guard_enforces_exact_boundary() -> None:
    accepted = "[" * MAX_JSON_NESTING + "0" + "]" * MAX_JSON_NESTING
    rejected = "[" * (MAX_JSON_NESTING + 1) + "0" + "]" * (MAX_JSON_NESTING + 1)
    enforce_json_nesting_limit(accepted)

    try:
        enforce_json_nesting_limit(rejected)
    except JSONNestingError:
        pass
    else:
        raise AssertionError("JSON one level above the nesting limit was accepted.")


def test_json_depth_guard_ignores_brackets_and_escaped_quotes_inside_strings() -> None:
    payload = json.dumps(
        {"text": 'brackets []{} plus quotes " and backslashes \\' * 20}
    )
    enforce_json_nesting_limit(payload)


def test_deterministic_source_fuzz_corpus_never_escapes_parser_diagnostics() -> None:
    generator = random.Random(0x44_2026)
    alphabet = "abcXYZ0123(){}[];,:<>+-=*/!\\\"' \n"
    for _ in range(160):
        source = "".join(
            generator.choice(alphabet)
            for _ in range(generator.randrange(0, 180))
        )
        tokens = Lexer(source).scan_tokens()
        parsed = Parser(tokens.tokens).parse()
        assert isinstance(parsed.has_errors, bool)


def test_deterministic_bytecode_mutation_corpus_is_rejected_or_verifiable() -> None:
    compilation = Compiler().compile(
        "fn identity(value: int) -> int { return value; } print(identity(42));"
    )
    assert compilation.is_success and compilation.module is not None
    original = BytecodeSerializer.to_bytes(compilation.module)
    generator = random.Random(0xB17C0DE)

    for _ in range(192):
        mutated = bytearray(original)
        for _ in range(generator.randint(1, 4)):
            offset = generator.randrange(len(mutated))
            mutated[offset] ^= 1 << generator.randrange(8)
        try:
            decoded = BytecodeSerializer.from_bytes(bytes(mutated))
        except BytecodeFormatError:
            continue
        BytecodeVerifier().verify(decoded)

    for length in (0, 1, len(original) // 2, len(original) - 1):
        try:
            BytecodeSerializer.from_bytes(original[:length])
        except BytecodeFormatError:
            pass
        else:
            raise AssertionError("A truncated bytecode payload unexpectedly decoded.")
