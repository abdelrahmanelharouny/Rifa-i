# Phase 33 — Advanced Traits & Method Dispatch

## Objective

Extend the Phase 30 compile-time marker-trait system into a method-bearing trait model. Traits describe required operations and can provide reusable default implementations. Concrete types opt in through checked implementation blocks. Calls use receiver syntax and resolve to ordinary functions before the IR and bytecode backends run.

## Language surface

### Trait contracts

A trait can declare required methods with a terminating semicolon and default methods with a body. Every method's first parameter is the receiver, written as self: Self.

```rif
trait Renderable {
    fn render(self: Self) -> string;

    fn describe(self: Self) -> string {
        return "Rendered: " + self.render();
    }
}
```

### Implementations

An implementation block provides all required methods, may override defaults, and must match declared parameter and return types. The implementation receiver uses the target's concrete type.

```rif
struct Point { x: int, y: int, }

impl Renderable for Point {
    fn render(self: Point) -> string {
        return to_string(self.x + self.y);
    }
}
```

The legacy marker form remains valid:

```rif
trait Marker {}
impl Marker for Point;
```

### Method calls and generic bounds

Receiver calls use value.method(arguments). The compiler inserts the receiver as argument zero and resolves the concrete implementation during generic specialization.

```rif
fn describe<T: Renderable>(value: T) -> string {
    return value.describe();
}

let point = Point(20, 22);
print(point.render());
print(describe(point));
```

A trait may be imported through a module alias and referenced in an implementation and a generic bound, for example impl contracts::Renderable for Point and T: contracts::Renderable.

## Static dispatch design

Method calls are desugared during compile-time generic specialization into normal FunctionCallExpression nodes targeting deterministic synthetic function names. The receiver is evaluated once and passed as the first explicit argument. Default method bodies are instantiated per concrete trait implementation after replacing Self with the implementation target.

No runtime method lookup, trait object, vtable, bytecode opcode, VM object, or native ABI extension is introduced. The IR, bytecode v8, Python VM, and C11 backend all continue to use the existing direct-call path. This gives a single dispatch model shared by both execution backends.

## Validation rules

- A trait method's first parameter must be named self and typed Self.
- An implementation method's first parameter must be named self and typed as the concrete implementation target.
- Every required method must be implemented; default methods may be inherited or overridden.
- Implementations must match method parameter types and return type.
- Duplicate implementations, duplicate method declarations/definitions, undeclared implementation methods, unknown traits or target types, and ambiguous same-name methods for one concrete receiver are rejected.
- User traits remain valid generic bounds. A type argument must explicitly implement each required trait.
- Generic nominal instances may have concrete implementations, such as Box<int>.
- Generic methods declared inside traits or implementation blocks are not supported in this phase.
- Runtime trait objects and dynamic dispatch are intentionally not introduced.
- The existing enum constructor syntax, including payload and generic enum cases, is preserved.

## Compiler integration

The AST now represents method signatures (including optional default bodies), impl methods, and receiver method calls. Parser recovery, AST labels, frontend exports, module name rewriting, aliased trait references, and the source formatter understand the new nodes.

The generic specializer:
1. Collects and validates trait declarations and implementations.
2. Replaces Self with the concrete implementation type.
3. Lowers each required/default implementation into a typed synthetic function.
4. Builds a receiver-type/method-name dispatch table.
5. Resolves method calls after generic type arguments are known.
6. Emits standard function calls for the existing semantic analyzer, IR, bytecode, VM, and native compiler.

## Regression coverage

The Phase 33 test module covers required and default methods, default overrides, generic trait bounds, generic nominal targets, receiver single-evaluation semantics, missing and mismatched implementations, duplicate and undeclared methods, missing bounds, ambiguous methods, aliased module imports, generic/non-generic enum constructor compatibility, formatter stability, and native/VM output parity.

The examples directory includes examples/phase33_advanced_traits.rif, and CI executes it as a compile/run smoke test.

## Compatibility and versioning

- Package version: 0.34.0.
- Bytecode format remains v8. Traits and method dispatch are resolved before bytecode generation, so no serialized runtime metadata or version bump is needed.
- Phase 30 marker-trait declarations and implementation syntax remain backward-compatible.
- Existing named functions, closures, enum constructors, generic functions, module aliasing, and both execution backends keep their established representation.

## Validation

Pull request [#34](https://github.com/abdelrahmanelharouny/Rifa-i/pull/34) CI passed on commit `e9c4cf02008041be2852e319aa4cbbbe510878d9`.

- Linux, Python 3.11: **533 passed** in 17.19 seconds.
- Windows native runtime and Win32 file-capability suite: **29 passed** in 22.28 seconds.
- Phase 33 CLI smoke: `rifai check`, `rifai run`, and `rifai inspect` all passed; output was `42` and `Rendered: 42`, and inspection confirmed bytecode v8.
- The complete repository test suite and both platform jobs passed.

Workflow run: [46672656709](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46672656709).
