const vscode = require("vscode");
const { LanguageClient, TransportKind } = require("vscode-languageclient/node");

let client;
let outputChannel;

function getServerCommand() {
  const configured = vscode.workspace.getConfiguration("rifai").get("serverPath", "rifai");
  if (typeof configured !== "string" || configured.trim().length === 0) {
    void vscode.window.showErrorMessage(
      "Rifa'i Server Path is empty. Set it to the Rifa'i CLI executable."
    );
    return undefined;
  }
  return configured.trim();
}

function reportLanguageServerFailure(error) {
  const detail = error instanceof Error ? error.message : String(error);
  outputChannel?.appendLine("Failed to start the Rifa'i Language Server.");
  outputChannel?.appendLine(detail);
  void vscode.window.showErrorMessage(
    "Rifa'i Language Server could not start. Check 'Rifa'i: Server Path' and the Python environment. See the Rifa'i Language Server output for details."
  );
}

class RifaIDebugConfigurationProvider {
  resolveDebugConfiguration(_folder, configuration) {
    const editor = vscode.window.activeTextEditor;
    if (!configuration.type && editor && editor.document.languageId === "rifai") {
      configuration.type = "rifai";
      configuration.request = "launch";
      configuration.name = configuration.name || "Debug current Rifa'i file";
    }
    if (configuration.type !== "rifai") return configuration;
    if (!configuration.request) configuration.request = "launch";
    if (!configuration.program) {
      if (!editor || editor.document.languageId !== "rifai") {
        void vscode.window.showErrorMessage(
          "Open a .rif file or set 'program' in the Rifa'i launch configuration."
        );
        return undefined;
      }
      configuration.program = editor.document.uri.fsPath;
    }
    return configuration;
  }
}

class RifaIDebugAdapterDescriptorFactory {
  createDebugAdapterDescriptor(session) {
    const command = getServerCommand();
    if (!command) return undefined;
    const cwd = session.workspaceFolder ? session.workspaceFolder.uri.fsPath : undefined;
    return new vscode.DebugAdapterExecutable(command, ["debug-adapter"], { cwd });
  }
}

function activate(context) {
  outputChannel = vscode.window.createOutputChannel("Rifa'i Extension");
  context.subscriptions.push(outputChannel);

  const command = getServerCommand();
  if (!command) return;

  const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
  const serverOptions = {
    command,
    args: ["lsp"],
    transport: TransportKind.stdio,
    options: { cwd: workspaceFolder ? workspaceFolder.uri.fsPath : undefined }
  };
  const watcher = vscode.workspace.createFileSystemWatcher("**/*.rif");
  const clientOptions = {
    documentSelector: [{ scheme: "file", language: "rifai" }],
    synchronize: { fileEvents: watcher },
    outputChannelName: "Rifa'i Language Server"
  };

  client = new LanguageClient("rifai", "Rifa'i Language Server", serverOptions, clientOptions);

  context.subscriptions.push(
    watcher,
    vscode.debug.registerDebugConfigurationProvider("rifai", new RifaIDebugConfigurationProvider()),
    vscode.debug.registerDebugAdapterDescriptorFactory("rifai", new RifaIDebugAdapterDescriptorFactory())
  );

  // start() returns a Promise, not a VS Code Disposable. Stop it explicitly on deactivation.
  void client.start().catch(reportLanguageServerFailure);
}

async function deactivate() {
  if (client) {
    const activeClient = client;
    client = undefined;
    await activeClient.stop();
  }
}

module.exports = { activate, deactivate };
