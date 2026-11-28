from __future__ import annotations

from pathlib import Path

import pytest

from rifai.compiler import Compiler
from rifai.frontend.ast_nodes import ImportDeclaration
from rifai.frontend.lexer import Lexer
from rifai.frontend.parser import Parser
from rifai.vm import ArrayValue, HeapStatistics, StructValue, VirtualMachine
from rifai.vm.heap import ManagedHeap


def _compile(source: str, source_name: Path):
    result = Compiler(optimize=False).compile(source, source_name=str(source_name))
    assert result.is_success, result.diagnostics
    assert result.module is not None
    return result


def test_parser_accepts_module_aliases_and_visibility_modifiers():
    source = 'import "geometry" as geo;\npub fn visible() -> int { return 1; }\nprivate struct Hidden { value: int }\n'
    lexical = Lexer(source).scan_tokens()
    assert not lexical.has_errors, lexical.diagnostics
    parsed = Parser(lexical.tokens).parse()
    assert not parsed.has_errors, parsed.diagnostics
    assert isinstance(parsed.program.declarations[0], ImportDeclaration)
    assert parsed.program.declarations[0].alias == "geo"
    assert parsed.program.declarations[1].visibility == "public"
    assert parsed.program.declarations[2].visibility == "private"


def test_aliased_package_supports_namespaces_types_values_and_visibility(tmp_path: Path):
    package = tmp_path / "geometry"
    package.mkdir()
    (package / "__init__.rif").write_text(
        "pub fn double(value: int) -> int { return value * 2; }\n"
        "private fn secret() -> int { return 99; }\n"
        "pub let ORIGIN: int = 10;\n"
        "private fn local_value() -> int { return ORIGIN; }\n"
        "pub fn origin() -> int { return local_value(); }\n"
        "pub struct Point { x: int, y: int }\n"
        "pub enum Status { Ready, Done }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = (
        'import "geometry" as geo;\n'
        "print(geo::double(21));\n"
        "let point: geo::Point = geo::Point(4, 5);\n"
        "print(point.x + point.y);\n"
        "let status: geo::Status = geo::Status.Ready;\n"
        "print(status == geo::Status.Ready);\n"
        "print(geo::origin());\n"
        "print(geo::ORIGIN);\n"
    )
    main.write_text(source, encoding="utf-8")
    execution = VirtualMachine().execute(_compile(source, main).module)
    assert execution.output == ("42", "9", "true", "10", "10")


def test_private_module_declarations_are_not_importable(tmp_path: Path):
    (tmp_path / "secure.rif").write_text(
        "private fn secret() -> int { return 7; }\n"
        "pub fn public_value() -> int { return 42; }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = 'import "secure.rif" as secure;\nprint(secure::secret());\n'
    main.write_text(source, encoding="utf-8")
    result = Compiler(optimize=False).compile(source, source_name=str(main))
    assert not result.is_success
    assert any("secret" in item.message or "unresolved" in item.message.lower() for item in result.diagnostics)


def test_two_aliased_modules_have_independent_private_scopes(tmp_path: Path):
    (tmp_path / "left.rif").write_text(
        "private fn helper() -> int { return 20; }\n"
        "pub fn value() -> int { return helper(); }\n",
        encoding="utf-8",
    )
    (tmp_path / "right.rif").write_text(
        "private fn helper() -> int { return 22; }\n"
        "pub fn value() -> int { return helper(); }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = (
        'import "left.rif" as left;\n'
        'import "right.rif" as right;\n'
        "print(left::value() + right::value());\n"
    )
    main.write_text(source, encoding="utf-8")
    execution = VirtualMachine().execute(_compile(source, main).module)
    assert execution.output == ("42",)


def test_aliased_module_can_resolve_its_own_aliased_dependency(tmp_path: Path):
    (tmp_path / "base.rif").write_text(
        "pub fn answer() -> int { return 42; }\n",
        encoding="utf-8",
    )
    (tmp_path / "facade.rif").write_text(
        'import "base.rif" as base;\n'
        "pub fn answer() -> int { return base::answer(); }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = 'import "facade.rif" as api;\nprint(api::answer());\n'
    main.write_text(source, encoding="utf-8")
    execution = VirtualMachine().execute(_compile(source, main).module)
    assert execution.output == ("42",)


def test_legacy_unaliased_imports_remain_compatible(tmp_path: Path):
    (tmp_path / "models.rif").write_text(
        "struct User { name: string }\n"
        'fn greeting(name: string) -> string { return "Hello " + name; }\n',
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = (
        'import "models.rif";\n'
        'let user = User("Ada");\n'
        "print(greeting(user.name));\n"
    )
    main.write_text(source, encoding="utf-8")
    execution = VirtualMachine().execute(_compile(source, main).module)
    assert execution.output == ("Hello Ada",)


def test_package_directory_import_prefers_init_module(tmp_path: Path):
    package = tmp_path / "maths"
    package.mkdir()
    (package / "__init__.rif").write_text(
        "pub fn add(a: int, b: int) -> int { return a + b; }\n",
        encoding="utf-8",
    )
    main = tmp_path / "main.rif"
    source = 'import "maths" as maths;\nprint(maths::add(2, 3));\n'
    main.write_text(source, encoding="utf-8")
    execution = VirtualMachine().execute(_compile(source, main).module)
    assert execution.output == ("5",)


def test_managed_heap_tracks_alias_graphs_and_reclaims_unreachable_cycles():
    first = StructValue("Node", {"links": "Node[]"}, {})
    links = ArrayValue("Node", [first])
    first.fields["links"] = links
    heap = ManagedHeap(threshold=100)
    heap.track(first, ())
    heap.track(links, (first,))
    assert heap.statistics().allocations == 2
    assert heap.collect(()) == 2
    stats = heap.statistics()
    assert isinstance(stats, HeapStatistics)
    assert stats.reclaimed_objects == 2
    assert stats.live_objects == 0


def test_vm_collects_unreachable_cycles_and_reports_heap_counters():
    source = """struct Node { links: Node[] }
fn make_cycle() -> void {
    let node = Node([]);
    push(node.links, node);
}
make_cycle();
let values: int[] = [1, 2, 3];
print(len(values));
"""
    compiled = Compiler(optimize=False).compile(source)
    assert compiled.is_success, compiled.diagnostics
    execution = VirtualMachine(gc_threshold=1).execute(compiled.module)
    assert execution.output == ("3",)
    assert execution.heap_statistics is not None
    assert execution.heap_statistics.allocations >= 2
    assert execution.heap_statistics.collections >= 1
    assert execution.heap_statistics.reclaimed_objects >= 2


def test_vm_heap_collection_can_be_disabled_and_threshold_is_validated():
    source = "let values: int[] = [1, 2]; print(len(values));"
    compiled = Compiler(optimize=False).compile(source)
    assert compiled.is_success, compiled.diagnostics
    execution = VirtualMachine(gc_enabled=False).execute(compiled.module)
    assert execution.output == ("2",)
    assert execution.heap_statistics is not None
    assert execution.heap_statistics.collections == 0
    with pytest.raises(ValueError, match="gc_threshold"):
        VirtualMachine(gc_threshold=0)
