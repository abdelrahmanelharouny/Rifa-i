# Rifa'i

Rifa'i (.rif) is a custom statically typed programming language with a Python-hosted compiler, a versioned stack-bytecode VM, and an optional native C11 compilation target.

## Development Status

- **Phase 1 — Language and Lexer (Complete):** Language specification, formal EBNF grammar, token system, lexer, source positions, diagnostics, and token inspection.
- **Phase 2 — Frontend (Complete):** Immutable AST, recursive-descent parser, symbol table, lexical scopes, strict static type checking, forward function references, and definite-return analysis.
- **Phase 3 — Bytecode and VM Core (Complete):** Versioned bytecode container, typed constant pool, instruction set, verifier, serializer, disassembler, and stack-based VM core.
- **Phase 4 — Code Generation and Full Execution (Complete):** AST-to-bytecode compiler, globals and local slots, control flow, function chunks, call frames, recursion, end-to-end source compilation, and compile / run CLI commands.
- **Phase 5 — Optimization and Final Hardening (Complete):** Conservative bytecode optimization, bounded VM resources, hardened bytecode validation and atomic serialization, reproducible performance benchmarks, final examples, and delivery documentation.
- **Phase 6 — Developer Experience (Complete):** stdio Language Server Protocol implementation, VS Code language extension, live diagnostics, completion, hover, definition/references, document symbols, signature help, and structured compiler-pipeline inspection.
- **Phase 7 — Debugging Toolchain (Complete):** Interactive CLI debugger and VS Code Debug Adapter Protocol integration, source breakpoints, step into/over/out, locals/globals/operand-stack inspection, call stack, and standalone .rbc debugging with embedded source and local-symbol metadata.
- **Phase 8 — Typed Collections (Complete):** Homogeneous one-dimensional arrays (int[], float[], bool[], string[]), literals, indexing, element assignment, array parameters/returns, standard len/push/pop, runtime bounds and capacity checks, and bytecode v4.
- **Phase 9 — Control-Flow Analysis (Complete):** Deterministic bytecode basic blocks, branch/fall-through edges, per-chunk reachability analysis, and structured CFG export through `rifai inspect`.
- **Phase 10 — Data-Flow & Advanced Optimization (Complete):** CFG-aware constant propagation, constant-branch folding, unreachable-block elimination, profitable block-local common-subexpression elimination, and optimization statistics.
- **Phase 11 — Intermediate Representation (Complete):** Typed explicit-value IR, basic-block parameters, bytecode-to-IR and IR-to-bytecode lowering, IR verification, canonical value numbering, dominator/loop analysis, and multi-pass compiler integration.
- **Phase 12 — IR-Native Optimization (Complete):** Scalar constant propagation through IR values and block parameters, bounded constant folding, constant-branch simplification, unreachable-block elimination, fixed-point optimization, and verified lowering. `Compiler(optimize=False)` / `--no-optimize` disables both bytecode and IR transformations; `ir_optimize` can override the IR layer for isolated evaluation.
- **Phase 13 — Direct AST-to-IR Compilation (Complete):** The normal source compiler now lowers the semantically-bound AST directly into typed IR, builds explicit control-flow blocks and function bodies, preserves source/debug metadata, verifies and optimizes IR, then lowers to the versioned bytecode backend (v5 for the new nominal-type features). Bytecode-to-IR lifting remains available as a compatibility and round-trip API.
- **Phase 14 — Advanced IR Optimization (Complete):** Dominance-aware global common-subexpression elimination, copy propagation, conservative dead-code elimination, natural-loop LICM, explicit side-effect/trap classification, dominance verification for cross-block values, and materialized-value bytecode lowering for safe multi-use/loop-carried values. All transformations preserve the v4 bytecode contract used at the time of Phase 14.
- **Phase 15 — Language Evolution (Complete):** Relative source modules with dependency ordering/cycle and traversal checks; nominal structs and unit enums; inferred local variables; field access and mutation; checked math/string/conversion/file standard-library functions; capability-based bounded UTF-8 file I/O; and bytecode v5 with continued v1-v4 compatibility.
- **Phase 16 — Advanced Control Flow (Complete):** C-style for loops with scoped initializers and optional clauses; break/continue with correct nested-loop targets; and true short-circuit and/or lowering through explicit IR branches and block parameters.
- **Phase 17 — Algebraic Data Types & Pattern Matching (Complete):** Typed enum payload variants, immutable tagged runtime values, exhaustive enum match expressions with scoped payload bindings, explicit IR decision trees, and bytecode v6 with v1–v5 compatibility.
- **Phase 18 — Generic Functions (Complete):** Generic function declarations, inferred type arguments, deterministic compile-time monomorphization, cached specializations, recursive generic calls, and LSP diagnostics.
- **Phase 19 — Full Generic Types & Recursive Collections (Complete):** Generic structs and enums, explicit and inferred type arguments, built-in type capability bounds, recursive nested arrays, arrays of nominal values, generic nominal arrays, recursive type substitution, and bytecode v7 typed-array construction with v1–v6 compatibility.
- **Phase 20 — Advanced Module System & Managed Runtime (Complete):** Aliased and namespaced imports, visibility, module scopes and package resolution; explicit reference semantics, VM heap reachability tracking, and runtime memory statistics.
- **Phase 21 — Developer Toolchain (Complete):** Interactive REPL, source formatter, LSP formatting/quick fixes/semantic rename, safe debugger watch expressions, and a golden-output language test runner.
- **Phase 22 — Compiler Performance Engineering (Complete):** Reduced VM scalar-push overhead by skipping managed-heap tracking for primitive values; added reproducible compiler/VM benchmarks for scalar loops, function calls, array growth, struct access, instruction throughput, and managed-heap modes.
- **Phase 23 — Runtime Execution Architecture (Complete):** Added private runtime superinstructions for hot integer-local updates and compare/branch sequences, reduced user-function frame allocation/copying, preserved debugger instruction visibility and exact logical instruction accounting, and benchmarked optimized versus canonical dispatch without changing bytecode v7.
- **Phase 24 — Native Compilation Backend (Complete):** Added direct typed-IR to C11 code generation and Clang/GCC compilation as an opt-in standalone executable target, without changing bytecode v7.
- **Phase 25 — Native Runtime Parity (Complete):** Extended the native runtime with bounded arbitrary-precision integers, reference-backed arrays and structs, unit/payload enums, pattern matching, Unicode-aware substring operations, and opt-in root-confined file I/O. The Python VM and bytecode v8 workflows support first-class closures; v1-v7 bytecode remains readable.
- **Phase 26 — Native Memory and Runtime Limits (Complete):** Added liveness-aware mark-and-sweep collection for arrays and nominal values, configurable native instruction/frame/string/output/integer/file/allocation budgets, shortest-round-trip float formatting, and platform-specific POSIX/Win32 file I/O implementations.
- **Phase 27 — Package Manager & Ecosystem (Complete):** Added TOML project manifests, SemVer dependency ranges and transitive resolution, reproducible SHA-256 lockfiles, local/HTTPS registries, package packing/publishing/search/install, package and `@std` imports, and a modular source-based standard library.
- **Phase 28 — Workspaces & Registry Interoperability (Complete):** Added local path dependencies, multi-package workspace discovery and dependency graphs, registry protocol v1, a hardened reference server, and an external object-storage adapter.
- **Phase 29 — Native Interoperability & FFI (Complete):** Added generated C headers/shared libraries for C-to-Rifa'i calls and explicit Rifa'i-to-C bindings, with documented ABI and ownership constraints.
- **Phase 30 — Advanced Language Evolution (Core Delivered):** Added compile-time marker traits, array `for-in` loops, and generic typed `Result<T, E>` helpers. Method-bearing traits and dispatch were completed in Phase 33.
- **Phase 31 — Workspace Build System (Complete):** Adds manifest-driven package builds and dependency-first workspace builds that produce verified bytecode artifacts.
- **Phase 31.5 — Compiler Stabilization & Security Hardening (Complete):** Makes global CSE safe for mutable enum payloads while preserving primitive equality reuse; confines debugger source lookup; bounds and validates DAP headers; reports oversized integer literals as lexer diagnostics; and adds regression coverage. See [the Phase 31.5 report](docs/phase31.5-report.md).
- **Phase 32 — First-Class Functions & Lexical Closures (Complete):** Adds structural `fn(...) -> ...` types, named function values, typed lambda expressions, by-value lexical captures, nested-capture forwarding, indirect calls, bytecode v8, VM/GC support, and typed C11 native closure adapters. See [the Phase 32 report](docs/phase32-report.md).
- **Phase 33 — Advanced Traits & Method Dispatch (Complete):** Adds required/default trait methods, checked impl blocks, Self substitution, receiver method syntax, concrete and generic static dispatch, qualified imported trait bounds, and VM/native parity without changing bytecode v8. See [the Phase 33 report](docs/phase33-report.md).
- **Phase 34 — Advanced Error Handling (Complete):** Adds typed postfix `?` propagation for `Result<T, E>`, error-type compatibility checks, and `map`, `map_err`, `and_then`, `or_else`, and `unwrap_or_else` combinators with VM/native parity. See [the Phase 34 report](docs/phase34-report.md).
- **Phase 35 — Generalized Iterator Protocol (Complete):** Adds trait-based `for-in` iteration for user-defined values with associated `Item` types, compile-time method dispatch, plus `@std/iter` range and Unicode string iterators. Arrays remain source-compatible. See [the Phase 35 report](docs/phase35-report.md).
- **Phase 36 — Language Maturity & Runtime Parity (Complete):** Aligns the Language Server with compiler import resolution, completes VS Code syntax support for modern language constructs, and adds integrated VM/native parity coverage for closures, traits, Result propagation, iterators, and Unicode. Bytecode v8 remains unchanged. See [the Phase 36 report](docs/phase36-report.md).
- **Phase 37 — Stability, Documentation & Release Readiness (Complete):** Aligns current architecture and package documentation, verifies wheel/sdist contents, expands CPython CI coverage, and adds a tag-driven GitHub release workflow for Python distributions and the VS Code VSIX. PyPI publishing is opt-in through a configured trusted publisher. See [the Phase 37 report](docs/phase37-report.md) and [release process](docs/release-process.md).
- **Phase 38 — Advanced Runtime Parity (Complete):** Adds source-mapped native runtime diagnostics and cross-backend failure-coordinate tests. See [the Phase 38 report](docs/phase38-report.md).
- **Phase 39 — Standard Library Expansion (Complete):** Adds generic Option and collection combinators, numeric and Unicode-aware string helpers, safe parsing, stepped iterators, and capability-respecting file conveniences. See [the Phase 39 report](docs/phase39-report.md).
- **Phase 40 — Package Ecosystem Maturity (Complete):** Validates complete lockfile dependency graphs, tightens SemVer prerelease rules, hardens registry transport and immutable publishing, and checks package archives against their manifests. See [the Phase 40 report](docs/phase40-report.md).
- **Phase 41 — Advanced Language Capabilities (Complete):** Adds guarded enum pattern matching with typed, short-circuiting guard expressions and preserves compile-time exhaustiveness. See [the Phase 41 report](docs/phase41-report.md).
- **Phase 42 — Production Audit & Feature Freeze (Complete):** Aligns the current language specification, EBNF, architecture, and release policy; records the bytecode/runtime compatibility baseline and freezes the 1.0 candidate language surface. See [the Phase 42 report](docs/phase42-report.md).
- **Phase 43 — Rifa'i TwinSpec (Complete):** Adds deterministic property generation, shared-source VM/Native C11 differential execution, reproducible seeds, automatic failure shrinking, and saved regression reproducers without changing language syntax or runtime semantics. See [the TwinSpec guide](docs/twinspec.md) and [Phase 43 report](docs/phase43-report.md).
- **Phase 44 — Runtime Security & Reliability (Complete):** Bounds recursive parser, bytecode type-metadata, and host-provided nested-value validation; converts deeply nested LSP JSON into protocol errors; adds deterministic source fuzzing and bytecode mutation tests. Bytecode v8, language semantics, native ABI, and package protocol remain unchanged. See [the Phase 44 report](docs/phase44-report.md).
- **Phase 45 — Runtime Observability & Diagnostics (Complete):** Adds opt-in VM profiling, bounded per-instruction traces, per-opcode/function/source-line counters, Chrome Trace export, and source-aware runtime call stacks with partial failure profiles. No language syntax, runtime semantics, bytecode v8, or native ABI changes. See [the observability guide](docs/runtime-observability.md) and [Phase 45 report](docs/phase45-report.md).
- **Phase 46 — Performance Analysis & Optimization Intelligence (Complete):** Adds profile-driven hotspot ranking, evidence-labeled optimization leads, robust timing dispersion (median absolute deviation), and environment-aware benchmark comparison for VM/compiler and native measurements. No automatic code rewriting or machine-dependent performance claims. See [the performance guide](docs/performance-intelligence.md) and [Phase 46 report](docs/phase46-report.md).
- **Phase 47 — Release Candidate & Production Acceptance (Implementation complete; owner release gates remain):** Adds an executable release audit, strict published-release preflight, explicit legal/publisher/branch-protection/local acceptance gates, and a clean-machine checklist. No language or runtime compatibility changes. See [the production acceptance guide](docs/production-acceptance.md) and [Phase 47 report](docs/phase47-report.md).
- **Phase 48 — Assurance Engine Architecture & TwinSpec Integration (Complete):** Adds `rifai assure` and `rifai-assure`, a strict project assurance manifest, safe discovery, compiler/bytecode/VM and optional Native checks, unified TwinSpec and golden-test results, and versioned JSON/Markdown reports. Tooling-only: no source syntax, bytecode v8, runtime semantics, Native ABI, or package protocol changes. See the [Assurance Engine guide](docs/assurance-engine.md) and [Phase 48 report](docs/phase48-report.md).
- **Phase 49 — Advanced Property-Based & Stateful Testing (Complete):** Extends TwinSpec with deterministic array, struct, enum, and generic-value generators; stateful operation sequences with numeric reference models; recursive composite shrinking and sequence minimization; and machine-readable replay artifacts. Added repository acceptance suites and Assurance CI coverage. Tooling-only: no language syntax, bytecode v8, runtime semantics, Native ABI, or package protocol changes. See the [TwinSpec guide](docs/twinspec.md) and [Phase 49 report](docs/phase49-report.md).
- **Phase 50 — Contracts, Invariants & Model-Based Verification (Complete):** Adds named preconditions, postconditions, and invariants to TwinSpec; guarded stateful commands; pre/post model snapshots; contract-specific failure evidence; and contract coverage in Assurance reports. Tooling-only: the frozen language syntax, bytecode v8, VM/Native runtime semantics, Native ABI, and package protocol remain unchanged. See the [TwinSpec guide](docs/twinspec.md) and [Phase 50 report](docs/phase50-report.md).
- **Phase 51 — Advanced Generic Collections (Complete):** Expands `@std/collections` with generic search, safe lookup/removal/insertion, slicing, partitioning, flat-map, zip/enumerate, stable numeric sorting, chunk/window operations, and generic Stack, Queue, Set, and Map containers. Built only on existing generic structs and typed arrays; no language syntax, bytecode v8, runtime semantics, Native ABI, or package protocol changes. See the [generic collections guide](docs/generic-collections.md) and [Phase 51 report](docs/phase51-report.md).
- **Phase 52 — Assurance CI & Project Reports (Complete):** Adds timestamped, reproducible Assurance provenance, configuration/manifest digests, Git and GitHub Actions context, consistency validation, evidence-rich Markdown output, a machine-readable JSON Schema, and CI job-summary/downloadable report artifacts. Tooling-only; the frozen language and runtime contracts remain unchanged. See the [Assurance Engine guide](docs/assurance-engine.md) and [Phase 52 report](docs/phase52-report.md).
- **Phase 53 — Consolidated Stabilization & Pre-1.0 Readiness (Implementation and CI complete):** Adds bounded recursive TwinSpec generators and structured reference models, self-contained replay bundles, deterministic isolated fuzzing across the frontend/bytecode/runtime/LSP/DAP boundaries, opt-in Native profiling, dual VM/Native Assurance with v1 report compatibility, and stable O(n log n) generic collection sorting with benchmark evidence. No language syntax, type-system, bytecode, Native ABI, or package protocol changes. See the [Phase 53 report](docs/phase53-report.md).
- **Phase 54 — Effect System & Capability Security (Complete):** Adds inferred closed effect rows and explicit function/lambda/callback/trait contracts, fixed-point direct and indirect effect propagation, generic callback bounds, Bytecode v9 effect metadata with v1–v8 read compatibility, and host-owned scoped capabilities enforced at VM and Native C11 boundaries. File access is deny-by-default with independent read/write roots, CLI support, traversal/symlink protection, and regression coverage. See the [effect and capability guide](docs/effects-and-capabilities.md), [Phase 54 RFC](docs/phase54-effects-rfc.md), and [Phase 54 implementation report](docs/phase54-report.md).
- **Phase 55 — Structured Concurrency & Task Runtime (Complete):** Adds task fn, scope, spawn, await, and cancel; scope-owned Task<T> handles; deterministic FIFO run-to-completion scheduling in the Python VM; automatic child joins on scope/function exit; cancellation and failure propagation; inherited Phase 54 effects/capabilities; and Bytecode v10 metadata/instructions with v1–v9 read compatibility. Phase 58 adds a restricted Native worker-pool target for allocation-free float/bool task call graphs; other task graphs remain explicitly unsupported. See the [structured-concurrency guide](docs/structured-concurrency.md), [Phase 55 RFC](docs/phase55-structured-concurrency-rfc.md), and [Phase 55 report](docs/phase55-report.md).
- **Phase 56 — Actor Model & Safe Data Isolation (Complete):** Adds source-level actor declarations, typed Actor<T> references, send/ask messages, private actor state, deterministic bounded FIFO mailboxes, compiler-checked Sendable aggregate transfer, copy-isolated runtime boundaries, Bytecode v11 actor metadata/opcodes, and VM/debugger/GC integration. Phase 58 adds Native Actors for float/bool state and messages, synchronized FIFO mailboxes, and parallel execution across independent actors; unsupported actor contracts remain explicitly rejected. See the [Actor Model guide](docs/actor-model.md), [Phase 56 RFC](docs/phase56-actors-rfc.md), and [Phase 56 report](docs/phase56-report.md).
- **Phase 57 — Deterministic Record & Replay (Event-Level):** Adds trace format v1 with SHA-256 event chaining, strict source/lockfile/runtime compatibility, default secret redaction, replayable VM file effects, shared task/actor scheduling events, first-divergence diagnostics, privacy-preserving capability-root fingerprints, compact trace serialization, and `rifai record`, `rifai replay`, and `rifai debug --replay` tooling. It is tooling/runtime instrumentation only: Bytecode v11, language syntax, Native ABI v1, and package protocol v1 remain unchanged. See the [Record & Replay guide](docs/deterministic-record-replay.md), [trace JSON Schema](docs/schemas/runtime-trace.v1.schema.json), and [Phase 57 report](docs/phase57-report.md).
- **Phase 58 — Native Parallel Execution (Complete):** Adds a configurable POSIX/Win32 worker pool, native Task<T> execution for statically verified allocation-free float/bool call graphs, and Native Actors with scalar private state, synchronized FIFO mailboxes, and parallel dispatch across independent actors. The main thread remains the managed allocator/GC owner; actor handlers are coordinated with GC through a shared/exclusive world lock. Native FFI remains serialized and parallel task/actor graphs cannot enter external C symbols. Adds ASan/UBSan/TSan coverage where supported. Source syntax, Bytecode v11, Native ABI v1, and FFI ABI v1 remain unchanged. See the [Native parallel execution guide](docs/native-parallel-execution.md) and [Native backend guide](docs/native-backend.md).
- **Phase 60 — Unified Assurance, Replay & Release Acceptance (Complete):** Adds a first-class VM record/replay acceptance check, verifies task/actor scheduler events, links checksummed traces and bounded schedule reports to a single versioned Assurance report, and makes release preflight validate the current commit, manifest, and retained evidence. External publisher, branch-protection, and local acceptance attestations remain independent owner gates. Tooling-only: no language syntax, Bytecode v11, Native ABI, or package protocol changes. See the [Phase 60 guide](docs/phase60-unified-assurance.md).

## Releases

The current development version is **0.59.0**. Release tags use the form vX.Y.Z; see the release process for building, verifying, and publishing Python distributions and the VS Code extension. The package requires Python 3.11 or newer. Phase 56 establishes the frozen pre-1.0 language/runtime baseline, Phase 57 adds event-level replay tooling, and Phase 58 adds a restricted Native parallel execution target without changing source syntax or Bytecode v11. See the [effect and capability guide](docs/effects-and-capabilities.md), [structured-concurrency guide](docs/structured-concurrency.md), [Actor Model guide](docs/actor-model.md), and [Native parallel execution guide](docs/native-parallel-execution.md). Bytecode v1–v11 remain readable; Native ABI v1 and FFI ABI v1 remain unchanged.

## License

The Rifa'i Python distribution is licensed under the **MIT License**. The SPDX license expression and license-file inclusion are declared with PEP 639 metadata in `pyproject.toml`; see [LICENSE](LICENSE) for the complete terms.

## Quick Start

```bash
python -m venv .venv
# Activate the environment, then:
pip install -e ".[dev]"

# Run the project Assurance Engine (uses rifai-assurance.toml when present)
rifai assure .

# Scaffold a new Rifa'i project (see docs/package-manager.md for the full workflow)
rifai pkg new weather-app

# Build a package from rifai.toml into verified bytecode
rifai pkg build --locked

# Build every workspace member in dependency-first order
rifai pkg --project examples/workspace workspace build

# Compile a Rifa'i program to a portable .rbc file (optimization is on by default)
python -m rifai compile examples/phase5_optimization.rif

# Build a standalone native executable (requires Clang or GCC)
rifai native examples/phase24_native_backend.rif -o phase24-native --emit-c phase24-native.c

# Enable sandboxed text-file functions explicitly (source-directory root)
rifai native examples/file-io.rif --allow-file-io -o file-io

# Run the native executable directly
./phase24-native

# Run source through the Python-hosted reference VM
python -m rifai run examples/phase5_optimization.rif

# Compile without optimization for debugging/comparison
python -m rifai compile examples/phase5_optimization.rif --no-optimize

# Run an already compiled bytecode file
python -m rifai run examples/phase5_optimization.rbc

# Inspect compiled bytecode
python -m rifai disasm examples/phase5_optimization.rbc

# Debug source execution with the interactive debugger
rifai debug examples/phase7_debugger.rif --breakpoint 4

# Export the complete compiler pipeline as structured JSON
rifai inspect examples/hello.rif -o hello.inspect.json

# Profile VM execution and export an instruction timeline
rifai profile examples/hello.rif -o hello.profile.json

# Export a Chrome Trace Event timeline (open the JSON in Perfetto)
rifai profile examples/hello.rif --format chrome-trace -o hello.trace.json

# Rank dynamic hotspots and get evidence-backed optimization leads
rifai analyze-profile hello.profile.json -o hello.advice.json --format json

# Start the Language Server (VS Code runs this over stdio)
rifai-lsp
# or: rifai lsp

# Run the Phase 15 language example
rifai run examples/phase15_language_evolution.rif

# Run the Phase 16 advanced control-flow example
rifai run examples/phase16_advanced_control_flow.rif

# Run the Phase 17 algebraic data types example
rifai run examples/phase17_algebraic_data_types.rif

# Run the Phase 18 generic functions example
rifai run examples/phase18_generics.rif

# Run the Phase 19 generic nominal types and recursive collections example
rifai run examples/phase19_generic_types.rif

# Run the Phase 20 aliased module/package example
rifai run examples/phase20_modules_memory.rif

# Run the Phase 39 standard-library expansion example
rifai run examples/phase39_standard_library.rif

# Run the Phase 41 guarded pattern-matching example
rifai run examples/phase41_guarded_matching.rif

# Start the interactive shell
rifai repl

# Format a source file in place
rifai format examples/phase21_toolchain.rif --write

# Run language-level golden tests
rifai test tests/language --verbose

# Run the multi-workload VM/compiler performance suite
python benchmarks/benchmark_pipeline.py --iterations 5000 --repeat 5

# Compare the native C11 target with the reference VM
python benchmarks/benchmark_native.py --iterations 100000 --repeat 5

# Save machine-readable benchmark results
python benchmarks/benchmark_pipeline.py --json benchmark-results.json
python benchmarks/benchmark_pipeline.py --baseline previous-results.json --json candidate-results.json
rifai compare-benchmarks previous-results.json candidate-results.json

# Run the complete test suite
python -m pytest -v
```

## CLI Reference

| Command | Purpose |
|---|---|
| rifai tokens file.rif | Inspect lexer output |
| rifai parse file.rif | Parse source and validate syntax |
| rifai ast file.rif | Print the AST |
| rifai check file.rif | Run semantic validation |
| rifai compile file.rif [-o out.rbc] [--no-optimize] | Compile source into bytecode |
| rifai native file.rif [-o executable] [--compiler CC] [-O 0..3] [--emit-c source.c] [--allow-file-io] | Compile supported language IR into a standalone C11 native executable |
| rifai run file.rif [--no-optimize] | Compile and execute source |
| rifai run file.rbc | Execute an existing bytecode module |
| rifai disasm file.rbc | Verify and disassemble bytecode |
| rifai vm file.rbc | Execute an existing bytecode module |
| rifai inspect file.rif [-o report.json] [--no-optimize] | Export tokens, AST, semantic bindings, bytecode, and optimization data as JSON |
| rifai profile file.rif or file.rbc [-o profile.json] [--format json or chrome-trace] [--max-trace-events N] | Profile VM execution and export a bounded instruction trace |
| rifai analyze-profile profile.json [--top N] [--min-share 0..1] [--format text or json] | Rank hot functions, source locations, opcode groups, and optimization leads |
| rifai compare-benchmarks baseline.json candidate.json [--format text or json] | Compare median timings, dispersion, and environment compatibility |
| rifai debug file.rif or file.rbc [-b line] [--no-optimize] | Start the interactive debugger |
| rifai debug-adapter | Start the VS Code Debug Adapter Protocol server over stdio |
| rifai lsp | Start the stdio Language Server |
| rifai repl | Start the interactive REPL |
| rifai format file.rif [--write] [--check] [-o output] | Format or validate source formatting |
| rifai test [path] [-v] | Run Rifa'i language smoke/golden tests |
| rifai twinspec suite.toml [--targets vm,native] [--seed N] [--cases N] | Run deterministic properties and compare selected execution backends |
| rifai assure [path] [--targets vm,native] [--format text,json,markdown] [-o report] | Run language, source, TwinSpec, concurrent schedule, and VM record/replay checks with one versioned assurance report |
| rifai pkg init / new / add / remove / install / update / build / publish / search / info / verify; rifai pkg workspace list / graph / check / build | Manage packages, build artifacts, dependencies, lockfiles, workspaces, and registries |

## Package Manager and Standard Library

Phase 27 adds the project and package workflow without changing the compiler's existing source syntax. Create a project with `rifai pkg new my-app`; declare package metadata and SemVer dependency ranges in `rifai.toml`; resolve direct and transitive packages with `rifai pkg install`; and commit `rifai.lock` for repeatable builds. Use `rifai pkg install --locked` in CI, `rifai pkg verify` to audit the installed tree, and `rifai pkg update` only when intentionally refreshing compatible versions.

Phase 31 adds `rifai pkg build` to compile a package's manifest entry into `build/rifai/<package-name>.rbc`. For multi-package repositories, `rifai pkg workspace build` validates the dependency graph and builds members in deterministic dependency-first order. Both commands accept `--locked`; use that flag in CI to avoid silently changing dependency versions. See [the Phase 31 report](docs/phase31-report.md) and the [complete build instructions](docs/package-manager.md#workspaces).

Packages are immutable SemVer releases in a local or HTTPS registry. The package manager verifies archive SHA-256 before extraction and records a tree digest in the lockfile. Package code is imported using `import "@package-name" as alias;`; source modules may also import a package submodule or a standard-library module under `@std`.

The standard library is organized as Rifa'i source: `@std/core`, `@std/math`, `@std/strings`, `@std/collections`, `@std/convert`, `@std/io`, `@std/iter`, `@std/result`, and `@std/option`. These modules pass through the ordinary parser, type checker, compiler, and runtime. See [docs/package-manager.md](docs/package-manager.md) for manifest and lockfile formats, CLI examples, registry protocol, security boundaries, and the Python API.

## Phase 5: Optimization

The compiler enables a conservative bytecode optimization pass by default. It folds constant unary and binary expressions, deduplicates constants using both their exact type and value, removes unreferenced constant-pool entries, and removes the stack-neutral `DUP; POP` pair. The pass runs on the main chunk and every function chunk.

The optimizer intentionally leaves operations that can raise at runtime (such as division or modulo by zero) untouched. When compacting instructions, the optimizer remaps absolute jump targets and preserves source locations. It refuses to fold an expression if a jump enters the middle of that expression, and it does not remove a DUP/POP pair when a jump targets either instruction. The generated module is verified again after optimization. Use `Compiler(optimize=False)` or the CLI `--no-optimize` flag to compare output or investigate generated instructions.

## Runtime and File Hardening

The VM bounds instruction count, operand-stack depth, call depth, local-frame size, integer bit length, individual string length, total captured output, array items, and file bytes. File I/O is disabled in the embedded VM API unless the host supplies an explicit project-root capability. Limits are configurable through `VirtualMachine(...)`. Invalid limit values and malformed initial-global inputs are rejected explicitly.

Bytecode deserialization enforces the 16 MiB file limit and validates the complete input before execution. File writes use a temporary file in the destination directory followed by an atomic replacement, avoiding partially written `.rbc` files. The verifier also validates source-map coordinates and enforces structural complexity limits.

## Benchmarks

Run `python benchmarks/benchmark_pipeline.py` to compare optimized and unoptimized compilation output and VM execution. Timing summaries include median, median absolute deviation (MAD), standard deviation, and raw samples. Save a baseline with `--json`, then pass it back through `--baseline` or compare two reports with `rifai compare-benchmarks`. Comparisons are only treated as comparable when Python, platform, processor, and workload size match. See [benchmarks/README.md](benchmarks/README.md) and [the Phase 46 guide](docs/performance-intelligence.md).

## Phase 4 Capabilities

The code generator consumes the same AST instances and SemanticResult bindings produced by the frontend. It does not repeat name resolution. Symbols are mapped to deterministic local slots or global names, preserving lexical shadowing and nested block scope.

Each function is compiled into its own code chunk. Calls use isolated call frames with independent instruction pointers and local arrays. Arguments are checked against the function signature; recursive and mutually recursive calls are supported. Return values are passed back on the caller's operand stack.

The bytecode format is version 2. The reader retains support for version 1 modules that do not contain function chunks. Version 2 modules store function signatures and code chunks in a function table.

## Testing

The suite covers lexical and syntactic analysis, generic structs/enums/functions and type bounds, explicit and inferred generic arguments, recursive arrays and nominal arrays, algebraic enum payloads and exhaustive matching, imports, inferred declarations, typed-array construction/indexing/mutation, standard-library functions, sandboxed file I/O, bytecode versions 1–7, VM operations, source compilation, control flow, local/global variables, function calls, recursion, optimization parity, optimizer invariants, resource limits, and CLI workflows.

```bash
python -m pytest -v
```


## Phase 6: Developer Experience

Rifa'i now includes a dependency-free Python Language Server using JSON-RPC 2.0 and Content-Length framed stdio. It supports document open/change/close, full-document synchronization, UTF-16 position conversion, live lexer/parser/semantic diagnostics, completions, hover type and signature information, go to definition, references, document symbols, and function signature help. Open-document versions are checked so stale changes are ignored. The server can be launched with `rifai-lsp` or `rifai lsp`.

The VS Code extension lives in [editors/vscode](editors/vscode). It provides `.rif` language registration, syntax highlighting, snippets, Language Server diagnostics/completion/navigation, and source/bytecode debugging through the Debug Adapter Protocol. The Python compiler/VM is installed separately; configure **Rifa'i: Server Path** to the executable in the Python environment used by the workspace.\n\nThe extension is packaged as a versioned VSIX independently of the Python package. CI validates the VSIX archive and uploads it as the `rifai-vscode-extension` Actions artifact; published GitHub Releases also receive the VSIX as a release asset. Follow the [complete VS Code extension guide](editors/vscode/README.md) for build, install, configuration, debugging, and troubleshooting instructions.

Use `rifai inspect examples/hello.rif -o hello.inspect.json` to export a versioned JSON snapshot containing tokens and source offsets, the structured AST, global semantic symbols, inferred expression types, constants, main and function bytecode chunks, disassembly, optimization statistics, and source diagnostics. The schema is designed as a stable foundation for an interactive Compiler Explorer or Rifa'i Studio frontend.

The original [Phase 6 implementation report](docs/phase6-report.md) documents the language tooling design.


## Phase 7: Debugging Toolchain

Run `rifai debug program.rif` or `rifai debug program.rbc` to start the CLI debugger. Bytecode v3 embeds optional source text and per-chunk local-slot names/types, so standalone `.rbc` files can be debugged after the original source is removed. Legacy v1/v2 bytecode remains readable and executable; older files do not contain the source-level metadata.

The VS Code extension registers a Debug Adapter Protocol implementation. Open a `.rif` file, select **Debug current Rifa'i file**, and press F5; or create a `rifai` launch configuration pointing to a compiled `.rbc` file. The adapter supports entry and source-line breakpoints, continue, pause, step over/into/out, call-stack frames, locals, globals, operand stack, and embedded source retrieval. Hover/evaluate reads a direct variable name only; it does not execute arbitrary expressions.

The VM exposes immutable pre-instruction snapshots shared by both debugger interfaces. The optimizer preserves embedded metadata because local slots are not renumbered. Use `--no-optimize` in the CLI or `noOptimize` in `launch.json` to follow the direct code-generator instruction sequence. See [docs/phase7-report.md](docs/phase7-report.md) and [editors/vscode/README.md](editors/vscode/README.md).


## Phase 8: Typed Collections

Rifa'i supports statically typed homogeneous one-dimensional arrays. Supported element types are int, float, bool, and string. The type annotations are int[], float[], bool[], and string[].

Example:

```rif
let numbers: int[] = [10, 20, 30];
print(numbers[1]);
numbers[1] = 25;
push(numbers, 40);
print(pop(numbers));
print(len(numbers));
```

At the original Phase 8 release, arrays were one-dimensional and limited to primitive elements. Phase 19 extends the same homogeneous/reference semantics to structs, enums, and nested arrays of arbitrary supported concrete value types. Empty literals still require a surrounding type context.

The standard collection functions are len(string or T[]) -> int, push(T[], T) -> void, and pop(T[]) -> T. Array indexes are zero-based. The VM checks element types, bounds, empty pops, and a configurable max_array_items limit.

Bytecode v4 adds typed array construction, element access/mutation, length, append, and pop instructions. Bytecode v1, v2, and v3 remain readable and executable; collection instructions are rejected in formats older than v4. See docs/phase8-report.md, docs/language-spec.md, and docs/bytecode-spec.md.


## Phase 9: Control-Flow Graph Analysis

Rifa'i builds a read-only control-flow graph for the main chunk and every function. The graph splits bytecode at entry points, branch targets, and instructions following branch/terminal instructions. It records basic-block ranges and successor edges, then computes entry reachability to identify unreachable blocks and instruction counts.

Inspect the result with:

```bash
rifai inspect examples/phase8_collections.rif -o phase9.inspect.json
```

The JSON report includes `stages.bytecode.control_flow`, keyed by chunk name. Each graph reports block and edge counts, block offsets, successors, reachability, and reachable/unreachable instruction totals. CFG analysis is deliberately non-mutating: it does not change bytecode, debug mappings, runtime behavior, or the v4 file format. See [docs/phase9-report.md](docs/phase9-report.md).


## Phase 10: Data-Flow and Advanced Optimization

The optimizer now uses the Phase 9 CFG to propagate constant scalar values through basic blocks and merge facts conservatively at control-flow joins. A value remains known only when every reachable incoming path agrees on both its exact type and value. Known boolean conditions are lowered to an unconditional path, and unreachable blocks are removed while preserving required main/function terminators.

A block-local common-subexpression pass reuses repeated pure scalar expressions through compiler-managed local slots. It only keeps a cache when a later matching expression actually reuses it, invalidates entries when source locals change, never carries them across block boundaries, and does not treat mutable arrays or function calls as pure expressions. Global constant facts are invalidated by calls because a callee may update globals.

The optimizer retains the original conservative constant folding and DUP/POP cleanup, then verifies the resulting bytecode. It preserves source locations and debugger metadata, records generated temporary locals, keeps bytecode v1-v4 compatibility, and remains idempotent. Data-flow and CSE statistics are included in OptimizationStats and rifai inspect output.

Try the complete example:

```bash
rifai check examples/phase10_advanced_optimization.rif
rifai run examples/phase10_advanced_optimization.rif
rifai inspect examples/phase10_advanced_optimization.rif -o phase10.inspect.json
```

See [docs/phase10-report.md](docs/phase10-report.md) for implementation details and safety boundaries.


## Phase 11: Intermediate Representation and Multi-Pass Compiler

Rifa'i now exposes a typed, explicit-value IR between compiler optimization and final bytecode verification. The current transitional frontend keeps the proven AST-to-bytecode generator, then lifts its verified output into IR. Operand-stack values become virtual values, stack merges become block parameters, and jumps/branches/returns become explicit terminators. Local and global storage remain explicit operations, preserving the language's existing execution model.

The IR pipeline runs input verification, deterministic virtual-value numbering, output verification, and CFG analysis. The analyzer reports reachability, predecessors, dominator sets, immediate dominators, and loop back-edges for the main function and every function. The IR lowerer then reconstructs bytecode and verifies it before the compiler returns a successful result.

The final CompilationResult exposes ir_module, ir_stats, and ir_analysis. The same structured data is available from rifai inspect under stages.ir, stages.ir_pipeline, and stages.ir_analysis. Source locations, debug locals, function signatures, bytecode v1-v4 compatibility, and serialized .rbc format are preserved.

Example:

```python
from rifai import Compiler, IRVerifier

result = Compiler().compile("print(20 + 22);")
assert result.is_success
assert IRVerifier().verify(result.ir_module).is_valid
print(result.ir_module.as_dict())
print(result.ir_analysis.as_dict())
```

The direct IR API is documented in docs/phase11-report.md.


## Phase 15: Language Evolution

Phase 15 adds source imports, nominal records/enums, local type inference, and standard-library functions. Imports are relative to the importing file, remain inside the root project directory, and are compiled in dependency-first order into one global namespace. Import cycles, traversal, duplicate declarations, and oversized module graphs are rejected.

Structs use positional construction and dot-field reads/writes; they are mutable reference values. Enums expose immutable unit variants and same-type equality. Local declarations may omit their type annotation when the initializer provides an unambiguous type. Primitive arrays retain their existing type and runtime rules.

The standard library now includes math and conversion helpers, string search/slicing, and text file operations. File access is a VM capability: embedded hosts must explicitly enable it and set a root directory. CLI and debugger sessions restrict it to the launched program directory. Reads and writes are UTF-8 and capped at 1 MiB by default.

Bytecode v5 adds STRUCT_NEW, FIELD_GET, FIELD_SET, and ENUM_NEW, and supports nominal types in function signatures/debug metadata. The serializer, verifier, and VM continue to support v1-v4 modules. See [docs/phase15-report.md](docs/phase15-report.md), [docs/language-spec.md](docs/language-spec.md), and [docs/grammar.ebnf](docs/grammar.ebnf).


## Phase 21: Developer Toolchain

### Interactive REPL

Run `rifai repl` (or `rifai-repl`) for multi-line code and persistent variables/functions. The deterministic source transcript is recompiled for each submission; `:history`, `:reset`, `:help`, and `:quit` are available. File I/O is disabled in the REPL to avoid repeating external effects while replaying earlier submissions.

### Source formatter

Run `rifai format program.rif` to print canonical formatting, add `--write` to update the file, `-o output.rif` to write elsewhere, or `--check` for CI. Formatting first validates lexical and syntax correctness and does not rewrite invalid programs.

### Language test runner

Run `rifai test tests/language`. Each `.rif` case is compiled and executed in an isolated VM with file I/O disabled. Optional adjacent sidecars `program.rif.out` and `program.rif.err` assert output or expected diagnostics. Files without sidecars are compile-and-run smoke tests.

### Editor and debugger improvements

The LSP supports whole-document formatting, a parser quick fix for missing semicolons, and semantic rename for resolved variables/functions in the active document. Rename is validated before edits are returned. The CLI debugger supports persistent `watch` expressions such as `items[2]` and `point.x`; DAP evaluation shares the same safe path resolver. Arbitrary code is never evaluated. See [docs/phase21-report.md](docs/phase21-report.md).


## Native C11 Backend

The native target compiles verified typed IR directly to C11 and produces a
standalone executable. It supports arbitrary-precision integers, typed and
nested arrays, structs, unit and payload enums, enum pattern matching,
functions, control flow, Unicode-aware string slicing, and the language's
supported standard-library operations. It uses liveness-aware mark-and-sweep
memory management and configurable runtime budgets. It never falls back to
the Python VM. See [docs/native-backend.md](docs/native-backend.md) for
implementation details, limits, API usage, and compatibility notes.

File I/O is disabled by default. Use rifai native program.rif
--allow-file-io to grant the native program access only within its source
directory. The runtime has POSIX and Win32 file API branches, both exercised
by the repository's Linux and Windows native-runtime CI jobs.

Native execution can be compared with the reference VM using
python benchmarks/benchmark_native.py --iterations 100000 --repeat 5.
Measurements include native process startup and are informational.


Phase 28 adds local path dependencies, workspaces, and a stable registry API with a reference server. See docs/package-manager.md and docs/phase28-report.md.


## Phase 29: Native Interoperability and FFI

Rifa'i now supports an opt-in C ABI in both directions. Use
NativeFFICompiler to build a shared library and generated C header so C hosts
can call stateless Rifa'i functions. Use NativeInteropCompiler to bind a
type-checked Rifa'i function declaration to an explicit external C symbol
when emitting native C11 source. ABI v1 supports int, float, bool, string,
and void; integer crossings are checked signed 64-bit conversions, C-to-Rifa'i
runtime traps return status codes, and string ownership is documented.
Aggregate and stateful exports are intentionally rejected. See
docs/phase29-report.md for API examples, limitations, and ownership rules.


## Phase 30: Advanced Language Evolution

The language now supports user-defined compile-time marker traits and explicit conformance checked during generic specialization, array for-in iteration (including nested and nominal element types, with correct break/continue behavior), and the generic Result<T, E> standard-library module for typed success/failure handling. These additions preserve the existing bytecode format and VM execution model. See docs/language-spec.md and docs/phase30-report.md for syntax, semantics, examples, and current boundaries.


## Phase 43: Rifa'i TwinSpec

TwinSpec is a tooling-only property and differential-testing system. It
generates deterministic inputs from a fixed seed, compiles each property's
program once to verified typed IR, executes the generated checks on the
selected targets, and compares their observable boolean results. It does not
add source syntax, bytecode instructions, or runtime behavior.

Create a TOML suite with an existing Rifa'i source file:

```toml
[twinspec]
version = 1
name = "integer arithmetic"

[[properties]]
name = "addition is commutative"
source_file = "arithmetic.rif"
expression = "add({left}, {right}) == add({right}, {left})"
cases = 250

[[properties.generator]]
name = "left"
kind = "int"
min = -10000
max = 10000

[[properties.generator]]
name = "right"
kind = "int"
min = -10000
max = 10000
```

Run the same generated cases on both backends:

```bash
rifai twinspec examples/twinspec/arithmetic.twinspec.toml --targets vm,native --seed 42
```

TwinSpec reports property failures, minimizes the first failing input in each
property, and saves a runnable `.rif` reproducer plus a JSON failure record.
Use `--no-minimize` to disable shrinking, `--cases` to override per-property
case counts, and `--json-output report.json` for a machine-readable report.
The native target requires Clang, GCC, or a compatible C compiler. Properties
should be pure: each case is generated and evaluated in order within one
isolated VM process and one isolated native process per property, so a
property must not depend on mutations from an earlier generated case.
See [docs/twinspec.md](docs/twinspec.md) for the schema, generator types,
reproducibility rules, failure artifacts, and limitations.


## Phase 44: Runtime Security & Reliability

Phase 44 strengthens untrusted-input handling without changing the language
surface. Recursive-descent parsing now stops pathological nesting with a
source-aware parser diagnostic. The bytecode verifier bounds recursive type
metadata, the VM bounds recursive validation of host-provided nested values,
and LSP/DAP reject JSON nesting deeper than 128 containers before decoding.

The deterministic security regression corpus exercises deeply nested source,
hostile bytecode type signatures, nested runtime values, protocol JSON,
160 generated source inputs, and 192 bytecode mutations. These tests are
included in the regular CI matrix and the Windows native-runtime test job.

See [docs/phase44-report.md](docs/phase44-report.md) for the exact limits,
scope, compatibility guarantees, and validation record.


## Phase 45: Runtime Observability & Diagnostics

`rifai profile program.rif -o profile.json` runs a program in the reference VM and exports a versioned JSON report with elapsed time, logical instruction and dispatch counts, opcode totals, per-function instruction/call counts, source-line counts, peak operand/call-stack depths, output size, and heap statistics. Trace storage is bounded by `--max-trace-events` (default 10,000; `0` keeps aggregate counters only).

Use `--format chrome-trace` to export an instruction timeline for Perfetto/Chrome Trace Event viewers. The report also captures program output. On runtime failure, the CLI still writes the partial profile, structured diagnostic, and source-aware call stack, while returning a nonzero exit code.

The Python API exposes `RuntimeProfiler` and `ExecutionResult.runtime_profile`; `VMRuntimeError` exposes `stack_frames`, `format_stack_trace()`, and a partial `runtime_profile` when a VM instruction faults. Profiling is opt-in; it disables VM superinstructions during that profiled run so per-opcode attribution remains exact. Consequently, profiled wall time includes instrumentation overhead and should not be used as an uninstrumented performance benchmark. See [docs/runtime-observability.md](docs/runtime-observability.md) for schema and interpretation details.


## Phase 46: Performance Analysis & Optimization Intelligence

Analyze a profile generated by rifai profile:

    rifai profile examples/hello.rif -o hello.profile.json
    rifai analyze-profile hello.profile.json
    rifai analyze-profile hello.profile.json --format json -o hello.advice.json

The advisor ranks dynamically executed functions, source locations, and opcodes. It groups scalar/control-flow, function-dispatch, array/collection, and struct-field activity into evidence-backed optimization leads. The counts represent execution frequency, not elapsed time, and recommendations are diagnostic leads rather than predicted speedups or automatic edits.

Pipeline benchmark timing samples now retain raw measurements and report median absolute deviation (MAD), standard deviation, and coefficient of variation. Use --baseline previous-results.json with benchmark_pipeline.py, or compare pipeline/native JSON reports directly:

    rifai compare-benchmarks baseline.json candidate.json

The comparator refuses cross-environment speed claims when Python, platform, processor, or workload size differ. When sample counts or dispersion are unavailable, it labels the result directional-only rather than implying statistical confidence. Bytecode v8, language semantics, native ABI, and the feature freeze are unchanged.


## Actor Model & Safe Data Isolation

Phase 56 adds a deterministic cooperative ActorSystem for Python applications
that embed Rifa'i. Actors have private state, bounded FIFO mailboxes, copied
messages and replies, request/reply futures, round-robin scheduling, and
explicit stop/failure semantics. The API is available from rifai and rifai.vm.

~~~python
from rifai import ActorSystem, ActorTransition

def counter(state, message):
    value = state + message
    return ActorTransition(value, value)

with ActorSystem(max_mailbox_size=128) as actors:
    ref = actors.spawn(counter, state=0, name="counter")
    print(actors.ask(ref, 42))
~~~

The ActorSystem is also wired into the Rifa'i language, IR, Bytecode v11 and
VM. Source code can declare actors, spawn instances, and send or ask for
messages. The execution model is deterministic and cooperative; it does not
create OS threads. The compiler provides a built-in Sendable capability for
generic bounds and explicit aggregate opt-in:

~~~rifai
struct Point { x: int, y: int, }
impl Sendable for Point;

fn transfer<T: Sendable>(value: T) -> T { return value; }
~~~

Aggregate opt-in is rejected unless every nested field or enum payload is
Sendable. The runtime still validates and copies every actual transfer.
See docs/actor-model.md and docs/language-spec.md for the supported semantics
and explicit boundaries.


## Phase 59: Concurrency Assurance & Schedule Exploration

Rifa'i now includes a bounded concurrency model checker for declarative
operation schedules. It explores interleavings across tasks, detects deadlocks
and invariant violations, applies conservative partial-order reduction,
replays failing schedules, and shrinks irrelevant operations while preserving
the state observed by the failing invariants.

Create a .schedule.json scenario and run:

~~~bash
rifai-schedule-explore examples/concurrency/message-pipeline.schedule.json --seed 42 --format json -o schedule-report.json
rifai assure .
~~~

The model checker is tooling-only. It does not claim to instrument arbitrary
native memory accesses or prove that a model matches a program. Exploration
bounds and read/write footprints are explicit; incomplete exploration cannot
pass Assurance. See docs/phase59-concurrency-assurance.md.

## Phase 60: Unified Assurance, Replay & Release Acceptance

The project manifest now runs a VM Record & Replay acceptance fixture alongside
the existing language, backend, TwinSpec, and bounded concurrency checks. The
report records the trace path, event families, integrity hashes, and replay
confirmation. Release preflight reopens the trace and schedule report, checks
their hashes and PASS states, and binds the Assurance report to the current
manifest and Git commit. Run `rifai assure . --targets vm,native --format json
-o .rifai/assurance/report.json`; see
[docs/phase60-unified-assurance.md](docs/phase60-unified-assurance.md).
