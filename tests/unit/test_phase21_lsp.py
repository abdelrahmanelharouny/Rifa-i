from __future__ import annotations

import pytest

from rifai.lsp import LanguageServer, RpcError, _position_at


def _open(server: LanguageServer, source: str) -> str:
    uri = "file:///workspace/phase21.rif"
    server.handle_notification(
        "textDocument/didOpen",
        {"textDocument": {"uri": uri, "version": 1, "text": source}},
    )
    return uri


def _params(uri: str, source: str, needle: str) -> dict:
    return {
        "textDocument": {"uri": uri},
        "position": _position_at(source, source.index(needle)),
    }


def test_lsp_advertises_formatting_code_actions_and_rename() -> None:
    server = LanguageServer()
    caps = server.handle_request("initialize", {})["capabilities"]
    assert caps["documentFormattingProvider"] is True
    assert caps["codeActionProvider"]["codeActionKinds"] == ["quickfix"]
    assert caps["renameProvider"]["prepareProvider"] is True


def test_lsp_completion_includes_structs_enums_and_recursive_array_types() -> None:
    source = (
        "struct Point { x: int }\n"
        "enum Status { Ready, Busy }\n"
        "let value: int = 1;\n"
    )
    server = LanguageServer()
    uri = _open(server, source)
    result = server.handle_request(
        "textDocument/completion",
        {"textDocument": {"uri": uri}, "position": {"line": 2, "character": 0}},
    )
    labels = {item["label"] for item in result["items"]}
    assert "Point" in labels
    assert "Status" in labels
    assert "int[][]" in labels


def test_lsp_formatting_returns_a_whole_document_edit() -> None:
    source = "fn add(a:int,b:int)->int{return a+b;}\n"
    server = LanguageServer()
    uri = _open(server, source)
    edits = server.handle_request("textDocument/formatting", {"textDocument": {"uri": uri}})
    assert len(edits) == 1
    assert "fn add(a: int, b: int) -> int {" in edits[0]["newText"]


def test_lsp_semantic_rename_updates_declaration_and_references() -> None:
    source = "fn add(value: int) -> int { return value; }\nprint(add(2));\n"
    server = LanguageServer()
    uri = _open(server, source)
    params = _params(uri, source, "add(2)")
    prepared = server.handle_request("textDocument/prepareRename", params)
    assert prepared["placeholder"] == "add"
    renamed = server.handle_request("textDocument/rename", {**params, "newName": "sum"})
    edits = renamed["changes"][uri]
    assert len(edits) == 2
    assert all(item["newText"] == "sum" for item in edits)


def test_lsp_rename_rejects_reserved_names_and_collisions() -> None:
    source = (
        "fn target(value: int) -> int { return value; }\n"
        "fn existing(value: int) -> int { return value; }\n"
        "print(target(1));\n"
    )
    server = LanguageServer()
    uri = _open(server, source)
    params = _params(uri, source, "target(1)")
    with pytest.raises(RpcError):
        server.handle_request("textDocument/rename", {**params, "newName": "fn"})
    with pytest.raises(RpcError):
        server.handle_request("textDocument/rename", {**params, "newName": "existing"})


def test_lsp_missing_semicolon_quick_fix_inserts_at_diagnostic_position() -> None:
    source = "let answer: int = 42\n"
    server = LanguageServer()
    uri = _open(server, source)
    notifications = server.take_notifications()
    diagnostics = notifications[0]["params"]["diagnostics"]
    assert diagnostics and "Expected ';'" in diagnostics[0]["message"]
    actions = server.handle_request(
        "textDocument/codeAction",
        {
            "textDocument": {"uri": uri},
            "range": diagnostics[0]["range"],
            "context": {"diagnostics": diagnostics},
        },
    )
    assert len(actions) == 1
    assert actions[0]["title"] == "Insert missing semicolon"
    assert actions[0]["edit"]["changes"][uri][0]["newText"] == ";"
