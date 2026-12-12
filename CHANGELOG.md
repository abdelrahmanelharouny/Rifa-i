# Changelog

## VS Code Extension 1.2.1 (2026-12-12)

- Hardened Language Server startup failure handling and added an explicit Rifa'i Extension output channel.
- Corrected extension lifecycle handling so the LanguageClient start promise is not registered as a VS Code disposable; shutdown remains explicit.
- Added a dependency-free manifest and asset validation script, pre-package validation, and a package ignore list for development-only files.
- Added a CI artifact containing the verified VSIX and SHA-256 checksum on pushes and pull requests.
- Updated release packaging to attach the VSIX directly to published GitHub Releases while preserving the separate extension/Python version tracks.
- Expanded the installation guide with Windows virtual-environment configuration, debugger setup, native-toolchain boundaries, and troubleshooting.


## 0.59.0 — Phase 58: Native Parallel Execution

- Added a native C11 worker pool using POSIX threads on Linux/macOS and Win32 threads on Windows, with bounded worker count, synchronized job publication, draining shutdown, and worker activity metrics.
- Added Native lowering and execution for structured task scopes, spawn, await, and cancel. Each scope joins all children; task results and worker failures are synchronized and propagated deterministically in scope order.
- Enabled only statically verified allocation-free float/bool task call graphs with no captures, mutable globals, I/O, built-ins, external C calls, closures, aggregate values, or nested task operations. Unsupported task graphs fail closed rather than sharing the process-global managed heap unsafely.
- Made native call-frame roots, source coordinates, instruction counters, and task-scope stacks thread-local. Managed allocation and mark-and-sweep remain owned by the main runtime thread; worker safe points never invoke the collector. Scope-owned task handles remain explicit GC roots until joined.
- Added task result/error synchronization, queued cancellation, per-task failure trapping, POSIX/Win32 mutex and condition-variable abstractions, and concurrent execution profiling metrics.
- Serialized exported Native FFI calls using a process-wide atomic gate. Native FFI modules reject task/actor bytecode, and NativeInterop modules with external bindings reject parallel task graphs.
- Added NativeCompiler(worker_count=..., sanitizers=...), native parallel regression tests, threaded FFI tests, and AddressSanitizer/UndefinedBehaviorSanitizer/ThreadSanitizer CI coverage where the toolchain supports them.
- Added Native ACTOR_NEW, ACTOR_SEND, and ACTOR_ASK for scalar float/bool actor state and messages. Each mailbox is FIFO and executes one handler at a time, while different actors execute concurrently on the native worker pool; failures from one-way messages are surfaced before process exit.
- Added a shared/exclusive heap-world lock: actor handlers hold a shared lock while updating private managed state, and mark-and-sweep takes the exclusive lock. The main runtime thread remains the only allocator/collector owner; general managed-object transfer and worker allocation remain unsupported.
- Native Actor handlers reject I/O, external C interop, closures, aggregate payloads, nested Tasks, and nested actor message operations. The broader Sendable ActorSystem remains available in the Python VM.
- Preserved source syntax, Bytecode v11, Native ABI v1, and FFI ABI v1.


## 0.58.0 — Phase 57: Deterministic Record & Replay

- Added versioned `rifai-event-trace` v1 JSON traces with canonical encoding, ordered logical events, SHA-256 per-event checksum chaining, root integrity checks, strict sequence validation, duplicate-key rejection, and bounded trace/event sizes.
- Added replay compatibility fingerprints for source hash, nearest `rifai.lock` hash, compiler/runtime and bytecode versions, Python/OS/architecture, optimization mode, and capability grants/roots.
- Added default sensitive-key/token-pattern redaction; redacted events are non-replayable and fail closed rather than substituting missing values.
- Added Python VM event capture for console output, supported file effects, task scopes/spawn/await/cancel/scheduling/completion, actor creation/message dispatch/scheduling, and a host-embedding API for input/random/clock/network/custom effects.
- Added replay that reuses recorded file-effect outcomes without repeating filesystem writes/reads, detects first divergent event, and checks terminal status/diagnostics; file-root compatibility uses privacy-preserving hashes.
- Added lossless `--compact` trace serialization that reduces JSON whitespace without deleting or reordering events.
- Added `rifai record`, `rifai replay`, and `rifai debug --replay`, formal Trace v1 JSON Schema, Phase 57 regression tests, and runtime documentation.
- Event-level capture omits deterministic pure bytecode operations. It does not capture unwrapped host/OS calls, provide CPU reverse execution, implement network/input/random/clock language intrinsics, or remove semantically meaningful events from existing traces.
- Preserved source syntax, Bytecode v11, Native ABI v1, and package protocol v1. Native C11 record/replay remains outside this phase.

## 0.57.0 — Phase 56: Actor Model & Safe Data Isolation

- Added a deterministic cooperative ActorSystem host API with opaque actor references, FIFO mailboxes, round-robin scheduling, request/reply futures, and explicit lifecycle handling.
- Added bounded mailbox/system queues, message transfer budgets, graceful/immediate stop, actor failure propagation, and scheduler re-entry guards.
- Added copy-isolated transfer validation for supported primitive and aggregate values; rejected task handles, closures, foreign actor references, cyclic graphs, and unknown host objects.
- Added the compiler-checked Sendable marker capability: primitive by-value transfer, element-checked arrays, explicit aggregate opt-in, and recursive field/enum-payload validation.
- Added source-level actor declarations, typed message validation, actor-aware IR and Bytecode v11 metadata/opcodes, and VM execution through isolated actor mailboxes.
- Added Phase 56 actor runtime/language tests and documentation. Native parallel actor execution remains outside this release.
- Final stabilization bounds lifetime actor creation, retires terminal actors from scheduler queues, releases stopped-actor callbacks/state, and adds Windows coverage for structured concurrency and actors. Release metadata and the pre-1.0 baseline now consistently identify version 0.57.0 and Bytecode v11.

## 0.56.0 — Phase 55: Structured Concurrency & Task Runtime

- Added the Task<T> handle type with lexical task-scope ownership and conservative no-escape rules across calls, returns, arrays, nominal fields, assignments, and closure captures.
- Added task fn, scope, spawn, await, and cancel language constructs, semantic validation, IR lowering, and task-aware effect propagation.
- Added a deterministic FIFO scheduler to the Python VM with automatic scope joins, frame-return unwinding, queued-task cancellation, fail-fast child error propagation, and task nesting limits.
- Propagated the immutable host capability policy into child task VMs and included scheduler-owned task arguments/results in heap tracing.
- Added Bytecode v10 task function metadata and task opcodes while preserving the v1–v9 decoding schemas.
- Added explicit Native C11 rejection for structured-task IR; Native task scheduling and parallel execution remain outside this phase.
- Added Phase 55 runtime, ownership, cancellation, capability, compatibility, and control-flow regression coverage and updated the release baseline.

## 0.55.0 — Phase 54

- Added inferred source-level effect rows and closed effect contracts for functions, lambdas, and callback types (ConsoleWrite, FileRead, FileWrite, and State).
- Added fixed-point call-graph effect propagation and generic higher-order callback effect-bound validation.
- Added Bytecode v9 function and entry-point effect metadata while preserving bytecode v1–v8 reading and the prior v1–v8 schemas.
- Added host-controlled CapabilityPolicy with least-privilege defaults and separate canonical roots for file reads and writes.
- Enforced capability requirements at VM entry and at effectful operations; added equivalent Native compiler and generated C runtime guards.
- Changed CLI file access to deny-by-default; added --file-read-root and --file-write-root, retaining --allow-file-io as a compatibility convenience.
- No Native ABI v1, FFI ABI v1, package protocol v1, standard-library surface, or runtime third-party dependency changes.
- Fixed effect inference for nested/curried closure invocations so known pure closures do not acquire unrelated dynamic capabilities; added VM/Native regressions for factory and returned-closure effects.
- Aligned Python VM and Native file-path validation, rejected dot/traversal/non-portable paths and symlink escapes, and covered independent CLI read/write root grants.
- Added Phase 54 to the production-acceptance gate and re-established the pre-1.0 baseline at closed effect rows and Bytecode v9 emission with v1–v9 read compatibility.
## 0.54.0 — Phase 53

- Added bounded recursive TwinSpec generators and multi-field numeric reference models.
- Added self-contained replay ZIPs for minimized TwinSpec failures.
- Replaced generic collection insertion sort with stable O(n log n) bottom-up merge sort.
- Added opt-in Native function/source-line profiling with allocation, GC, and call-depth evidence.
- Added deterministic isolated mutation fuzz campaigns and reproducible collection benchmarks.
- Enabled repository Assurance for VM and Native and validated reports against the published JSON Schema.
- Preserved old Assurance v1 report compatibility and included resolved Native compiler identity in new fingerprints.
- Preserved frozen syntax, type-system rules, bytecode v8, Native ABI v1, and package protocol v1.

## 0.53.0 — Phase 52

- Added timestamped Assurance provenance with a stable configuration fingerprint, manifest SHA-256, report identifier, execution duration, Git revision, and allowlisted GitHub Actions context.
- Expanded Markdown reports with per-check evidence, structured finding details, CI metadata, revision information, and reproducibility hashes while retaining the `rifai.assurance.report.v1` identifier.
- Added a standard-library-only report validator/Markdown exporter and a published JSON Schema for external report consumers.
- Upgraded Assurance CI to validate report consistency, publish a Markdown job summary, and retain JSON, Markdown, TwinSpec, and failure artifacts.
- Tooling-only: no language syntax, bytecode v8, compiler/runtime semantics, Native ABI, package protocol, or mandatory dependencies changed.


## 0.52.0 — Phase 51

- Expanded `@std/collections` with generic safe lookup, equality-based search and de-duplication, insertion/removal, copying, bounded slicing, predicate slicing, flat-map, partition, zip/zip-with, enumerate, chunk, windows, and stable numeric sort/min/max operations.
- Added generic `Pair<T,U>` and `Indexed<T>` result shapes plus mutable Stack, Queue, Set, and insertion-ordered Map containers backed by the existing typed-array runtime.
- Added VM/Native parity, bytecode/IR round-trip, generic-bound rejection, and full acceptance-example coverage.
- Preserved all Phase 39 collection function names and behavior; no source grammar, compiler, bytecode v8, runtime/ABI, package protocol, or mandatory dependency changes.

## 0.51.0 — Phase 50

- Added named precondition, postcondition, and invariant contracts to TwinSpec while retaining suite format v1 compatibility.
- Added guarded stateful command sequences with explicit pre-state/post-state snapshots; rejected commands are skipped without mutating the reference model.
- Added a restricted, non-eval precondition evaluator, per-contract/per-backend failure diagnostics, vacuity detection, and contract coverage in JSON reports.
- Integrated contract failures with deterministic shrinking, added a model-based account example, and extended the Assurance CI gate.
- Preserved frozen language syntax, bytecode v8, VM/Native runtime semantics, Native ABI, package protocol, and mandatory dependency set.

## 0.50.0 — Phase 49

- Extended TwinSpec with deterministic primitive-array, struct-constructor, enum-variant, and generic nominal-value generators.
- Added stateful property mode with independent generated operation sequences, shared per-sequence execution state, a restricted numeric reference-model transition language, and post-step model assertions.
- Added recursive in-domain shrinking for arrays, structs, and enums plus stateful sequence chunk deletion and model-state recomputation.
- Extended failure JSON and runnable Rifa'i reproducers with composite values, initial/minimized sequences, failing step indices, and replay metadata.
- Added representative composite/stateful suites to the repository Assurance manifest and CI, with no source syntax, bytecode v8, VM/Native runtime, ABI, or package protocol changes.


## 0.49.0 — Phase 48

- Added the project-level Rifa'i Assurance Engine with strict manifest validation and safe default discovery.
- Added source assurance for compile, bytecode verification, VM execution, and optional Native C11 execution with output parity checks.
- Integrated language golden tests and TwinSpec with unified structured findings, reproducible configuration, and persistent failure artifacts.
- Added versioned JSON/Markdown/text reports, `rifai assure`, and the standalone `rifai-assure` console entrypoint.
- Added the repository assurance manifest, regression coverage, documentation, and CI acceptance job while preserving source syntax, bytecode v8, runtime semantics, Native ABI, and package protocol.

## 0.48.0 — Phase 47

- Added an executable production-acceptance audit with explicit repository, legal, distribution, and owner-controlled release gates.
- Added strict release preflight, exact tag/version checks, license enforcement, and owner attestations for publisher, branch-protection, and local acceptance requirements.
- Added regression coverage and CI reporting for release readiness while keeping language semantics and bytecode v8 frozen.
- Selected the MIT License for the Python distribution, added the complete root license text, and declared SPDX/license-file metadata using PEP 639.
- Extended CI to verify that wheel and source distributions both contain the MIT license expression and license text.

## 0.47.0 — Phase 46

- Added profile-driven hotspot analysis for functions, source lines, opcodes, and runtime pressure categories.
- Added evidence-labeled optimization leads and the rifai analyze-profile CLI command; no automatic source rewriting or speedup prediction is performed.
- Added median absolute deviation, standard deviation, coefficient of variation, and retained raw timing samples to VM/compiler and native benchmark reports.
- Added environment-aware pipeline/native benchmark comparison and the rifai compare-benchmarks command, including a baseline option for pipeline runs.
- Preserved source syntax, runtime semantics, bytecode v8, Native C11 ABI, package protocol, and the dependency-free runtime.
## 0.46.0 — Phase 45

- Added opt-in VM profiling with opcode, function, source-line, stack-depth, output, heap, and execution-time counters.
- Added bounded per-instruction tracing and Chrome Trace Event export for Perfetto-compatible timeline analysis.
- Added source-aware runtime call-stack frames and retained partial runtime profiles when an instruction fails.
- Added the `rifai profile` CLI command for `.rif` and `.rbc` programs, including JSON reports on successful and failed executions.
- Preserved source syntax, runtime semantics, bytecode v8, Native C11 ABI, package protocol, and the dependency-free runtime.

## 0.45.0 — Phase 44

- Bounded recursive-descent parser nesting and report hostile nesting as structured parser diagnostics instead of exposing host recursion failures.
- Bounded bytecode type-name validation and recursive checks of host-provided nested runtime values.
- Added a shared 128-container JSON nesting limit to LSP and DAP before decoding, with protocol-level errors for hostile payloads.
- Added deterministic malformed-source fuzzing, bytecode mutation tests, and security regression coverage on Windows CI.
- Preserved the language feature freeze, bytecode v8, Native C11 ABI, package protocol, and dependency-free runtime.

## 0.44.0 — Phase 43

- Added Rifa'i TwinSpec, a tooling-only property-testing and differential-verification runner for the reference VM and Native C11 backend.
- Added deterministic int, float, bool, and string generators with reproducible seeds and per-property case counts.
- Added automatic failure isolation/shrinking and persisted minimized Rifa'i reproducers plus machine-readable JSON reports.
- Added the `rifai twinspec` CLI command and `rifai-twinspec` console entrypoint.
- Preserved the Phase 42 language feature freeze: no source syntax, bytecode v8, runtime semantics, native ABI, package protocol, or mandatory runtime dependencies changed.

## 0.43.0 — Phase 42

- Completed a production audit of the language, bytecode, VM/native targets, package ecosystem, and distribution workflow.
- Aligned the language specification and formal EBNF with Phase 41 guarded matching and the current bytecode v8 contract.
- Corrected stale architecture documentation that described the original scalar-only native backend instead of the current runtime.
- Recorded the 1.0 candidate feature-freeze policy, compatibility boundaries, and owner-controlled publication gates.
- No language syntax, runtime semantics, bytecode opcodes, native ABI, or external runtime dependencies were added or changed.

## 0.42.0 — Phase 41

- Added guarded enum pattern matching with typed boolean guards evaluated after payload bindings.
- Preserved exhaustive match checking by excluding guarded arms from coverage and lowered guard failures to the next arm in shared VM/native IR.
- Added parser, formatter, semantic, short-circuit, VM/native, and invalid-guard regression coverage.


## 0.41.0 — Phase 40

- Validated lockfiles as complete dependency graphs before fetching archives; reject omitted, incompatible, duplicated, and unreachable dependencies.
- Tightened SemVer range parsing and prerelease eligibility; reject empty disjunctions and malformed wildcard comparators.
- Hardened registry clients and upstream storage against redirects, enforced local archive and version-metadata immutability, and validated catalog/index schemas.
- Made the reference registry verify new package archives against manifest identity, dependency declarations, and descriptions before accepting an index update.
- Added package ecosystem regression tests while retaining lockfile schema, bytecode v8, and the native ABI.


## 0.40.0 — Phase 39

- Expanded the source-based standard library with generic Option, core, and collection combinators.
- Added numeric algorithms, Unicode-aware string search/split/reverse/padding, safe integer/boolean parsing, stepped iteration, and file convenience helpers.
- Added VM/native execution coverage and packaged-resource checks while retaining bytecode v8 and the native ABI.


## 0.39.0 — Phase 38

- Added source line/column reporting to native C11 runtime failures using the shared IR source map.
- Added cross-backend tests that compare VM and native runtime-failure coordinates for string, integer, array, output, and call-depth limits.
- Preserved bytecode v8, language semantics, and the native ABI.


All notable Rifa'i compiler and toolchain changes are recorded here. Version
numbers refer to the Python distribution; the bytecode format is versioned
independently.

## 0.38.0 — 2026-12-01

### Phase 37 — Stability, Documentation & Release Readiness

- Aligned package-manager and compiler-architecture documentation with local
  path dependencies, workspace builds, and bytecode v8.
- Added release metadata, documented package support, and a consolidated
  release checklist.
- Added CPython 3.11–3.14 CI coverage and built-distribution installation
  smoke tests.
- Added a GitHub Release workflow that builds Python wheel/sdist artifacts and
  a VS Code VSIX. PyPI upload is opt-in and uses trusted publishing.

## 0.37.0 — Phase 36

- Added import-aware Language Server analysis for local and standard-library
  imports.
- Completed current-syntax highlighting in the VS Code TextMate grammar.
- Added integrated Python VM/native C11 parity coverage for closures, traits,
  iterators, typed Results, and Unicode iteration.

## 0.36.0 — Phase 35

- Added generalized trait-based iteration with associated `Item` types.
- Added standard `range` and Unicode-aware `chars` iterators.
- Preserved array `for-in` source compatibility.

Earlier development milestones are summarized in the phase reports under
[`docs/`](docs/).
