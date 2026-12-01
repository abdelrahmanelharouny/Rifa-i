# Phase 37 — Stability, Documentation & Release Readiness

## Objective

Make the completed language/toolchain easier to install, validate, document,
and release without changing language semantics or the bytecode v8 format.

## Delivered

### Documentation and version alignment

- Corrected the package-manager description of local path dependencies:
  they are supported for local development and workspaces, while published
  packages cannot contain non-portable path dependencies.
- Updated workspace build documentation from bytecode v7 to bytecode v8.
- Added the `@std/iter` and `@std/result` modules to the standard-library
  inventory.
- Updated the compiler architecture with the current bytecode v1–v8
  compatibility contract, short-circuit evaluation, and Phases 1–37.
- Added a versioned changelog and a complete release procedure.

### Python distribution

- Bumped the Python package to **0.38.0** in both `pyproject.toml` and
  `rifai.__version__`.
- Added package classifiers, keywords, project URLs, and optional release
  tooling metadata.
- Added a clean-wheel smoke test that verifies the `@std` source modules and
  native C runtime are present after installation, then executes a program
  using the installed CLI.

### Continuous integration

- Expanded the complete Python suite to CPython **3.11, 3.12, 3.13, and
  3.14**.
- Added a distribution job that builds wheel and source archives, runs
  `twine check`, installs the wheel in an isolated environment, and tests
  the installed command-line entry point.
- Added a VS Code packaging job that installs production dependencies,
  builds the VSIX, and inspects its archive for the extension manifest,
  grammar, client code, and bundled language-client dependency.
- Kept the Windows native runtime validation in place.

### Release automation

- Added a GitHub Release workflow triggered by published GitHub Releases.
- The workflow verifies that the tag matches the package version, builds
  Python wheel/sdist artifacts and a VS Code VSIX, and uploads distinct
  artifacts.
- PyPI publication is opt-in through the repository variable
  `PYPI_PUBLISH_ENABLED` and uses OIDC trusted publishing. No PyPI credential
  is embedded in the repository.
- Documented the required PyPI trusted-publisher and Marketplace setup.

## Compatibility

- Python requirement remains **3.11+**.
- Python distribution version: **0.38.0**.
- VS Code extension version remains **1.1.0**.
- Bytecode remains **v8**; versions 1–7 remain supported by the serializer,
  verifier, and VM.
- No source-language syntax, runtime ABI, or bytecode opcode changes.

## Validation

The Phase 37 CI run validates the complete Python suite across the declared
CPython matrix, Windows native-runtime tests, distribution build/install
smoke tests, and existing compiler/native examples. Final pass counts and
post-merge status are recorded after CI completes.

## Publisher-owned prerequisites

A root Python-package license has not been inferred from the VS Code
extension's separate metadata. The repository owner must choose and add the
Python distribution's legal license before first public PyPI publication.
PyPI publishing remains disabled until a Trusted Publisher is configured and
the `PYPI_PUBLISH_ENABLED=true` repository variable is explicitly set.
