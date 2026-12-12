#!/usr/bin/env node
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "..");

function readJson(relativePath) {
  const fullPath = path.join(root, relativePath);
  assert.ok(fs.existsSync(fullPath), `Missing required file: ${relativePath}`);
  return JSON.parse(fs.readFileSync(fullPath, "utf8"));
}

const manifest = readJson("package.json");
assert.equal(manifest.name, "rifai-language");
assert.match(manifest.version, /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/);
assert.equal(manifest.main, "./extension.js");
assert.ok(manifest.publisher && manifest.engines?.vscode);
assert.ok(manifest.dependencies?.["vscode-languageclient"]);

const entrypoint = path.join(root, manifest.main);
assert.ok(fs.existsSync(entrypoint), "Extension entrypoint is missing.");
const source = fs.readFileSync(entrypoint, "utf8");
for (const symbol of ["LanguageClient", "TransportKind", "debug-adapter", "module.exports"]) {
  assert.ok(source.includes(symbol), `Entrypoint is missing expected integration: ${symbol}`);
}

const language = manifest.contributes?.languages?.find((item) => item.id === "rifai");
assert.ok(language?.extensions?.includes(".rif"), "The .rif language contribution is missing.");
assert.ok(fs.existsSync(path.join(root, language.configuration)), "Language configuration is missing.");

const grammarContribution = manifest.contributes?.grammars?.find((item) => item.language === "rifai");
assert.ok(grammarContribution, "TextMate grammar contribution is missing.");
const grammar = readJson(grammarContribution.path);
assert.equal(grammar.scopeName, grammarContribution.scopeName);
assert.ok(Array.isArray(grammar.patterns) && grammar.patterns.length > 0);

const snippetContribution = manifest.contributes?.snippets?.find((item) => item.language === "rifai");
assert.ok(snippetContribution, "Snippet contribution is missing.");
assert.ok(Object.keys(readJson(snippetContribution.path)).length > 0, "No Rifa'i snippets found.");

const debuggerContribution = manifest.contributes?.debuggers?.find((item) => item.type === "rifai");
assert.ok(debuggerContribution?.languages?.includes("rifai"), "Rifa'i debugger contribution is missing.");
assert.ok(debuggerContribution.configurationAttributes?.launch?.properties?.program);

const serverPath = manifest.contributes?.configuration?.properties?.["rifai.serverPath"];
assert.ok(serverPath && serverPath.default === "rifai", "Rifa'i server path setting is missing.");
assert.equal(manifest.scripts?.check, "node ./scripts/check-package.js");
assert.equal(manifest.scripts?.["vscode:prepublish"], "npm run check");

console.log(`Rifa'i VS Code extension metadata and assets are valid (v${manifest.version}).`);
