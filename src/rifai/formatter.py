"""Parser-validated, deterministic source formatter for Rifa'i."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Sequence

from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.frontend.tokens import Token, TokenType


@dataclass(frozen=True, slots=True)
class FormatError(ValueError):
    """Raised when source cannot be safely formatted without changing its syntax."""

    diagnostics: tuple[object, ...]

    def __str__(self) -> str:
        return "Rifa'i source contains lexical or syntax errors."


@dataclass(frozen=True, slots=True)
class _Piece:
    text: str
    token_type: TokenType | None = None
    comment: bool = False


_WORD_TYPES = {
    TokenType.IDENTIFIER, TokenType.INTEGER, TokenType.FLOAT, TokenType.STRING,
    TokenType.FN, TokenType.LET, TokenType.RETURN, TokenType.IF, TokenType.ELSE,
    TokenType.WHILE, TokenType.FOR, TokenType.IN, TokenType.BREAK, TokenType.CONTINUE,
    TokenType.PRINT, TokenType.IMPORT, TokenType.STRUCT, TokenType.ENUM,
    TokenType.TRAIT, TokenType.IMPL, TokenType.MATCH, TokenType.TASK, TokenType.SCOPE,
    TokenType.SPAWN, TokenType.AWAIT, TokenType.CANCEL, TokenType.ACTOR, TokenType.SEND,
    TokenType.ASK, TokenType.TRUE, TokenType.FALSE, TokenType.TYPE_INT,
    TokenType.TYPE_FLOAT, TokenType.TYPE_BOOL, TokenType.TYPE_STRING,
    TokenType.TYPE_VOID, TokenType.AND, TokenType.OR, TokenType.NOT,
}
_BINARY_TYPES = {
    TokenType.PLUS, TokenType.MINUS, TokenType.STAR, TokenType.SLASH,
    TokenType.MODULO, TokenType.ASSIGN, TokenType.EQUAL_EQUAL,
    TokenType.BANG_EQUAL, TokenType.LESS, TokenType.LESS_EQUAL,
    TokenType.GREATER, TokenType.GREATER_EQUAL, TokenType.ARROW,
    TokenType.FAT_ARROW, TokenType.AND, TokenType.OR,
}


def _pieces(source: str, tokens: Sequence[Token]) -> list[_Piece]:
    by_offset = {item.start_offset: item for item in tokens if item.token_type is not TokenType.EOF}
    output: list[_Piece] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if source.startswith("//", index):
            end = index
            while end < len(source) and source[end] not in "\r\n":
                end += 1
            output.append(_Piece(source[index:end], comment=True))
            index = end
            continue
        token = by_offset.get(index)
        if token is None:
            # A successful lexer/parser pass should make this unreachable. Keep
            # unknown characters verbatim rather than silently deleting source.
            output.append(_Piece(char))
            index += 1
            continue
        output.append(_Piece(token.lexeme, token.token_type))
        index = token.end_offset
    return output


def format_source(source: str) -> str:
    """Return canonical Rifa'i formatting; reject invalid syntax instead of guessing."""
    if not isinstance(source, str):
        raise TypeError("source must be a string.")
    lexed = Lexer(source).scan_tokens()
    if lexed.has_errors:
        raise FormatError(lexed.diagnostics)
    parsed = Parser(lexed.tokens).parse()
    if parsed.has_errors:
        raise FormatError(parsed.diagnostics)

    pieces = _pieces(source, lexed.tokens)
    output: list[str] = []
    line: list[str] = []
    indent = 0
    paren_depth = 0
    previous: TokenType | None = None

    def start() -> None:
        if not line:
            line.extend("    " * indent)

    def trim() -> None:
        while line and line[-1] in (" ", "\t"):
            line.pop()

    def space() -> None:
        start()
        if line and line[-1] not in (" ", "\t"):
            line.append(" ")

    def emit(value: str) -> None:
        start()
        line.extend(value)

    def has_content() -> bool:
        return any(char not in (" ", "\t") for char in line)

    def finish() -> None:
        if has_content():
            output.append("".join(line).rstrip())
        line.clear()

    for position, piece in enumerate(pieces):
        if piece.comment:
            if has_content():
                space()
            emit(piece.text)
            finish()
            previous = None
            continue

        current = piece.token_type
        if current is None:
            emit(piece.text)
            previous = None
            continue

        if current is TokenType.RIGHT_BRACE:
            if has_content():
                finish()
            indent = max(0, indent - 1)
            start()
            emit("}")
            next_piece = pieces[position + 1] if position + 1 < len(pieces) else None
            if next_piece is not None and next_piece.token_type is TokenType.ELSE:
                space()
            else:
                finish()
            previous = current
            continue

        if current is TokenType.LEFT_BRACE:
            if has_content():
                space()
            emit("{")
            finish()
            indent += 1
            previous = current
            continue

        if current is TokenType.SEMICOLON:
            trim()
            emit(";")
            if paren_depth:
                space()
            else:
                finish()
            previous = current
            continue

        if current is TokenType.COMMA:
            trim()
            emit(",")
            space()
            previous = current
            continue

        if current is TokenType.COLON:
            trim()
            emit(":")
            space()
            previous = current
            continue

        if current is TokenType.DOUBLE_COLON or current is TokenType.DOT:
            trim()
            emit(piece.text)
            previous = current
            continue

        if current is TokenType.LEFT_PAREN:
            if previous in {TokenType.IF, TokenType.WHILE, TokenType.FOR, TokenType.MATCH}:
                space()
            emit("(")
            paren_depth += 1
            previous = current
            continue

        if current is TokenType.RIGHT_PAREN:
            trim()
            emit(")")
            paren_depth = max(0, paren_depth - 1)
            previous = current
            continue

        if current is TokenType.LEFT_BRACKET:
            emit("[")
            previous = current
            continue

        if current is TokenType.RIGHT_BRACKET:
            trim()
            emit("]")
            previous = current
            continue

        if current is TokenType.QUESTION:
            trim()
            emit("?")
            previous = current
            continue

        if current in _BINARY_TYPES:
            unary_minus = current is TokenType.MINUS and (
                previous is None or previous in {
                    TokenType.LEFT_PAREN, TokenType.LEFT_BRACKET, TokenType.COMMA,
                    TokenType.COLON, TokenType.ASSIGN, TokenType.PLUS,
                    TokenType.MINUS, TokenType.STAR, TokenType.SLASH,
                    TokenType.MODULO, TokenType.EQUAL_EQUAL, TokenType.BANG_EQUAL,
                    TokenType.LESS, TokenType.LESS_EQUAL, TokenType.GREATER,
                    TokenType.GREATER_EQUAL, TokenType.ARROW, TokenType.FAT_ARROW,
                }
            )
            if not unary_minus:
                trim()
                space()
            emit(piece.text)
            if not unary_minus:
                space()
            previous = current
            continue

        if current in _WORD_TYPES:
            if previous in _WORD_TYPES or previous in {
                TokenType.RIGHT_PAREN, TokenType.RIGHT_BRACKET, TokenType.RIGHT_BRACE,
            }:
                space()
            emit(piece.text)
            previous = current
            continue

        emit(piece.text)
        previous = current

    finish()
    if not output:
        return ""
    return "\n".join(output) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rifai-fmt", description="Format a Rifa'i source file.")
    parser.add_argument("file", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Exit non-zero when formatting changes are needed.")
    group.add_argument("--write", action="store_true", help="Rewrite the input file in place.")
    group.add_argument("-o", "--output", type=Path, help="Write formatted source to this path.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        source = args.file.read_text(encoding="utf-8")
        formatted = format_source(source)
    except OSError as exc:
        print(f"[io] {args.file}: {exc}", file=sys.stderr)
        return 1
    except FormatError as exc:
        for diagnostic in exc.diagnostics:
            print(diagnostic.format(str(args.file)), file=sys.stderr)
        return 1

    if args.check:
        if formatted != source:
            print(f"Would reformat: {args.file}", file=sys.stderr)
            return 1
        print(f"Already formatted: {args.file}")
        return 0
    destination = args.file if args.write else args.output
    if destination is None:
        sys.stdout.write(formatted)
        return 0
    try:
        destination.write_text(formatted, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[io] {destination}: {exc}", file=sys.stderr)
        return 1
    print(f"Formatted: {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
