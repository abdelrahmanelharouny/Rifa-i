# Phase 20 — Advanced Module System & Managed Runtime

## Objective

Complete the source-module design left open by Phase 15 and define a stable runtime object/lifetime contract before a future native backend. Preserve source compatibility for existing unaliased imports and keep bytecode v7 unchanged.

## Module system

- Added optional import aliases: `import "geometry" as geo;`.
- Added qualified symbol syntax using `alias::name` in function calls, values, type annotations, generic type applications, enum constructors, and match patterns.
- Added explicit `pub` / `public` and `private` declaration modifiers for functions, structs, enums, and module-level variables.
- Kept declarations public by default to preserve existing Phase 15 import behavior.
- Added module-local symbol rewriting. Imported declarations receive deterministic internal identifiers derived from their root-relative module path, preventing helper/type/global name collisions between modules.
- Kept private declarations visible inside their own module while excluding them from the export table used by importers.
- Kept unaliased imports as a compatibility mode; public symbols enter the importing module's unqualified namespace. Ambiguous unqualified imports are diagnosed by producing unresolved bindings; aliases provide deterministic disambiguation.
- Added package directory resolution through sibling `.rif` files, `__init__.rif`, and `mod.rif`.
- Retained canonical path deduplication, dependency-first ordering, cycle detection, symlink/path confinement, and graph/source-size limits.

## Runtime memory contract

- Primitive scalar values use value semantics.
- Arrays and structs are mutable identity/reference values. Assignment, function arguments, returns, and nested values preserve identity and aliasing.
- Enums are immutable tagged values; enum payloads can retain references to arrays or structs.
- The root set consists of VM globals, active call-frame locals, and operand-stack values.
- Array elements, struct fields, and enum payloads are traced as graph edges.
- Added a VM heap tracker for compound allocations with threshold-based reachability collection and an end-of-execution collection point.
- Seeded host-supplied compound values passed through initial globals.
- Added immutable per-execution HeapStatistics on ExecutionResult.
- Added `gc_threshold` and `gc_enabled` VM controls.

The compiler remains hosted in Python. The heap tracker provides a stable language-level root/edge model, VM allocation accounting, and deterministic collection points, while physical storage and cycle reclamation remain the responsibility of Python's garbage collector. This avoids pretending that the Python implementation owns a separate native allocator. A future native backend must implement an allocator/collector that honors the same object identity, root set, graph edges, and observable aliasing rules.

## Compatibility

- No bytecode instructions or serialized fields changed.
- Bytecode v1-v7 compatibility is unaffected.
- Existing unaliased imports retain their original source syntax and public-by-default behavior.
- Existing primitive, array, struct, enum, generic, debugger, and LSP behavior remains on the same compiler/VM pipeline.

## Validation

The Phase 20 test module covers aliases, visibility, package imports, per-module helper isolation, transitive aliased dependencies, legacy unaliased imports, managed heap cycle reachability, VM collection counters, and configurable collection behavior. The full pre-existing suite remains the regression gate.
