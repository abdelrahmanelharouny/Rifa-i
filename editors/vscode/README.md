# Rifa'i for Visual Studio Code

Rifa'i's VS Code extension connects the editor to the Rifa'i compiler tooling. It is an editor client; it does **not** bundle the Python compiler/VM or a native C compiler.

## Features

- Registers `.rif` files as the Rifa'i language.
- TextMate syntax highlighting, bracket matching, indentation, and code snippets.
- Language Server Protocol: diagnostics, completion, hover, go to definition, find references, document symbols, and signature help.
- Debug Adapter Protocol: source breakpoints, stop-on-entry, continue, pause, step over/into/out, call stack, locals, globals, and operand-stack inspection.
- Debugging for both `.rif` source files and standalone `.rbc` bytecode modules.
- Formatting, quick fixes, and semantic rename where supported by the Language Server.

## Requirements

- Visual Studio Code **1.85.0 or newer**.
- Python **3.11 or newer** for the Rifa'i compiler, Language Server, and VM.
- Rifa'i installed in the Python environment used by the workspace.
- Clang, GCC, or a compatible C11 compiler only when building Native C11 executables. The extension and Python VM do not require one.

## 1. Install the Rifa'i runtime

From the repository root:

### Windows PowerShell

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
rifai --version
```

If `.venv` already exists, activate it and install/update the editable package:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
rifai --version
```

## 2. Build the VSIX

The extension version is independent from the Python package version.

From the repository root:

```bash
cd editors/vscode
npm install --omit=dev
npm install --global @vscode/vsce
npm run check
vsce package
```

The output is a file such as `rifai-language-1.2.1.vsix` in `editors/vscode`. The `vscode:prepublish` lifecycle runs the manifest and asset checks before packaging.

### Download a CI-built VSIX

After a successful push or pull-request CI run:

1. Open the repository's **Actions** tab.
2. Open the successful **Python Tests** workflow run.
3. Open the **Package VS Code extension** job.
4. Download the `rifai-vscode-extension` artifact.

Published GitHub Releases also receive the VSIX as a release asset.

## 3. Install the VSIX

1. Open VS Code and press `Ctrl+Shift+P`.
2. Run **Extensions: Install from VSIX...**.
3. Select the generated `.vsix` file.
4. Reload the VS Code window.

Or from PowerShell:

```powershell
code --install-extension .\rifai-language-1.2.1.vsix
```

## 4. Configure the compiler executable

The extension starts the Language Server and Debug Adapter by invoking **Rifa'i: Server Path**. Its default is `rifai`, which works when the executable is on PATH.

VS Code opened from the Start menu may not inherit an activated virtual environment. On Windows, find the executable path from the repository root after activating `.venv`:

```powershell
(Get-Command rifai).Source
```

Open **Preferences: Open User Settings (JSON)** or the workspace `.vscode/settings.json` and set the exact path:

```json
{
  "rifai.serverPath": "C:\\Users\\YOUR_USERNAME\\Projects\\Rifa-i\\.venv\\Scripts\\rifai.exe"
}
```

Replace the example with the path returned by PowerShell. Do not include extra quote characters inside the value. Then run **Developer: Reload Window**.

The Python extension's selected interpreter does not automatically select the process used by Rifa'i; `rifai.serverPath` is authoritative for both LSP and debugging.

## 5. Language Server features

Open a `.rif` file. VS Code activates Rifa'i support automatically. Try:

- Introduce a syntax or type error and inspect the Problems panel.
- Hover over variables and functions to inspect types and signatures.
- Use completion while writing declarations and calls.
- Press `F12` on a resolved symbol to go to its definition.
- Use **Format Document** to apply Rifa'i formatting.

The Language Server uses stdio. Its output is available under **View → Output → Rifa'i Language Server**.

## 6. Debug a source file

1. Open a `.rif` file.
2. Open **Run and Debug**.
3. Select **Debug current Rifa'i file**.
4. Set a breakpoint beside a line number.
5. Press `F5`.

The debugger pauses at entry by default. Use Continue, Pause, Step Over, Step Into, and Step Out. Inspect the Variables and Call Stack panels.

A launch configuration can be stored in `.vscode/launch.json`:

```json
{
  "version": "0.2.0",
  "configurations": [
    {
      "type": "rifai",
      "request": "launch",
      "name": "Debug current Rifa'i file",
      "program": "${file}",
      "stopOnEntry": true,
      "noOptimize": false
    }
  ]
}
```

## 7. Debug a compiled bytecode module

```powershell
rifai compile examples/phase7_debugger.rif -o examples/phase7_debugger.rbc
```

Create a launch configuration with `program` pointing to that `.rbc` file, then start the Rifa'i debugger. Supported bytecode versions contain embedded source and local-symbol metadata for source-level debugging.

## 8. Build a Native executable

Native compilation is separate from the VS Code extension. It requires Clang, GCC, or a compatible C11 compiler on PATH:

```powershell
rifai native examples/hello.rif -o hello.exe --emit-c hello.c
.\hello.exe
```

This generates C11 and invokes the native compiler. The resulting executable runs independently of the Python VM.

## Troubleshooting

### The Language Server does not start

- Confirm that `rifai --version` works in the activated Rifa'i environment.
- Set **Rifa'i: Server Path** to the absolute path returned by `(Get-Command rifai).Source`.
- Inspect **View → Output → Rifa'i Language Server** and **Rifa'i Extension**.
- Reload VS Code after changing the setting.

### The debugger cannot launch

- Confirm that the configured `rifai.serverPath` executable works.
- Ensure the active editor is a `.rif` file or `program` is configured in `launch.json`.
- Inspect the Debug Console and Output panels.

### Native compilation cannot find a C compiler

Install Clang or GCC and add its executable directory to PATH. This is needed only for the Native C11 target, not for diagnostics, bytecode compilation, or Python VM execution.

## Development and packaging checks

From `editors/vscode`:

```bash
npm install --omit=dev
npm run check
node --check extension.js
vsce package
```

Repository CI repeats the checks, inspects the VSIX archive and uploads it as a downloadable Actions artifact.
