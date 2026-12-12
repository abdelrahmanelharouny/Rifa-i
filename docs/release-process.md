# Rifa'i Release Process

This document defines the repeatable release path for the Python compiler/VM
package and the VS Code extension.

## Version policy

- The Python distribution version is defined by `project.version` in
  `pyproject.toml` and mirrored by `rifai.__version__`.
- Git tags use the exact prefix form `vX.Y.Z`, for example `v0.43.0`.
- The Python package version and bytecode format version are independent.
  Phase 54 added bytecode v9 effect metadata, Phase 55 added structured-task
  metadata and instructions in bytecode v10, and Phase 56 added actor metadata
  and instructions in bytecode v11. The current source compiler emits v11,
  while the serializer, verifier, and VM retain support for v1–v11. Versions
  1–10 retain their historical schemas; the original v1–v9 payload schemas
  remain unchanged. A package release must not bump the
  bytecode format unless the serialized contract actually changes.
- The VS Code extension has its own version in
  `editors/vscode/package.json`. Bump it only when the extension itself
  changes; it does not have to match the Python distribution version.

## 1.0 candidate feature freeze

Phase 42 established the initial compatibility candidate. Before the 1.0.0 release decision, Phase 54 was accepted as a pre-1.0
language/runtime extension for closed effect rows and capability metadata.
Phase 55 was accepted as a pre-1.0 structured-concurrency extension,
providing task functions, lexical scopes, scope-owned Task<T> handles, and
deterministic cooperative scheduling in bytecode v10. Phase 56 was then
accepted as a pre-1.0 actor-isolation extension, adding the Actor<T> source
model, compiler-checked Sendable capability, deterministic mailbox scheduling,
and bytecode v11 actor metadata/opcodes. The 1.0 candidate language/runtime baseline is
therefore re-established at Phase 56. Phase 57 adds deterministic event-level
record/replay tooling only; it does not extend source syntax, type-system or
bytecode contracts. The 1.0 candidate feature freeze preserves closed effect rows, structured concurrency, actor isolation, and Sendable-checked message transfer. The baseline freezes these contracts. From this point onward, the following public contracts are frozen:

- Source syntax and static typing, including the accepted `!{...}` effect-row
  annotations, task functions and scopes, Task<T> ownership, actor declarations,
  Actor<T> references, typed `send`/`ask` messages, Sendable requirements,
  evaluation order, and runtime semantics.
- The public `@std` module/function surface and documented behavior.
- bytecode v11 emission and the v1–v11 reader/verifier/VM compatibility range;
  bytecode v1–v10 retain their historical schemas.
- Native C11 behavior and documented resource/diagnostic boundaries.
- Native FFI ABI v1, including its primitive-only types and ownership rules.
- Package manifest/lockfile formats, SemVer resolution behavior, and registry
  protocol v1.

Only release-blocking fixes, security fixes, correctness fixes, diagnostics,
documentation, tooling (including Phase 57 Event-Level Record & Replay), and
semantics-preserving performance work are in scope during the freeze. Such changes must preserve the Phase 56 baseline and
add regression coverage. A further source-language, type-system, bytecode,
or ABI contract change requires an explicit compatibility review, migration
plan, and owner approval; otherwise it is deferred until after 1.0.0.

The freeze is a project policy, not a claim that Rifa'i is already stable.
The package remains classified as Alpha until the final release gates are
met and the owner publishes 1.0.0.

## Verify a candidate release

From a clean checkout of the intended release commit:

```bash
python -m pip install --upgrade pip build twine
python -m pip install -e ".[dev]"
python -m pytest -v
python -m build
python -m twine check dist/*
```

Install the wheel in a clean environment, outside the repository checkout:

```bash
python -m venv .release-venv
# Windows: .release-venv\\Scripts\\activate
# Linux/macOS: source .release-venv/bin/activate
python -m pip install --no-deps dist/*.whl
rifai --version
```

The distribution must include the `@std` source modules and the native C
runtime source. The CI distribution-smoke job installs the built wheel in an
isolated environment, checks these resources, and executes a small program.

## Create a GitHub release

1. Merge the release-ready changes to `main` and verify the complete CI run.
2. Confirm `pyproject.toml` and `src/rifai/__init__.py` contain the same
   version and that `CHANGELOG.md` describes the candidate.
3. Create a Git tag matching that version (for example, `v0.43.0`) and publish
   a GitHub Release for that tag.
4. The `Release` workflow builds a wheel, source distribution, and VS Code
   VSIX, validates the Python distributions, and uploads them as workflow
   artifacts.

The workflow rejects a release tag that does not match the Python package
version. Before building any release artifacts, it runs the strict
production-acceptance audit and refuses to proceed while the license or any
owner-controlled release attestation is missing. It does not create or publish
a GitHub release on its own.

See [the production acceptance guide](production-acceptance.md) for the
repository audit, required owner attestations, and clean-machine checklist.

## Optional PyPI publishing

PyPI publishing is deliberately disabled by default. Before enabling it:

1. Create/claim the `rifai` project on PyPI under the intended owner.
2. Configure a PyPI Trusted Publisher for this GitHub repository, the
   `.github/workflows/release.yml` workflow, and the `pypi` environment.
3. Create the GitHub repository environment named `pypi` and add any desired
   deployment protection rules.
4. Set the repository Actions variable `PYPI_PUBLISH_ENABLED=true`.
5. Publish a GitHub Release for a version tag. The workflow uses the OIDC
   trusted-publishing action; it does not store a PyPI API token in GitHub
   Secrets.

Without all of those prerequisites, the workflow builds and stores release
artifacts but skips PyPI upload. Do not enable the variable until the trusted
publisher is configured and the package name/ownership has been verified.

## VS Code extension distribution

The main CI workflow builds and validates the extension VSIX on pushes and pull requests, then uploads it as the `rifai-vscode-extension` workflow artifact for direct download. The published-release workflow independently rebuilds and validates the versioned VSIX, uploads a retained Actions artifact, and attaches the `.vsix` file to the published GitHub Release as a downloadable release asset.

The extension version in `editors/vscode/package.json` is independent from the Python distribution version. Package and smoke-test the VSIX with **Extensions: Install from VSIX...** before any Marketplace distribution.

Marketplace publishing is intentionally manual: it requires a Marketplace
publisher account and a secret Personal Access Token. Use the publisher's
approved credential workflow; never commit the token to the repository or
place it in package metadata.

## Publication prerequisites and owner decisions

The repository workflow can build and validate artifacts without publishing
them. The Python package's MIT license and ownership terms are now recorded:
`pyproject.toml` declares the SPDX expression `MIT`, `license-files`
includes the root `LICENSE`, and CI verifies both files are present in the
wheel and source distribution. The VS Code extension's existing MIT metadata
is separate from the Python package metadata.

Before public publication, the maintainer must still verify that all
first-party contributions may be distributed under MIT and that any
third-party code or assets retain required notices and compatible terms.

Before PyPI publication, independently verify that the `rifai` project name
is available or controlled by the intended owner, configure the GitHub
Trusted Publisher for this exact repository/workflow/environment, and only
then enable `PYPI_PUBLISH_ENABLED=true`. Do not store a PyPI token in the
repository. Marketplace publication remains a separate manual action and
requires an authorized publisher account and secret token.

## Release review checklist

- [ ] Main-branch CI and distribution-smoke jobs pass.
- [ ] Python package version and `rifai.__version__` match the tag.
- [ ] Changelog and public documentation describe the release.
- [ ] Wheel and source distribution pass `twine check`.
- [ ] Clean-wheel install includes standard-library modules and native runtime.
- [ ] Native compiler smoke test succeeds on supported CI platforms.
- [x] The Python distribution declares MIT using PEP 639 and includes the
      complete root LICENSE text in wheel and source distributions.
- [ ] The maintainer confirms that all first-party contributions are
      authorized for MIT distribution and that third-party notices/terms are
      preserved.
- [ ] PyPI trusted publishing is configured before enabling the opt-in
      publishing variable.
- [ ] CI-built VSIX artifact contains the manifest, runtime entrypoint, grammar, snippets, and production language-client dependency.\n- [ ] VSIX is attached to the published GitHub Release and installs successfully in a clean VS Code profile.\n- [ ] VSIX is installed and smoke-tested before Marketplace distribution.


## Strict production preflight attestations

Before publishing a GitHub Release, verify the external prerequisites in
`docs/production-acceptance.md`. Record each completed verification as a
repository Actions variable with the literal value `true`:

- `RIFAI_PYPI_OWNERSHIP_VERIFIED`
- `RIFAI_PYPI_TRUSTED_PUBLISHER_VERIFIED`
- `RIFAI_VSCODE_MARKETPLACE_VERIFIED`
- `RIFAI_MAIN_PROTECTION_ENABLED`
- `RIFAI_LOCAL_ACCEPTANCE_COMPLETE`

The release workflow passes these values to the strict audit. Missing or
non-true values stop artifact generation. These variables are owner
attestations and are not substitutes for checking the actual account,
environment, branch rules, or local test evidence.
