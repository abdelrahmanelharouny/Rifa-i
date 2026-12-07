# Rifa'i Production Acceptance

This document is the operational release checklist for the Python compiler/VM,
the Native C11 backend, the package ecosystem, and the VS Code extension.
Passing automated CI is necessary but does not by itself prove that external
publisher accounts, repository protection, legal ownership, or a developer's
local machine are ready.

## Automated audit

Run from the repository root:

```bash
python scripts/production_acceptance.py
python scripts/production_acceptance.py --format json
```

The audit checks repository-controlled facts: package/runtime version
consistency, changelog coverage, the Python support floor, packaged standard
library and native runtime assets, Python CI matrix, Windows native tests,
wheel/sdist smoke coverage, VS Code package metadata, Phase 51–56 regression
suites (including Windows coverage for task and actor VM features), dual VM/Native
Assurance, opt-in Native profiling, scheduled fuzz integration, collection
benchmark evidence, the post-Phase-56 1.0 compatibility baseline (closed effect
rows, structured concurrency, actor isolation, Bytecode v11 emission, and v1–v11
reading), and the safe release workflow.

Use strict mode only when all owner-controlled gates have actually been
completed:

```bash
python scripts/production_acceptance.py --strict --release-tag v1.0.0
```

A strict report exits non-zero when any check fails, is blocked, or is pending.
The regular CI audit is intentionally non-strict: it reports outstanding
owner gates without pretending that CI can verify external accounts or a
specific developer workstation.

## Owner-controlled gates

The published-release workflow reads these repository Actions variables.
Set a variable to the literal value `true` only after performing the check;
leave it unset otherwise.

| Actions variable | Required evidence before setting it |
|---|---|
| `RIFAI_PYPI_OWNERSHIP_VERIFIED` | Confirm the PyPI project name `rifai` is owned/reserved by the intended publisher. |
| `RIFAI_PYPI_TRUSTED_PUBLISHER_VERIFIED` | Confirm PyPI Trusted Publishing is configured for this exact repository, release workflow, and `pypi` environment. |
| `RIFAI_VSCODE_MARKETPLACE_VERIFIED` | Confirm the Marketplace publisher account is accessible and the extension identity/credential path is correct. |
| `RIFAI_MAIN_PROTECTION_ENABLED` | Enable main-branch protection with required CI checks and appropriate review requirements, then verify the rules in GitHub. |
| `RIFAI_LOCAL_ACCEPTANCE_COMPLETE` | Complete the clean-machine checklist below on the intended Windows development environment. |

These variables are owner attestations, not cryptographic proof. They must
not be set merely to make a workflow green. PyPI publication remains separately
disabled unless `PYPI_PUBLISH_ENABLED=true`; the Trusted Publisher action
still performs its own OIDC validation. Marketplace publication remains a
separate manual operation.

## Legal package identity

The Python distribution is licensed under the MIT License. The project uses
PEP 639 metadata in `pyproject.toml` (`license = "MIT"` and
`license-files = ["LICENSE"]`), and the complete terms are stored in the
root-level [LICENSE](../LICENSE) file. CI verifies that the SPDX expression
and license text are present in both the built wheel and source distribution.

Before public distribution, the maintainer must still confirm that all
included first-party contributions are authorized for distribution under MIT
and that any third-party material retains its required notices and compatible
terms. The VS Code extension's MIT metadata is maintained separately; the
root license is the Python distribution's explicit license declaration.

## Clean-machine acceptance checklist

Run these checks on a clean Windows machine or clean Windows user environment.
Record the OS build, Python version, C compiler version, package version, and
the exact commit tested.

- [ ] Create a fresh Python 3.11+ virtual environment and install the built wheel outside the checkout.
- [ ] Verify `rifai --version`, `rifai-lsp --version`, and the help output for REPL, formatter, test runner, TwinSpec, profiling, and benchmark comparison commands.
- [ ] Run the language test suite and representative examples.
- [ ] Compile and run a program in the common supported language subset through both the Python VM and Native C11 backend; compare expected output.
- [ ] Run the Phase 55 task and Phase 56 actor regression suites through the Python VM, and verify that Native compilation rejects task-bearing or actor-bearing IR explicitly rather than generating sequential code or falling back to interpretation.
- [ ] Record a representative VM program with `rifai record`, replay it with `rifai replay`, and debug it with `rifai debug --replay`; verify file effects are not repeated, first-divergence detection works on a tampered trace, and redacted traces fail closed.
- [ ] Run `rifai profile .\\examples\\hello.rif --backend native --output native-profile.json`; validate the `rifai.native.profile.v1` document and inspect function/source-line/resource counters.
- [ ] Run `python scripts/fuzz_toolchain.py --cases 1000 --seed 5301`; retain the summary and review any crash/timeout artifacts.
- [ ] Run `python benchmarks/phase53_collections.py --sizes 64,256,512 --repeat 3 -o collections-benchmarks.json`; verify raw samples and environment metadata without applying machine-specific thresholds.
- [ ] Verify native file-I/O remains disabled by default and root-confined when explicitly enabled.
- [ ] Build a package and workspace from a clean checkout; verify locked builds and registry behavior against a test registry.
- [ ] Open a Rifa'i source file in VS Code; verify diagnostics, completion, formatting, navigation, and debugger launch/step/breakpoints.
- [ ] Install the generated VSIX into a clean VS Code profile and repeat the language/debugger smoke test.
- [ ] Reboot or start a new shell and repeat the CLI smoke test to catch PATH and environment assumptions.

CI already performs automated repository tests and Windows native-runtime
tests, and it builds the Python distributions and VSIX. The clean-machine
owner checklist is intentionally separate because the agent cannot truthfully
claim to have exercised the owner's Windows installation, VS Code profile, or
credentials.

## Release decision

A public production release is READY only when:

1. The strict automated report is entirely PASS for the exact release tag.
2. The full test, Windows native, distribution, and VSIX CI jobs pass on the
   exact candidate commit.
3. Every owner-controlled Actions variable above is set only after evidence
   has been checked.
4. The MIT package license is declared, and the maintainer has confirmed the
   ownership/permission basis for all distributed contributions.
5. The release changelog, compatibility notes, and rollback/support plan are
   reviewed by the owner.

Until then, use the current package version as a development/alpha build and
do not describe the project as a published stable 1.0.0 product.
