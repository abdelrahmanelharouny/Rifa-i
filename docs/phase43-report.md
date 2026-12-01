# Phase 43 — Rifa'i TwinSpec

## Objective

Build a deterministic property-testing and differential-execution layer that
uses the existing Rifa'i compiler, reference VM, and Native C11 backend to
detect property violations and backend behavior differences. Keep this layer
outside the language frontend and runtime so the Phase 42 1.0 candidate
feature freeze remains intact.

## Delivered

- Added a version-1 TOML suite format with named properties, inline or
  file-backed Rifa'i programs, boolean expressions, and typed generators.
- Added deterministic bounded generators for arbitrary-precision integers,
  floats, booleans, and strings.
- Derived each property's random stream from the user seed and a stable
  SHA-256 digest of its name.
- Added source-level assertion generation. Each property batch is compiled
  once into verified typed IR and bytecode, then executed on the selected
  VM and/or Native targets.
- Added tagged property-result markers so a program may print its own output
  without confusing it with generated assertion results.
- Added comparison of property truth values, marker counts, runtime success,
  and full captured output across the selected backends.
- Added bounded, deterministic failure shrinking for integer, float,
  boolean, and string inputs, with round-trip-safe decimal rendering for
  narrow float ranges.
- Added JSON failure records and minimized .rif reproducer files.
- Added a JSON suite report, deterministic seed reporting, VM-only execution,
  target selection, case overrides, timeout/step budgets, and CLI entrypoints:
  `rifai twinspec` and `rifai-twinspec`.
- Added example suites and unit/integration regression coverage, including
  VM/native differential execution when a C compiler is installed.

## Compatibility and scope

- Python package version: **0.44.0**.
- Bytecode remains **v8**; serializer/verifier/VM support for v1–v8 remains.
- No language syntax, type-system rule, evaluation semantics, bytecode
  instruction, Native ABI, package protocol, or mandatory runtime dependency
  was added or changed.
- Native execution is opt-in through the selected targets and still requires
  a compatible C11 compiler.
- File I/O is disabled by TwinSpec for both targets.
- Property suites are tooling metadata, not source modules or package
  dependencies. The tests are property checks and differential observations,
  not formal proofs.

## Validation

Validated by GitHub Actions run
[46747704910](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46747704910)
on the Phase 43 pull request:

- **613 passed** on each of CPython 3.11, 3.12, 3.13, and 3.14.
- **70 passed** in the Windows native-runtime suite, including TwinSpec's
  generated VM/native differential property test.
- VS Code VSIX packaging and archive inspection passed.
- Python **0.44.0** wheel and source distribution built successfully;
  `twine check` passed.
- The wheel installed outside the repository. The installed
  `rifai-twinspec --help` command succeeded, and the installed
  `rifai twinspec` command ran the sample arithmetic suite: **3 properties
  passed, 15 generated cases, seed 42**.
- The ordinary installed-wheel Rifa'i CLI smoke program printed `42`.

All required jobs in the workflow completed successfully.

## Known limits

- A property's generated assertions execute sequentially in one isolated
  process per backend; properties should be pure and independent of earlier
  generated inputs.
- Runtime resource budgets intentionally retain backend-specific units.
- Native math functions may differ by a final floating-point ULP on some
  platforms, and embedded NUL strings remain unsupported by Native.
- For a property that imports relative modules, a saved failure source may
  need to be replayed in the original project/module layout; the JSON failure
  record preserves the source suite and generated input values.
- Shrinking is greedy and budget-limited; it aims for a smaller reproducer,
  not a mathematically minimal counterexample.

## Completion criteria

- [x] Deterministic, typed property generators and seed handling.
- [x] Shared source compilation and VM/native execution-target selection.
- [x] Property-result and backend-output comparison.
- [x] Bounded failure shrinking and persisted reproducers.
- [x] CLI, standalone command, documentation, and example suite.
- [x] Phase 42 language feature freeze preserved.
- [x] Phase 43 CI passes on the committed branch (run 46747704910).
