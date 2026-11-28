# Phase 27 — Package Manager & Ecosystem

**Status: Complete; PR #27 CI passed on commit `099db5f`.**

## Scope delivered

- A `rifai.toml` project manifest with package name, SemVer version, package entry point, dependencies, and a configurable default registry.
- Semantic-version parsing and ordering, plus exact/partial, wildcard, caret, tilde, comparison, conjunction, and disjunction range constraints.
- Deterministic dependency resolution across direct and transitive packages, with backtracking when version constraints conflict.
- A generated `rifai.lock` that captures the exact manifest digest, all resolved versions, registry/archive metadata, archive SHA-256, dependency metadata, and the installed source-tree SHA-256.
- Locked installs, intentional updates, dependency add/remove, installed-package listing, lock/content verification, source archive creation, package publishing, registry search, and package version information.
- Local filesystem registries and an HTTPS registry protocol. Registry publishing requires GET and PUT access; an optional bearer token is read from `RIFAI_REGISTRY_TOKEN`.
- Immutable published package versions, checksum verification before extraction, bounded package/archive sizes, path traversal and drive-path protection, regular-file-only archives, symlink/special-file rejection, and staged installs with recoverable vendor/lockfile replacement.
- Package source imports (`@package` and `@package/submodule`) integrated into the existing module resolver while preserving private/public visibility, aliases, and the legacy relative import syntax.
- Bundled, source-based standard library modules: `@std/core`, `@std/math`, `@std/strings`, `@std/collections`, `@std/convert`, and `@std/io`.
- CLI and Python APIs, documentation, runnable example, and automated package-manager tests.

## Package manager commands

```bash
rifai pkg init
rifai pkg new my-app
rifai pkg add json-tools "^1.2.0"
rifai pkg install --locked
rifai pkg update
rifai pkg list
rifai pkg verify
rifai pkg remove json-tools
rifai pkg pack
rifai pkg publish
rifai pkg search json
rifai pkg info json-tools
```

Use `--project DIR` to select a project and `--registry URL_OR_PATH` to override the manifest registry. Full syntax and registry protocol are documented in [package-manager.md](package-manager.md).

## Compatibility

- Existing `.rif` single-file workflows and relative imports are unchanged.
- Existing module aliases, namespace rewriting, and public/private visibility remain the same.
- Bytecode format v7 is unchanged.
- The Python reference VM and optional native C11 backend remain separate targets; package installation does not compile native binaries.
- Package dependencies in this release are registry SemVer dependencies. Local `path = "..."` dependencies are intentionally rejected rather than being accepted as non-functional declarations.

## Validation coverage

The Phase 27 tests cover SemVer ordering/ranges, project initialization, local package publishing and installing, transitive resolution, lockfile verification/recovery, archive checksum and path traversal rejection, package imports, source standard-library imports, and CLI argument wiring. Validation on the Phase 27 PR: **463 Python tests passed** (6.66s), the Phase 27 CLI/stdlib example passed with the expected seven output lines, and **15 Windows native runtime tests passed** (1.72s). All existing phase smoke checks and the native benchmark smoke step also passed. See [PR #27](https://github.com/abdelrahmanelharouny/Rifa-i/pull/27) and [CI run #505](https://github.com/abdelrahmanelharouny/Rifa-i/actions/runs/46192671698).
