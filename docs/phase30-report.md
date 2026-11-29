# Phase 30 — Advanced Language Evolution

## Delivered

### User-defined marker traits

Rifa'i now supports compile-time marker traits:

    trait Renderable {}
    struct Point { x: int, }
    impl Renderable for Point;

    fn preserve<T: Renderable>(value: T) -> T {
        return value;
    }

The generic specializer collects trait declarations and implementations before
checking generic declarations, so declaration order does not affect conformance.
It rejects duplicate traits, duplicate implementations, unknown traits,
unknown implementation targets, and generic instantiations that do not satisfy
the requested marker constraints. Conformance is compile-time only and does
not add runtime dispatch or change bytecode.

Phase 30 traits are marker traits, not method-bearing interfaces. Method
signatures, default methods, and dynamic dispatch are not part of this release.

### Array for-in iteration

The new syntax:

    let values: int[] = [10, 20, 30];
    for (value in values) {
        print(value);
    }

is lowered by the parser into the existing verified for-loop AST. The iterable
expression is evaluated once, iteration uses the array's immediate element
type, and the existing loop CFG preserves break and continue behavior. Nested
arrays and arrays of nominal values are covered by tests. Non-array values
fail static analysis rather than reaching the VM.

### Structured Result values

The new @std/result module exposes generic Result<T, E> with Ok(T) and
Err(E) variants, plus is_ok, is_err, unwrap_or, and error_or.
Callers can use exhaustive match to inspect and propagate typed errors.
This builds on the existing generic enum and pattern-matching machinery and
does not introduce hidden exception unwinding.

## Compatibility

- Bytecode format remains v7.
- No new VM opcodes are required.
- Existing C-style for loops retain their existing syntax and semantics.
- The standard library module is shipped as source and adds no runtime
  third-party dependency.
- Package version is 0.31.0.

## Tests

The new tests cover array iteration with continue/break, single evaluation of
the iterable expression, nested and nominal element types, rejection of
non-arrays, custom trait conformance and negative cases, generic nominal trait
implementations, and the Result standard-library API.

Run:

    python -m pytest tests/unit/test_phase30_iterators.py tests/unit/test_phase30_language_evolution.py -q
    python -m pytest -q

## Explicit scope boundary

Lexically capturing first-class closures, method-bearing traits, dynamic trait
dispatch, implicit exception propagation (?) and try/catch are not
implemented by this phase. The Result module uses explicit typed matching.
Closure conversion requires a callable runtime representation and verified
indirect-call semantics; it should be designed as a dedicated follow-up rather
than approximated with non-capturing syntax that looks like a full closure
implementation.
