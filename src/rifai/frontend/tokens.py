"""Token definitions for the Rifa'i language."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Final

LiteralValue = int | float | str | bool | None


class TokenType(str, Enum):
    """All lexical token types recognized by the Rifa'i Lexer."""

    # Structural
    EOF = "EOF"

    # Identifiers and literals
    IDENTIFIER = "IDENTIFIER"
    INTEGER = "INTEGER"
    FLOAT = "FLOAT"
    STRING = "STRING"

    # Keywords — declarations and control flow
    FN = "FN"
    LET = "LET"
    RETURN = "RETURN"
    IF = "IF"
    ELSE = "ELSE"
    WHILE = "WHILE"
    FOR = "FOR"
    IN = "IN"
    BREAK = "BREAK"
    CONTINUE = "CONTINUE"
    PRINT = "PRINT"
    IMPORT = "IMPORT"
    STRUCT = "STRUCT"
    ENUM = "ENUM"
    TRAIT = "TRAIT"
    IMPL = "IMPL"
    MATCH = "MATCH"
    TASK = "TASK"
    SCOPE = "SCOPE"
    SPAWN = "SPAWN"
    AWAIT = "AWAIT"
    CANCEL = "CANCEL"
    ACTOR = "ACTOR"
    STATE = "STATE"
    SEND = "SEND"
    ASK = "ASK"

    # Keywords — boolean literals
    TRUE = "TRUE"
    FALSE = "FALSE"

    # Keywords — static type specifiers
    TYPE_INT = "TYPE_INT"
    TYPE_FLOAT = "TYPE_FLOAT"
    TYPE_BOOL = "TYPE_BOOL"
    TYPE_STRING = "TYPE_STRING"
    TYPE_VOID = "TYPE_VOID"

    # Keywords — logical operators
    AND = "AND"
    OR = "OR"
    NOT = "NOT"

    # Operators
    PLUS = "PLUS"
    MINUS = "MINUS"
    STAR = "STAR"
    SLASH = "SLASH"
    MODULO = "MODULO"
    ASSIGN = "ASSIGN"
    EQUAL_EQUAL = "EQUAL_EQUAL"
    BANG_EQUAL = "BANG_EQUAL"
    BANG = "BANG"
    QUESTION = "QUESTION"
    LESS = "LESS"
    LESS_EQUAL = "LESS_EQUAL"
    GREATER = "GREATER"
    GREATER_EQUAL = "GREATER_EQUAL"

    # Delimiters
    LEFT_PAREN = "LEFT_PAREN"
    RIGHT_PAREN = "RIGHT_PAREN"
    LEFT_BRACE = "LEFT_BRACE"
    RIGHT_BRACE = "RIGHT_BRACE"
    LEFT_BRACKET = "LEFT_BRACKET"
    RIGHT_BRACKET = "RIGHT_BRACKET"
    COLON = "COLON"
    DOUBLE_COLON = "DOUBLE_COLON"
    SEMICOLON = "SEMICOLON"
    COMMA = "COMMA"
    DOT = "DOT"
    ARROW = "ARROW"
    FAT_ARROW = "FAT_ARROW"


KEYWORDS: Final[dict[str, TokenType]] = {
    "fn": TokenType.FN,
    "let": TokenType.LET,
    "return": TokenType.RETURN,
    "if": TokenType.IF,
    "else": TokenType.ELSE,
    "while": TokenType.WHILE,
    "for": TokenType.FOR,
    "in": TokenType.IN,
    "break": TokenType.BREAK,
    "continue": TokenType.CONTINUE,
    "true": TokenType.TRUE,
    "false": TokenType.FALSE,
    "print": TokenType.PRINT,
    "import": TokenType.IMPORT,
    "struct": TokenType.STRUCT,
    "enum": TokenType.ENUM,
    "trait": TokenType.TRAIT,
    "impl": TokenType.IMPL,
    "match": TokenType.MATCH,
    "task": TokenType.TASK,
    "scope": TokenType.SCOPE,
    "spawn": TokenType.SPAWN,
    "await": TokenType.AWAIT,
    "cancel": TokenType.CANCEL,
    "actor": TokenType.ACTOR,
    "state": TokenType.STATE,
    "send": TokenType.SEND,
    "ask": TokenType.ASK,
    "int": TokenType.TYPE_INT,
    "float": TokenType.TYPE_FLOAT,
    "bool": TokenType.TYPE_BOOL,
    "string": TokenType.TYPE_STRING,
    "void": TokenType.TYPE_VOID,
    "and": TokenType.AND,
    "or": TokenType.OR,
    "not": TokenType.NOT,
}


@dataclass(frozen=True, slots=True)
class Token:
    """Immutable lexical token with exact source coordinates."""

    token_type: TokenType
    lexeme: str
    literal: LiteralValue
    line: int
    column: int
    start_offset: int
    end_offset: int

    def __str__(self) -> str:
        base = f"{self.line}:{self.column} {self.token_type.name} {self.lexeme!r}"
        if self.literal is not None:
            return f"{base} literal={self.literal!r}"
        return base
