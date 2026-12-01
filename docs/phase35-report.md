# Phase 35 — Generalized Iterator Protocol

## Summary

Phase 35 replaces array-only parsing of `for-in` with a type-directed iterator protocol. Arrays remain supported with their previous source syntax and behavior. Other values can participate by explicitly implementing the `Iterator` trait.

## Language surface

Traits can declare associated types:

```rif
trait Iterator {
    type Item;
    fn has_next(self: Self) -> bool;
    fn next(self: Self) -> Self::Item;
}
```

Each implementation binds every associated type and supplies the required methods:

```rif
struct Counter {
    current: int,
    end: int,
}

impl Iterator for Counter {
    type Item = int;

    fn has_next(self: Counter) -> bool {
        return self.current < self.end;
    }

    fn next(self: Counter) -> int {
        let value: int = self.current;
        self.current = self.current + 1;
        return value;
    }
}
```

The source-level loop is unchanged:

```rif
for (value in Counter(1, 4)) {
    print(value);
}
```

## Compiler behavior

- The parser keeps `for-in` as a dedicated AST node until generic specialization knows the concrete source type.
- Array sources are lowered to the existing index-based loop.
- Non-array sources must implement the visible `Iterator` trait and bind its `Item` associated type.
- `Self::Item` in trait methods is substituted using the implementation's associated-type binding before method signature validation and static method lowering.
- Iterator loops evaluate the source expression once, test `has_next()` before each item, and call `next()` once per entered iteration.
- Generated method calls are statically resolved to ordinary functions. No dynamic dispatch, iterator-specific bytecode opcodes, or VM/native runtime changes are required.
- Generic functions constrained by `T: Iterator` receive concrete iterator types through the existing monomorphization process.
- Existing array loops, nested arrays, `break`, and `continue` remain supported.

## Standard library

The new `@std/iter` module exports:

- `Iterator`, with associated type `Item` and the `has_next` / `next` contract.
- `range(start, end)`, an ascending half-open integer range `[start, end)`.
- `chars(text)`, a Unicode-code-point iterator over strings.

`has_next()` must be observational and must not consume an item. Calling `next()` when `has_next()` is false violates the iterator contract.

## Validation

The Phase 35 test suite covers standard and user-defined iterators, multiple associated item types, generic iterator functions, Unicode text, source-expression single evaluation, loop control, compile-time rejection of invalid contracts and sources, array compatibility, and VM/native parity.

CI additionally compiles, runs, and inspects `examples/phase35_iterators.rif`. The exact final test counts and workflow run are recorded after the Phase 35 pull request checks complete.
