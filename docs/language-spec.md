# Rifa'i Language Specification (Bytecode v11 — Phase 56)

Rifa'i (.rif) is a statically typed, block-structured language compiled through verified typed IR. The source compiler emits portable stack bytecode v11 for the reference Python-hosted VM; the optional Native C11 target compiles the supported subset of verified IR directly into a standalone executable. Phase 54 adds inferred closed effect rows and host-controlled capabilities; Phase 55 adds scope-owned tasks and deterministic cooperative scheduling in the Python VM; Phase 56 adds isolated actors, compiler-checked Sendable transfers, and bounded deterministic mailbox scheduling in the Python VM. Bytecode compatibility is versioned separately: the serializer, verifier, and VM read versions 1–11 while preserving each historical schema.

## 1. Lexical structure

Source files are UTF-8 .rif files. LF and CRLF line endings are supported. Coordinates are one-based. Whitespace is ignored; // starts a line comment. Identifiers match ASCII letters/underscores followed by ASCII letters, digits, or underscores, and are case-sensitive.

Reserved keywords include import, struct, enum, trait, impl, actor, send, ask, task, scope, spawn, await, cancel, fn, let, return, if, else, while, for, break, continue, match, print, true, false, int, float, bool, string, void, and, or, and not. The identifier `state` is contextual syntax only inside actor declarations; elsewhere it remains an ordinary identifier. Standard-library function names are reserved and cannot be declared as variables, parameters, functions, or nominal types.

Integer literals contain decimal digits; floats have digits on both sides of a decimal point. Double-quoted strings support escaped quote, backslash, newline, tab, and carriage return.

## 2. Types and declarations

Primitive types are int, float, bool, and string. void is valid only as a function return type. A concrete value type may be a primitive, a declared struct, a declared enum, or an array of another concrete value type. Homogeneous arrays support any such non-void element type and may be nested: int[], Point[], Box<int>[], int[][], and Box<string>[][] are valid examples.

Local declarations may be explicitly annotated or inferred from a non-void initializer:

~~~rif
let count: int = 3;
let greeting = "Hello";
let scores = [10, 20, 30];
~~~

Inference is exact; there are no implicit numeric conversions. Empty array literals still need a declared array type, because an unannotated empty array has no element type to infer. void expressions cannot initialize variables.

### Structs

A struct declares a nominal record with a non-empty, ordered set of fields:

~~~rif
struct User {
    name: string,
    age: int
}

let user = User("Ada", 36);
print(user.name);
user.age = user.age + 1;
~~~

Construction is positional and must supply exactly one argument per field in declaration order. Every value is checked against its declared field type. Fields can be read with value.field and assigned with value.field = expression;. Unknown fields and mismatched field assignments are static errors.

Structs are reference values: assignment and parameter passing copy the reference, not the record. Updating a field through one alias is visible through other aliases. Struct equality is not defined; compare individual fields explicitly. Nested struct fields and primitive array fields are allowed.

### Algebraic enums

An enum declares a non-empty set of uniquely named variants. Each variant may be a unit case or carry an ordered tuple of typed payload values:

~~~rif
enum Status { Ready, Running, Failed }
enum Result { Ok(int), Error(string), Pair(int, string), Empty }

let current: Status = Status.Ready;
let answer: Result = Result.Ok(42);
let failure = Result.Error("offline");
~~~

Unit variants use `EnumName.Variant`; payload variants use `EnumName.Variant(value, ...)`. Payload arity and each payload type are checked statically. Enum values are immutable tagged values whose payload tuple follows declaration order. Assignment and function calls preserve the enum value. Equality/inequality is supported only between values of the same enum type.

### Exhaustive pattern matching

The `match` expression selects an arm using the active enum variant. Patterns name the enum and variant, and may bind each payload position to a new arm-local variable. A final wildcard `_` covers any remaining cases:

~~~rif
fn describe(result: Result) -> string {
    return match (result) {
        Result.Ok(value) => "value=" + to_string(value),
        Result.Error(message) => "error=" + message,
        Result.Pair(value, label) => label + to_string(value),
        Result.Empty => "empty",
    };
}

let summary = match (Result.Ok(7)) {
    Result.Ok(value) => to_string(value),
    _ => "not successful",
};
~~~

Every enum variant must be covered by an unguarded arm unless a final unguarded wildcard is present. Guarded arms do not contribute to exhaustiveness, even when their guard is a constant `true`; an unguarded arm covers its variant and makes later arms for that variant unreachable. Duplicate unguarded arms, an unguarded wildcard before the final arm, mismatched enum names, unknown variants, incorrect payload binding counts, and arm result-type mismatches are compile-time errors. All arms must return the same non-void type. Payload bindings exist only inside their arm. Matching a non-enum value is rejected. Match expressions can be nested and used in declarations, returns, arguments, and other expressions. Guard syntax and evaluation order are specified in Section 13.

## 3. Modules and imports

A module may be imported by path, by alias, or as a package:

~~~rif
import "models/user.rif";
import "geometry" as geo;
import "@vector-tools" as vectors;
import "@std/math" as math;

let point: geo::Point = geo::Point(3, 4);
print(geo::area(point));
print(vectors::magnitude_squared(point));
print(math::square_int(7));
~~~

A qualified name uses the form `alias::symbol`. The alias is local to the importing module. Functions, structs, enums, and module-level variables in imported modules receive deterministic internal symbol identities; their implementation details do not collide with names in other imported modules. Each module has its own declaration namespace. Imported module declarations can refer to their own declarations without qualification.

Top-level declarations are public by default to preserve the original import behavior. Prefix a function, struct, enum, or module-level variable with `private` to hide it from importers, or with `pub` / `public` to state that it is part of the module's public interface:

~~~rif
pub fn area(point: Point) -> int { return point.x * point.y; }
private fn normalize(value: int) -> int { return value; }
~~~

A private declaration remains usable inside its declaring module but cannot be resolved through a module alias or an unqualified import. Imports without aliases remain supported and bring public declarations into the importing module's unqualified namespace. If two unaliased dependencies export the same symbol, an unqualified use is ambiguous; qualify the symbol through an alias to disambiguate it.

A legacy relative import may name a .rif file, a package directory, or a path without the .rif suffix. It checks a sibling `name.rif`, then `name/__init__.rif`, then `name/mod.rif`. Relative source imports remain confined to the project root (the nearest ancestor containing `rifai.toml`, or the source directory when no manifest exists).

The package manager reserves two import roots. `@package-name` resolves the package entry declared by `[package].entry` in `rifai_packages/package-name/rifai.toml`; `@package-name/submodule` resolves a file or package directory below that installed package. `@std/module-name` resolves the bundled source module under the language's standard library. These imports can be aliased and namespaced exactly like ordinary source modules. Package installation and version selection happen before compilation through `rifai pkg install`; the compiler does not download dependencies.

All resolved paths must remain inside their permitted project, package, or standard-library root. Parent-directory segments, absolute paths, missing files, symlink escapes, import cycles, duplicate aliases, more than 128 distinct modules, and combined module text larger than 5 MiB are rejected. Each canonical source file is loaded once and dependencies are processed before importers.

Import compilation requires a real source-file path. Calling Compiler.compile() on in-memory text containing imports without a source_name is rejected. The CLI check, compile, run, and debug workflows supply that path.

## 4. Functions, scopes, and control flow

### Generic functions, explicit type arguments, and bounds

Functions may declare one or more type parameters. A type parameter can have one or more built-in capability bounds, joined with `+`:

~~~rif
fn identity<T>(value: T) -> T {
    return value;
}

fn add<T: Addable>(left: T, right: T) -> T {
    return left + right;
}

fn first<T: ArrayElement>(items: T[]) -> T {
    return items[0];
}

let number = identity(42);          // inferred type argument
let greeting = identity<string>("hello"); // explicit type argument
let total = add(4, 5);
let head = first([10, 20, 30]);
~~~

Type arguments are normally inferred by unifying the declared parameter types with actual argument types. Multiple parameters using the same type variable must agree. Explicit type arguments are accepted at call sites as `function<T, U>(...)`; they are useful when an argument does not provide enough information, such as an empty array. Every type argument must resolve to a known, non-void concrete type. Generic parameters still need to appear in a parameter type, so type variables that cannot be inferred from a call are rejected at declaration time.

The supported built-in bounds are:

| Bound | Types that satisfy it |
|---|---|
| `Numeric` | `int`, `float` |
| `Integral` | `int` |
| `Addable` | `int`, `float`, `string` |
| `Comparable`, `Ordered` | `int`, `float` |
| `Equatable` | `int`, `float`, `bool`, `string`, enums |
| `Display`, `Printable` | Any concrete non-void value type |
| `ArrayElement` | Any concrete non-void value type |
| `Copy` | Primitive scalar types and enums |

For example, `T: Numeric + Comparable` requires the type argument to satisfy both capabilities. Unknown bounds and unsatisfied constraints are compile-time errors. Bounds are checked before each concrete specialization; the ordinary semantic analyzer then checks every operation in the specialized body. The built-in capability set is fixed in this version. User-defined marker traits and explicit implementations are also supported as described in Section 11; they add compile-time constraints only and do not provide methods or runtime dispatch.

### Generic structs and enums

Structs and enums may declare type parameters with the same bound syntax:

~~~rif
struct Box<T: Display> {
    value: T,
}

enum Option<T: Display> {
    Some(T),
    None,
}

let inferred = Box(42);                    // infer T = int
let explicit: Box<string> = Box<string>("hello");
let some: Option<int> = Option<int>.Some(7);
let none: Option<string> = Option<string>.None;
~~~

Struct constructor arguments and enum payloads can infer type arguments. Explicit type arguments are required for generic unit variants because they carry no payload from which to infer the type. Generic nominal types can appear inside other generic types, function signatures, arrays, and nested arrays. Each concrete type-argument tuple produces one deterministic nominal declaration that the rest of the compiler treats as an ordinary struct or enum. Generic declarations themselves are removed before semantic analysis.

### Monomorphization

Generic functions and nominal types are specialized at compile time before ordinary semantic analysis. Specializations are deterministic and cached by their concrete type arguments, including recursive and nested generic references. The generated declarations are checked using the normal static type rules and then lowered through the regular IR and bytecode pipeline. Generic runtime dispatch, erased type representations, and runtime type-argument metadata are not used.

Functions are top-level declarations:

~~~rif
fn increment(value: int) -> int {
    return value + 1;
}
~~~

Function signatures are collected before function bodies, so recursion, mutual recursion, and forward references work across the flattened module set. Function parameter and return types may be primitive, primitive arrays, or declared nominal types. Nested functions and overloading are not supported.

Variables must be declared before use. Duplicate names in one lexical scope are rejected; nested blocks may shadow outer variables. Function parameters share the function body's outermost scope.

### First-class function values and lexical closures

A function type is written as `fn(parameter-types)->return-type`, optionally followed by a closed effect row such as `!{FileRead}`. The parameter list may be empty, and function types may be nested:

~~~rif
fn(int)->int
fn(string, int)->bool
fn()->void
fn(string)->string!{FileRead}
fn(int)->fn(int)->int
~~~

Named functions are values and may be assigned to variables, passed as arguments, returned from functions, and invoked through a function-typed variable. Function types are structural: parameter count, parameter types, return type, and any declared effect upper bound are checked. No implicit function conversion is performed. An omitted row is inferred; an explicit row is a closed upper bound. `!{}` is a purity contract. The core effects are `ConsoleWrite`, `FileRead`, `FileWrite`, and `State`.

A lambda is an anonymous function expression with explicitly typed parameters, an explicit return type, an optional effect row, and a block body:

~~~rif
let increment = fn(value: int) -> int {
    return value + 1;
};

fn apply(operation: fn(int)->int, value: int) -> int {
    return operation(value);
}

print(apply(increment, 41));
~~~

A lambda may refer to variables from enclosing lexical scopes. Its environment is created at the point where the lambda expression executes. Captured bindings use value-snapshot semantics: later reassignment of the original primitive binding does not change the captured value. Capturing an array, struct, enum payload reference, or another closure copies the reference/value, not a deep clone; mutations to a captured mutable array or struct remain visible through that shared reference.

A captured binding cannot be reassigned from inside the closure, because that would imply mutable shared-cell semantics. The closure may still mutate the object referenced by a captured array or struct. Nested closures forward required captures through every enclosing closure environment, so no returned closure depends on a completed caller frame. Captured values are managed runtime roots and remain alive while reachable closures retain them.

Lambdas require explicit parameter and return types and use block bodies; expression-bodied lambdas, implicit parameter inference, and mutation of captured bindings are not part of this version.

if, while, and present for-loop conditions must be bool. A for loop uses C-style clauses: for (initializer; condition; increment) { ... }. Each clause is optional; an omitted condition is treated as true. The initializer may be a let declaration, assignment, or expression statement. A variable declared in the initializer is visible in the condition, increment, and body, but not after the loop. break and continue are allowed only inside loops and always target the innermost enclosing loop. In a for loop, continue executes the increment clause before checking the condition again. Top-level return is invalid. A void function may return without a value or fall through; a non-void function must return a matching value on all execution paths.

## 4.1 Runtime memory model

Primitive scalar values have value semantics. Arrays and structs are mutable reference values: assignment and parameter passing copy their references, and mutations are observable through every alias. Enum values are immutable tagged values; their payloads are preserved as part of the enum value.

The VM root set consists of globals, locals in active call frames, and values on the operand stack. Array elements, struct fields, and enum payloads are graph edges. The VM tracks each distinct ArrayValue and StructValue object identity once and performs reachability-based tracking collections at configurable allocation thresholds and at the end of execution. Repeated stack pushes or loads of an existing reference do not increment the allocation counter. Host values passed through initial globals are seeded as pre-existing roots and are not counted as VM-created allocations. Objects no longer reachable from those roots are removed from the VM's tracking heap; the Python host runtime performs physical storage reclamation and cycle collection.

The default collection threshold is 512 tracked compound objects. VirtualMachine accepts gc_threshold (positive integer) and gc_enabled (boolean). ExecutionResult.heap_statistics reports unique tracked compound allocations, collection count, tracked objects released, live tracked objects, and the peak tracked object count. Disabling VM collection does not disable Python's own memory manager.

There is no explicit free operation, ownership transfer, borrow checker, or user-visible lifetime annotation. A future native backend must preserve the same value/reference and aliasing contract, and must implement a collector or equivalent reclamation strategy with the same roots and graph edges.

## 5. Operators

Arithmetic is strict: + accepts matching int, float, or string operands; - and * accept matching numeric operands; / accepts matching numeric operands and returns float; % accepts int only. Mixed int/float arithmetic is not implicit.

Relational operators (<, >, <=, >=) require matching numeric operands. Equality (==, !=) is defined for matching primitive scalar types and matching enum types; it is not defined for structs or arrays. Logical and and or require booleans and use short-circuit evaluation: and skips its right operand when the left operand is false, while or skips its right operand when the left operand is true. Unary - accepts numbers, and not accepts booleans.

Precedence, from highest to lowest: primary and postfix access; unary; multiplication/division/modulo; addition/subtraction; relational comparison; equality; logical AND; logical OR. Binary operators are left-associative; unary operators are right-associative.

## 6. Standard library

All standard-library functions are statically checked and have runtime argument validation.

| Function | Signature | Behavior |
|---|---|---|
| len | len(string or T[]) -> int | String character or array element count |
| push | push(T[], T) -> void | Append a matching typed array element |
| pop | pop(T[]) -> T | Remove and return the last element; empty arrays trap |
| abs | abs(int or float) -> same type | Absolute value |
| min, max | Two matching numeric values -> same type | Minimum or maximum |
| sqrt | sqrt(int or float) -> float | Square root |
| round | round(int or float) -> int | Python-compatible nearest-integer rounding |
| to_int | to_int(int or float) -> int | Numeric conversion, truncating floats toward zero |
| to_float | to_float(int or float) -> float | Numeric conversion |
| to_string | to_string(value) -> string | Render a supported runtime value |
| contains | contains(string, string) -> bool | Substring membership |
| starts_with | starts_with(string, string) -> bool | Prefix check |
| ends_with | ends_with(string, string) -> bool | Suffix check |
| substring | substring(string, int, int) -> string | Start-inclusive, end-exclusive indexes |
| read_text | read_text(relative_path) -> string | Read bounded UTF-8 text |
| write_text | write_text(relative_path, string) -> bool | Atomically replace a bounded UTF-8 text file |
| file_exists | file_exists(relative_path) -> bool | Test whether a regular file exists |

Runtime errors are raised for invalid numeric operations, out-of-range substring indexes, empty array pops, non-finite floating-point results, and resource-limit violations.

### File I/O capabilities

File I/O is disabled by default. A host must supply a `CapabilityPolicy` with `FileRead` and/or `FileWrite` grants and the corresponding existing directory roots. These grants are separate; a read grant does not permit writing, and a write grant does not permit reading. Paths must be relative and resolve inside the canonical root for the requested operation. Absolute paths, parent-directory traversal, symlink escapes, missing write parents, invalid UTF-8 reads, and files larger than `max_file_bytes` are rejected. The default per-file limit is 1 MiB. Writes use a temporary file in the destination directory and atomic replacement.

The CLI uses the same policy: `--file-read-root` and `--file-write-root` grant individual operations, while the legacy `--allow-file-io` compatibility option grants both inside the launched source/bytecode file's directory. Compiled bytecode does not bypass VM or generated Native runtime capability checks.

## 7. Arrays

Arrays are homogeneous, mutable reference values. A non-empty literal infers the common element type; all elements must match exactly. Empty literals need an explicit surrounding array type, such as `let rows: int[][] = [[], []];`. Indexes are zero-based integers. Reads and writes outside the valid range trap. Arrays can be passed to and returned from functions, and assignment creates aliases rather than copies. The VM enforces element types recursively, bounds, and the configurable item-count limit.

Array element types may be primitive values, structs, enums, or other arrays. Examples include `Point[]`, `Box<int>[]`, `int[][]`, and `Option<string>[][]`. The built-ins `len`, `push`, and `pop` work with arrays at any supported nesting level; `push` requires an element matching the array's immediate element type.

## 8. Bytecode compatibility

Generic functions, structs, and enums are specialized into ordinary concrete declarations before IR generation. Type constraints remain compile-time checks and add no runtime generic dispatch. Bytecode v7 adds `ARRAY_NEW_TYPED` for nested arrays and arrays containing nominal values; bytecode v8 adds closure metadata and the `MAKE_CLOSURE` / `CALL_INDIRECT` instructions; bytecode v9 adds inferred function-effect rows and entry-point effect requirements; bytecode v10 adds task-function metadata and the structured-concurrency opcodes; bytecode v11 adds actor descriptors and the `ACTOR_NEW`, `ACTOR_SEND`, and `ACTOR_ASK` instructions.

Bytecode v5 introduced `STRUCT_NEW`, `FIELD_GET`, `FIELD_SET`, and unit `ENUM_NEW`. Bytecode v6 adds `ENUM_NEW_PAYLOAD`, `ENUM_IS`, and `ENUM_GET`. Bytecode v7 adds generic typed-array construction. Bytecode v8 stores each function's hidden `capture_types` after its explicit parameters; a function chunk's arity therefore equals the explicit parameter count plus the capture count. `MAKE_CLOSURE` consumes the declared capture values and creates a callable object; `CALL_INDIRECT` consumes a callable and its explicit arguments. Direct `CALL` cannot invoke a function body that requires hidden captures.

The serializer, verifier, and VM accept versions 1–11. Versions 1–10 retain their historical schemas and remain readable; v9 carries function and entry-point effect metadata, v10 adds the `is_task` function marker and `TASK_SCOPE_ENTER`, `TASK_SCOPE_EXIT`, `TASK_SPAWN`, `TASK_AWAIT`, and `TASK_CANCEL`, and v11 adds actor state/message descriptors plus `ACTOR_NEW`, `ACTOR_SEND`, and `ACTOR_ASK`. The source compiler emits v11 modules by default. Actor references are opaque `Actor<T>` capabilities; only Sendable arguments and replies cross actor boundaries, and runtime transfers are validated and copied.

## 9. Evaluation order and runtime limits

Ordinary binary operands are evaluated eagerly from left to right. Logical and/or conditionally evaluate the right operand using compiler-generated control flow. The VM enforces configurable limits on executed instructions, stack depth, call depth, local-frame size, integer bit length, string length, array items, output size, and file bytes. Malformed bytecode is verified before execution.


## 10. Native compilation target

The optional `rifai native` command compiles verified typed IR to C11 and
produces a standalone executable. It supports primitive values, arbitrary
precision integers, typed and nested arrays, structs, unit and payload enums,
enum matching, user functions, control flow, strings, and the supported
standard-library functions. See `docs/native-backend.md` for the full feature
list, runtime configuration, and compatibility contract.

Native `int` uses dynamically sized base-2^32 limbs with a one-million-bit
default limit. Native `float` uses IEEE-754 C `double` and shortest
round-tripping decimal formatting, with notation aligned to Python's float
display rules; platform math-library functions can still differ in the final
unit in the last place.

The native runtime uses tracing mark-and-sweep collection. It roots globals,
live SSA values and locals in active frames, then traces arrays, structs,
enums, BigInt limbs, and strings. Liveness-aware safe points allow dead
intermediate values and unreachable reference cycles to be reclaimed. The
default live allocation cap is 256 MiB; collection begins after 512 tracked
allocations or when memory use reaches 75% of that cap.

Native resource limits are configurable through `NativeCompiler(...)` or
the `rifai native` CLI flags. Defaults are 1,000,000 IR steps, 100,000
native-frame slots, 1,024 active call frames, 16 Mi Unicode code points per
string, 16 Mi output characters, 1,000,000 integer bits, 1,000,000 array
items, and 1 MiB per file. The native `max_stack_depth` counts reserved
C-frame local/SSA/edge/root-descriptor slots rather than VM operand-stack
elements; `max_steps` counts IR operations and terminators rather than C
statements. The collector uses liveness-aware roots so dead intermediate slots
are not retained as live objects.

File I/O is disabled by default and explicitly granted with
`--allow-file-io`. Access is confined to the source directory, relative path
traversal and symlink escapes are rejected, reads/writes are bounded, and
writes are atomic. The runtime uses POSIX APIs on Linux/macOS and Win32 APIs
on Windows; both implementations are exercised by native-runtime CI jobs.

The Phase 32 closure implementation extends the bytecode format to v8 while preserving v1-v7 readability. The default
`rifai compile` / `rifai run` VM workflows.


## 11. Traits, methods, and static dispatch

A trait declares a compile-time capability and may contain required method signatures, default method bodies, or both. Every method must declare its receiver as the first parameter, named self and typed Self. A signature ending in a semicolon is required; a signature with a block supplies the default implementation.

    trait Renderable {
        fn render(self: Self) -> string;

        fn description(self: Self) -> string {
            return "Rendered: " + self.render();
        }
    }

A concrete type opts into the trait with an impl block. Implementations provide every required method, may override defaults, and must match the trait's parameter and return types. The implementation receiver is typed with the concrete target type:

    struct Point { x: int, y: int, }

    impl Renderable for Point {
        fn render(self: Point) -> string {
            return to_string(self.x + self.y);
        }
    }

    let point = Point(20, 22);
    print(point.render());
    print(point.description());

Methods are called with receiver syntax: value.method(arguments). The compiler resolves the receiver's concrete static type and lowers the call to a normal function call with the receiver inserted as the first argument. This is static dispatch: there are no trait-object values, vtables, runtime lookup, or additional bytecode opcodes. The VM and native backend therefore share the ordinary function-call ABI.

Generic functions may call methods guaranteed by their custom trait bounds. The generic function is specialized first, then each method call is resolved for the concrete type argument:

    fn describe<T: Renderable>(value: T) -> string {
        return value.description();
    }

    print(describe(point));

A trait method may use Self in any parameter or return type; it is substituted with the concrete implementation type. Default methods are specialized in the same way. Multiple traits may be implemented for one type and may define the same method name. An unqualified call to a name supplied by more than one implemented trait is ambiguous and is rejected at that call site because the current method-call syntax has no trait qualification.

Traits with no methods remain valid marker traits, and the original impl Marker for Point; syntax remains supported. Traits may also declare associated types, for example type Item; inside a trait and type Item = int; inside an implementation. Method signatures may use Self::Item, which is substituted alongside Self during implementation validation. Generic nominal instances may implement traits explicitly, for example impl Readable for Box<int> { ... }. Aliased module imports can qualify trait implementations and generic bounds, such as impl contracts::Renderable for Point { ... } and T: contracts::Renderable.

Trait conformance and method resolution are checked during generic specialization. Unknown traits or implementation targets, duplicate implementations or methods, missing required methods, mismatched signatures, methods not declared by the trait, missing bounds, and ambiguous dispatch targets are compile-time diagnostics. Generic methods declared inside traits or implementations and runtime trait objects are not supported in this phase.

## 12. Generalized iterator protocol

A trait may declare associated types with `type Name;`. Each implementation must provide a concrete binding using `type Name = SomeType;`. Trait method signatures may refer to an associated type through `Self::Name`; the compiler substitutes the implementation's concrete type before ordinary semantic analysis.

The standard iterator contract is provided by `@std/iter`:

    import "@std/iter";

    trait Iterator {
        type Item;
        fn has_next(self: Self) -> bool;
        fn next(self: Self) -> Self::Item;
    }

A user-defined iterator implements the contract and chooses the type yielded by the loop:

    struct Countdown {
        current: int,
        end: int,
    }

    impl Iterator for Countdown {
        type Item = int;

        fn has_next(self: Countdown) -> bool {
            return self.current < self.end;
        }

        fn next(self: Countdown) -> int {
            let value: int = self.current;
            self.current = self.current + 1;
            return value;
        }
    }

    for (value in Countdown(1, 4)) {
        print(value);
    }

The iterable expression is evaluated exactly once and stored in a compiler-generated local. The loop checks `has_next()` before each item and calls `next()` exactly once for each entered iteration. The yielded value is bound to a loop-local variable with the associated `Item` type. `break` exits immediately; `continue` proceeds to the next availability check. Implementations must keep `has_next()` observational (it must not consume an item); calling `next()` when it returns false is outside the iterator contract.

The standard module also exports `range(start, end)`, an ascending half-open integer range `[start, end)`, and `chars(text)`, which yields one Unicode code point per item. Empty and descending ranges produce no values. Arrays retain their original built-in behavior and do not require importing `@std/iter`; nested arrays and arrays of nominal values remain supported.

The protocol is statically dispatched. Generic functions constrained by `T: Iterator` are monomorphized for the concrete iterator type, and receiver calls are lowered to ordinary function calls. No trait objects, runtime vtables, iterator-specific bytecode opcodes, or additional VM/native runtime machinery are introduced. Invalid implementations, missing associated bindings, unknown associated types, non-iterator sources, and method-signature mismatches are compile-time errors.

## 13. Guarded pattern matching

Enum match arms may include an optional boolean guard after the pattern and its payload bindings:

    enum Message { Number(int), Text(string), Empty }

    fn describe(message: Message) -> string {
        return match (message) {
            Message.Number(value) if value < 0 => "negative",
            Message.Number(value) if value == 0 => "zero",
            Message.Number(value) => "positive",
            Message.Text(text) if len(text) == 0 => "empty text",
            Message.Text(text) => text,
            Message.Empty => "empty",
        };
    }

A guard is evaluated only after its enum variant matches and its payload bindings have been initialized. It must have type `bool`. A true guard selects that arm; a false guard continues matching at the next arm. Guard expressions are evaluated at most once and only when their pattern is reached, so side effects in later guards are not evaluated prematurely.

Only unguarded enum patterns count toward exhaustiveness. Guarded patterns may repeat the same variant, allowing ordered cases, but an unguarded pattern makes later patterns for that variant unreachable. A guarded wildcard (`_ if condition => ...`) may be used as a conditional fallback; it does not make the match exhaustive. A final unguarded wildcard or explicit unguarded coverage of every enum variant is still required. The analyzer rejects non-boolean guards, unreachable duplicate coverage, and matches whose only coverage is guarded.

Guarded matching lowers to ordinary typed control-flow blocks around `ENUM_IS` and the guard expression. It introduces no bytecode opcode, runtime type test, trait dispatch, or backend-specific behavior; VM and Native execute the same verified IR semantics.

## 14. Advanced structured error handling

The standard library module @std/result provides the generic algebraic Result<T, E> type with Ok(T) and Err(E) cases. Its helpers include is_ok, is_err, unwrap_or, error_or, map, map_err, and_then, or_else, and unwrap_or_else.

### Typed propagation with postfix ?

The postfix question-mark operator unwraps a successful Result and propagates an error out of the current function:

    import "@std/result";

    fn parse_count(value: int, valid: bool) -> Result<int, string> {
        if (valid) {
            return Result<int, string>.Ok(value);
        }
        return Result<int, string>.Err("unavailable");
    }

    fn describe(value: Result<int, string>) -> Result<string, string> {
        let count: int = value?;
        return Result<string, string>.Ok("value=" + to_string(count));
    }

For an operand of type Result<T, E>, value? has type T. If the value is Ok(item), the expression evaluates to item and execution continues. If it is Err(error), the current function returns an Err(error) constructed with that function's own Result<U, E> return type. The success payload types T and U may differ; the error payload type E must match exactly.

The operator is valid only inside a function returning Result<U, E>. It accepts the standard Result type, not arbitrary enums with similarly named variants, and it rejects non-Result operands, non-Result function returns, and mismatched error types during compilation. The operand is evaluated exactly once. Propagation uses ordinary verified control flow and function return semantics; it does not introduce hidden exception unwinding or alter the bytecode format.

### Transforming and recovering Results

The standard-library combinators support composable pipelines:

- `map(result, transform)` applies a function to Ok payloads and preserves Err payloads.
- `map_err(result, transform)` transforms only the error payload.
- `and_then(result, transform)` chains a function that itself returns Result.
- `or_else(result, recover)` invokes a recovery function only for Err.
- `unwrap_or_else(result, fallback)` converts Err into a fallback value computed from the error.

The earlier helpers `unwrap_or` and `error_or` remain available. Custom enums can be used as E, allowing applications to define structured error categories and payloads:

    enum LoadError { Missing, Denied, Invalid(string) }

    fn load(enabled: bool) -> Result<int, LoadError> {
        if (enabled) {
            return Result<int, LoadError>.Ok(42);
        }
        return Result<int, LoadError>.Err(LoadError.Denied);
    }

Errors remain explicit typed values. Ordinary VM faults such as invalid bytecode, resource-limit violations, and disabled file capabilities remain runtime diagnostics and are not catchable with Result propagation. This phase does not add throw/try/catch exception unwinding; recoverable application errors should be represented with Result<T, E>.



## 15. Language services and runtime parity

The command-line compiler and file-backed Language Server use the same source
module resolver before generic specialization and semantic analysis. Relative
project imports and standard-library imports such as `@std/iter` and
`@std/result` are therefore visible to editor diagnostics, hover, navigation,
and completion. Imported declarations participate in semantic analysis, while
document navigation and diagnostics retain the opened file's source
coordinates. Unsaved or virtual documents without a local file URI cannot
resolve filesystem imports; local code without imports remains fully
analyzable.

The VS Code grammar covers the current language surface, including generic
function declarations, traits and implementations, visibility modifiers,
associated type declarations, `for-in` bindings, `Self::Item`, the postfix
Result-propagation operator, and guarded enum-match arms. The `if` token in a
match guard reuses the existing keyword; semantic guard validity remains the
compiler's responsibility. The formatter and parser remain the source of
truth for syntax acceptance; TextMate highlighting is presentation only and
does not replace semantic diagnostics.

The Python VM and the native C11 target share verified typed IR. Generic
specialization, trait dispatch, associated type substitution, generalized
iterator lowering, and Result propagation occur before backend execution.
Closures are represented by bytecode v8 closure values in the VM and typed C11
closure adapters in native executables. Bytecode v9 adds sorted, duplicate-free
effect rows to function records and a `required_effects` row for the entry point. The integrated Phase 36 regression
program and the Phase 41 guarded-matching regression exercise these features
and compare VM/native behavior with compiler optimization enabled and
disabled.

Runtime parity is semantic rather than implementation-identical. The VM
executes verified bytecode and accounts bytecode steps and operand-stack
resources. Native executables consume verified IR and account IR operations
and C-frame slots. Native does not provide the VM's interactive Python
debugger hooks or host-provided initial-global injection. Platform math
libraries may differ by a final floating-point unit in the last place.
Unsupported native IR operations fail explicitly; native compilation never
silently falls back to VM execution. These boundaries are part of the public
runtime contract, not undocumented gaps.


## 16. Structured concurrency and task functions

Phase 55 adds lexically scoped tasks to the source language. A task function is
declared with the task fn prefix; it is not an ordinary callable function and
cannot be called or captured as a first-class function value. It must be
started through spawn while a task scope is active.

~~~rifai
task fn calculate(value: int) -> int {
    return value * 2;
}

scope {
    let pending: Task<int> = spawn calculate(21);
    print(await pending);
}
~~~

Task<T> is a compiler-managed handle type. A handle can only be initialized
directly from spawn and used within the lexical scope that owns it. Handles
cannot be reassigned, returned, passed as function arguments, stored in
arrays or nominal fields, or captured by closures. This deliberately
conservative ownership rule prevents a handle from outliving its owner scope.

await handle joins the task and yields its result of type T; awaiting a
Task<void> produces no value. A scope joins every child that has not already
completed or been cancelled before it exits. The same join guarantee applies
when a function returns from an active task scope, or when break or continue
leaves a nested scope.

cancel handle; requests cancellation of a queued task that has not started.
The Python VM does not preempt a running task: task bodies run to completion
once selected by the scheduler. Cancelling a terminal task is harmless.
Failure of an awaited task or a child being joined at scope exit propagates to
the owning execution; pending siblings are cancelled while scopes unwind.

The Python VM uses a deterministic per-scope FIFO scheduler. An await advances
the ready queue of the awaited handle's owning scope, so earlier siblings in
that scope complete first. Leaving a nested scope joins only its direct
children; queued work owned by an ancestor scope remains under that ancestor's
control. Task bodies run serially to completion when selected. The scheduler
does not create operating-system threads or promise parallel execution; this
cooperative contract makes execution order reproducible.

Task function effect rows participate in ordinary effect inference. Spawned
tasks inherit the same immutable, host-owned CapabilityPolicy as their
parent VM; task creation does not widen filesystem roots or grant effects.
The VM checks the task's inferred requirements before accepting a spawn and
again when executing the task body.

Task handles are runtime-only values. Bytecode v10 records which functions
are task functions and permits Task<T> debugger-local type names. The
serializer/verifier/VM retain v1–v10 compatibility with their original schemas;
current source compilations use v11, which adds actor metadata and instructions
without rewriting earlier task-only v10 modules.

The Native C11 backend does not implement this runtime in Phase 55. It rejects
task-bearing IR explicitly with NativeBackendUnsupported; it never emits
incorrect sequential C code or silently falls back to the Python VM. Native
task scheduling and parallelism remain separate future work.


## Sendable capability (Phase 56)

Sendable is a built-in marker capability used to declare that an aggregate
value may cross an actor/message boundary through the runtime's checked copy
operation. Primitive int, float, bool, and string values are Sendable by value.
Arrays are Sendable only when their element type is Sendable. User-defined
structs and enums are not Sendable by default.

A user explicitly opts an aggregate type in with:

~~~rifai
struct Point { x: int, y: int, }
impl Sendable for Point;
~~~

An opted-in aggregate is accepted only when every nested field or enum payload
is itself Sendable. Function/closure values, Task<T> handles, unresolved
types, and recursive aggregate layouts are rejected. This is a compile-time
capability check; the actor runtime repeats validation and copying at the
actual host boundary. The marker declaration never disables runtime checks.


## Actor model and message isolation (Phase 56)

Actors are isolated runtime entities. An actor declaration defines private state
and named message handlers. State fields require explicit literal defaults and
are restricted in this phase to primitive values and primitive arrays. Actor
state is copied into a private runtime value when an instance is created.

~~~rifai
actor Counter {
    state value: int = 0;

    fn add(self: Self, amount: int) -> int {
        self.value = self.value + amount;
        return self.value;
    }

    fn current(self: Self) -> int {
        return self.value;
    }
}

let counter: Actor<Counter> = spawn Counter();
print(ask counter.add(5));
send counter.add(3);
print(ask counter.current());
~~~

spawn Counter() creates an isolated instance using declared defaults.
send actor.message(...) appends a one-way message to its bounded FIFO
mailbox. ask actor.message(...) waits for and returns a non-void reply.
Actor handlers execute one message at a time to completion under deterministic
round-robin scheduling. Messages accepted before graceful shutdown are drained.
A failed handler transitions its actor to a terminal failed state and rejects
queued requests for that actor.

Every actor state, message argument, state replacement, and reply passes through
Sendable validation and copy isolation. Primitive values and primitive arrays
are transferable by value. User-defined aggregate types require explicit
impl Sendable for Type; and recursive validation of all nested fields and
enum payloads. Actor references are opaque capabilities restricted to the
ActorSystem that created them. Task handles, closures, unknown host objects,
cyclic values, and values outside transfer bounds are rejected.

Synchronous ask from inside an actor handler is rejected to prevent
scheduler re-entry and actor-to-actor blocking. Handlers may use send to
enqueue work for another actor. The ActorSystem is deterministic, cooperative,
and serial in this phase; no OS-thread parallel execution is implied.

Bytecode v11 adds actor descriptors and the ACTOR_NEW, ACTOR_SEND, and
ACTOR_ASK instructions. The reader remains backward-compatible with v1
through v11 bytecode. The Native backend does not execute actor operations in
this phase and must reject actor-bearing IR explicitly.
