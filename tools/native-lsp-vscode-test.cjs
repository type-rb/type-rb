"use strict";

const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const path = require("node:path");
const vscode = require("vscode");

async function waitFor(description, check) {
	const deadline = Date.now() + 20_000;
	do {
		if (await check()) return;
		await new Promise((resolve) => setTimeout(resolve, 100));
	} while (Date.now() < deadline);
	throw new Error("Timed out waiting for " + description);
}

async function checkTyping(document) {
	const replace = async (text) => {
		const edit = new vscode.WorkspaceEdit();
		edit.replace(document.uri, new vscode.Range(document.positionAt(0), document.positionAt(document.getText().length)), text);
		assert.ok(await vscode.workspace.applyEdit(edit));
	};
	const editor = await vscode.window.showTextDocument(document);
	const command = vscode.commands.executeCommand;
	const incomplete = "def greet(\n";
	await replace(incomplete);
	const start = document.positionAt(incomplete.length);
	const edits = await command("vscode.executeFormatOnTypeProvider", document.uri, start, "\n",
		{ tabSize: 2, insertSpaces: true });
	assert.equal(edits?.length, 1);
	assert.equal(edits[0].newText, "    ");
	assert.ok(edits[0].range.isEqual(new vscode.Range(start, start)));

	const prefix = "def main()\n\ttransform := ";
	await replace(prefix);
	const point = document.positionAt(prefix.length);
	editor.selection = new vscode.Selection(point, point);
	await command("editor.action.insertSnippet", { langId: "trb", name: "Function literal" });
	await command("type", { text: "word" });
	await command("leaveSnippet");
	assert.match(document.getText(), /fn\(word: String\): String\n[ \t]+return word\n[ \t]+end/);
}

async function checkFolderReload() {
	const folder = vscode.workspace.workspaceFolders[1];
	const file = vscode.Uri.joinPath(folder.uri, "main.trb");
	const config = vscode.Uri.joinPath(folder.uri, "trbconfig.jsonc");
	const settings = (uri) => vscode.workspace.getConfiguration("typerb", uri);
	assert.equal(settings(vscode.workspace.workspaceFolders[0].uri).get("standalone.mode"), "go");
	assert.equal(settings(file).get("standalone.mode"), "ruby");
	const original = await readFile(file.fsPath, "utf8");
	const document = await vscode.workspace.openTextDocument(file);
	await vscode.window.showTextDocument(document, { preview: false });
	const source = 'def main()\n\tcomment := "unsaved"\n\tputs(comment.downcase())\nend\n';
	const edit = new vscode.WorkspaceEdit();
	edit.replace(file, new vscode.Range(document.positionAt(0), document.positionAt(original.length)), source);
	assert.ok(await vscode.workspace.applyEdit(edit));
	const cursor = document.positionAt(source.indexOf("comment.downc") + "comment.downc".length);
	const command = vscode.commands.executeCommand;
	const check = async (debug, name) => {
		await waitFor(name, async () => {
			const lenses = await command("vscode.executeCodeLensProvider", file);
			const has = (action) => lenses?.some((lens) => lens.command?.command === action);
			if (!has("typerb.runProject") || has("typerb.debugFile") !== debug) return false;
			const result = await command("vscode.executeCompletionItemProvider", file, cursor);
			return result?.items.some((item) => (item.label.label ?? item.label) === "downcase");
		});
		assert.equal(document.getText(), source);
		assert.ok(document.isDirty);
		assert.equal(await readFile(file.fsPath, "utf8"), original);
	};
	await check(false, "standalone Ruby folder");
	await settings(file).update("standalone.mode", "go", vscode.ConfigurationTarget.WorkspaceFolder);
	await check(true, "standalone Go mode after settings change");
	await vscode.workspace.fs.writeFile(config, Buffer.from('{"name":"demo","mode":"trb"}\n'));
	await check(false, "new Native project");
	await command("typerb.restartLanguageServers");
	await check(false, "unsaved Native project after restart");
	await vscode.workspace.fs.delete(config);
	await check(true, "standalone Go mode after deleting the configuration");
	console.log("folder settings, project rediscovery and unsaved completion after restart passed");
}

exports.run = async function () {
	const root = vscode.workspace.workspaceFolders[0].uri.fsPath;
	const extension = vscode.extensions.getExtension("type-rb.typerb");
	assert.ok(extension, "official TypeRB extension");
	for (const folder of ["project/src", "standalone"]) {
		const uri = vscode.Uri.file(path.join(root, folder, "main.trb"));
		const helper = vscode.Uri.file(path.join(root, folder, "helper.trb"));
		const original = await readFile(uri.fsPath, "utf8");
		const document = await vscode.workspace.openTextDocument(uri);
		await vscode.window.showTextDocument(document);
		await extension.activate();
		assert.equal(document.languageId, "trb");

		const position = document.positionAt(original.indexOf("Greeting.new"));
		const findTarget = async () => {
			const items = await vscode.commands.executeCommand("vscode.executeDefinitionProvider", uri, position);
			return items?.some((item) => (item.uri ?? item.targetUri).fsPath === helper.fsPath);
		};
		await waitFor(folder + " imported record", findTarget);
		const callPosition = document.positionAt(original.indexOf("greeting_text(row)"));
		const invoke = (command, ...args) => vscode.commands.executeCommand("vscode." + command, ...args);
		const importPath = document.positionAt(original.indexOf("from helper") + "from he".length);
		const modules = await invoke("executeDefinitionProvider", uri, importPath);
		assert.ok(modules?.some(item => (item.uri ?? item.targetUri).fsPath === helper.fsPath), modules);

		const bindingEnd = document.positionAt(original.indexOf("row := Greeting.new") + "row".length);
		await waitFor(folder + " inferred type", async () => {
			const hints = await invoke("executeInlayHintProvider", uri, new vscode.Range(0, 0, document.lineCount, 0));
			return hints?.some(item => item.position.isEqual(bindingEnd) &&
				item.kind === vscode.InlayHintKind.Type && item.label === ": Greeting");
		});
		assert.equal(document.getText(), original);

		const typePosition = document.positionAt(original.indexOf("row.text") + 1);
		const types = await invoke("executeTypeDefinitionProvider", uri, typePosition);
		assert.equal(types?.length, 1);
		assert.equal((types[0].uri ?? types[0].targetUri).fsPath, helper.fsPath);
		const model = await vscode.workspace.openTextDocument(helper);
		assert.equal(model.getText(types[0].range ?? types[0].targetSelectionRange), "Greeting");

		const protocol = [
			"interface Labeler", "\tlabel(input: String): String", "end", "",
			"class Plain implements Labeler", "\t@prefix: String",
			"\tdef initialize(prefix: String)", "\t\t@prefix = prefix", "\tend",
			"\tdef label(input: String): String", "\t\treturn @prefix + input", "\tend", "end", "",
		].join("\n");
		const append = new vscode.WorkspaceEdit();
		append.insert(uri, document.positionAt(original.length), "\n" + protocol);
		assert.ok(await vscode.workspace.applyEdit(append));
		await waitFor(folder + " interface method implementation", async () => {
			const source = document.getText();
			const cursor = document.positionAt(source.indexOf("label(input") + 2);
			const items = await invoke("executeImplementationProvider", uri, cursor);
			const item = items?.find(result => (result.uri ?? result.targetUri).fsPath === uri.fsPath);
			if (!item) return false;
			const target = item.range ?? item.targetSelectionRange;
			return document.offsetAt(target.start) === source.lastIndexOf("label(input") &&
				document.getText(target) === "label";
		});
		const fieldAt = document.positionAt(document.getText().lastIndexOf("@prefix") + 4);
		const fields = await invoke("executeCompletionItemProvider", uri, fieldAt);
		const prefix = fields.items.find(item => item.label === "@prefix");
		assert.equal(prefix?.textEdit?.newText, "@prefix");
		const renameField = await invoke("executeDocumentRenameProvider", uri, fieldAt, "tag");
		const edits = renameField.get(uri);
		assert.equal(edits.length, 3);
		for (const edit of edits) {
			assert.equal(document.getText(edit.range), "prefix");
			assert.equal(document.getText()[document.offsetAt(edit.range.start) - 1], "@");
			assert.equal(edit.newText, "tag");
		}
		const remove = new vscode.WorkspaceEdit();
		remove.delete(uri, new vscode.Range(document.positionAt(original.length), document.positionAt(document.getText().length)));
		assert.ok(await vscode.workspace.applyEdit(remove));
		assert.equal(document.getText(), original);
		const references = await invoke("executeReferenceProvider", uri, callPosition);
		assert.equal(references.filter(item => item.uri.fsPath === helper.fsPath).length, 1);
		assert.equal(references.filter(item => item.uri.fsPath === uri.fsPath).length, 2);
		const rename = await invoke("executeDocumentRenameProvider", uri, callPosition, "render_text");
		assert.equal(rename.get(helper).length, 1);
		assert.equal(rename.get(uri).length, 2);
		assert.equal((await invoke("executeDocumentHighlights", uri, callPosition)).length, 2);
		const symbols = await invoke("executeDocumentSymbolProvider", uri);
		assert.ok(symbols.some(item => item.name === "main"));
		const workspaceSymbols = await invoke("executeWorkspaceSymbolProvider", "greeting_text");
		assert.ok(workspaceSymbols.some(item => item.location.uri.fsPath === helper.fsPath));
		const selections = await invoke("executeSelectionRangeProvider", uri, [callPosition]);
		// VS Code inserts word-part selections before the server's token.
		const selected = [];
		for (let item = selections[0]; item; item = item.parent) {
			selected.push(document.getText(item.range));
		}
		assert.ok(selected.includes("greeting_text"), selected);
		assert.ok(selected.some(text => text.startsWith("def main()") && text.endsWith("end")), selected);
		const folds = await invoke("executeFoldingRangeProvider", uri);
		assert.ok(folds.some(fold => fold.start === 2 && fold.end === 6));
		const legend = await invoke("provideDocumentSemanticTokensLegend", uri);
		assert.equal(legend.tokenTypes[5], "function");
		const tokens = await invoke("provideDocumentSemanticTokens", uri);
		assert.ok(tokens.data.length > 0 && tokens.data.length % 5 === 0);
		const member = original.indexOf("row.text") + "row.".length;
		await waitFor(folder + " typed member completion", async () => {
			const result = await vscode.commands.executeCommand("vscode.executeCompletionItemProvider",
				uri, document.positionAt(member), ".");
			return result?.items.some((item) => item.label === "text" && item.kind === vscode.CompletionItemKind.Field);
		});
		await waitFor(folder + " typed binding hover", async () => {
			const items = await vscode.commands.executeCommand("vscode.executeHoverProvider",
				uri, document.positionAt(member - 3));
			return items?.some((item) => item.contents.some((entry) => entry.value?.includes("row: Greeting")));
		});
		await waitFor(folder + " imported call signature", async () => {
			const call = original.indexOf("greeting_text(row)") + "greeting_text(".length;
			const help = await vscode.commands.executeCommand("vscode.executeSignatureHelpProvider",
				uri, document.positionAt(call), "(");
			return help?.activeParameter === 0 && help.signatures[0]?.label === "greeting_text(row: Greeting): String";
		});
		const start = original.indexOf("row.text");
		const edit = new vscode.WorkspaceEdit();
		edit.replace(uri, new vscode.Range(document.positionAt(start), document.positionAt(start + 8)), "1");
		assert.ok(await vscode.workspace.applyEdit(edit));
		await waitFor(folder + " unsaved diagnostic", () => vscode.languages.getDiagnostics(uri)
			.some((d) => d.severity === vscode.DiagnosticSeverity.Error && d.range.start.line === 4));
		await waitFor(folder + " definition during an unsaved error", findTarget);
		const refAt = document.positionAt(document.getText().lastIndexOf("row)") + 1);
		const local = await invoke("executeDefinitionProvider", uri, refAt);
		assert.ok(local.some(item => document.getText(item.range ?? item.targetSelectionRange) === "row"));
		assert.ok(vscode.languages.getDiagnostics(uri).some(d => d.range.start.line === 4));
		const repair = new vscode.WorkspaceEdit();
		repair.replace(uri, new vscode.Range(document.positionAt(start), document.positionAt(start + 1)), "row.text");
		assert.ok(await vscode.workspace.applyEdit(repair));
		await waitFor(folder + " diagnostic clearing", () => vscode.languages.getDiagnostics(uri).length === 0);
		await waitFor(folder + " restored definition", findTarget);
		assert.equal(document.getText(), original);
		const expression = '["Ada"].map { |name| name.upc }.first()';
		const partial = new vscode.WorkspaceEdit();
		partial.replace(uri, new vscode.Range(document.positionAt(start), document.positionAt(start + 8)), expression);
		assert.ok(await vscode.workspace.applyEdit(partial));
		const cursor = document.positionAt(start + expression.indexOf("upc") + 3);
		const use = document.positionAt(start + expression.indexOf("name.upc"));
		const parameter = document.positionAt(start + expression.indexOf("name|"));
		await waitFor(folder + " incomplete block diagnostic", () => vscode.languages.getDiagnostics(uri)
			.some(d => d.range.end.isEqual(cursor) && document.getText(d.range) === "upc"));
		await waitFor(folder + " incomplete block definition", async () => {
			const defs = await invoke("executeDefinitionProvider", uri, use);
			return defs?.some(d => (d.uri ?? d.targetUri).fsPath === uri.fsPath &&
				(d.range ?? d.targetSelectionRange).start.isEqual(parameter));
		});
		await waitFor(folder + " iteration completion in an unsaved expression", async () => {
			const result = await vscode.commands.executeCommand("vscode.executeCompletionItemProvider", uri, cursor);
			const item = result?.items.find((entry) => entry.label === "upcase" &&
				entry.kind === vscode.CompletionItemKind.Method);
			if (!item) return false;
			assert.equal(item.insertText, "upcase()");
			const range = item.range.replacing ?? item.range;
			assert.equal(document.getText(range), "upc");
			const accept = new vscode.WorkspaceEdit();
			accept.replace(uri, range, item.insertText);
			return vscode.workspace.applyEdit(accept);
		});
		assert.ok(document.getText().includes("name.upcase()"));
		await waitFor(folder + " checked member after completion", async () => {
			const items = await vscode.commands.executeCommand("vscode.executeHoverProvider", uri, cursor);
			return items?.some((item) => item.contents.some((entry) => entry.value?.includes("upcase(): String")));
		});
		const restore = new vscode.WorkspaceEdit();
		restore.replace(uri, new vscode.Range(document.positionAt(0), document.positionAt(document.getText().length)), original);
		assert.ok(await vscode.workspace.applyEdit(restore));
		assert.equal(document.getText(), original);
		const chain = "Date.new(2025, 1, 2).ye.to_s()";
		const missing = new vscode.WorkspaceEdit();
		missing.replace(uri, new vscode.Range(document.positionAt(start), document.positionAt(start + 8)), chain);
		assert.ok(await vscode.workspace.applyEdit(missing));
		const year = document.positionAt(start + chain.indexOf(".ye") + 3);
		await waitFor(folder + " completion with an import", async () => {
			const result = await vscode.commands.executeCommand("vscode.executeCompletionItemProvider", uri, year);
			const item = result?.items.find((entry) => entry.label === "year" && entry.additionalTextEdits?.length);
			if (!item) return false;
			assert.equal(item.insertText, "year()");
			assert.equal(item.additionalTextEdits.length, 1);
			const range = item.range.replacing ?? item.range;
			assert.equal(document.getText(range), "ye");
			const accept = new vscode.WorkspaceEdit();
			accept.replace(uri, range, item.insertText);
			for (const change of item.additionalTextEdits) {
				accept.replace(uri, change.range, change.newText);
			}
			return vscode.workspace.applyEdit(accept);
		});
		assert.ok(document.getText().includes("Date.new(2025, 1, 2).year().to_s()"));
		assert.equal(document.getText().split("import { Date } from trb/std/time").length, 2);
		await waitFor(folder + " accepted import resolves", async () => {
			const point = document.positionAt(document.getText().indexOf(".year()") + 2);
			const items = await vscode.commands.executeCommand("vscode.executeHoverProvider", uri, point);
			return items?.some((item) => item.contents.some((entry) => entry.value?.includes("year(): Integer"))) &&
				vscode.languages.getDiagnostics(uri).length === 0;
		});
		assert.equal(await readFile(uri.fsPath, "utf8"), original);
		const pathCursor = document.positionAt(document.getText().indexOf("trb/std/time") + "trb/std/".length);
		await waitFor(folder + " automatic import path after a slash", async () => {
			const result = await vscode.commands.executeCommand("vscode.executeCompletionItemProvider", uri, pathCursor, "/");
			const item = result?.items.find((entry) => entry.label === "trb/std/time" && entry.range);
			if (!item) return false;
			assert.equal(item.insertText, "trb/std/time");
			assert.equal(document.getText(item.range.replacing ?? item.range), "trb/std/time");
			assert.equal(item.additionalTextEdits?.length ?? 0, 0);
			return true;
		});
		const resolved = document.getText();
		const dateHeader = "import { Date } from trb/std/time\n";
		const offset = resolved.indexOf(dateHeader);
		assert.ok(offset >= 0);
		const dateCall = "Date.new(2025, 1, 2).year().to_s()";
		for (const expression of [dateCall, '"Date 🌕 #{' + dateCall + '}"']) {
			const remove = new vscode.WorkspaceEdit();
			remove.delete(uri, new vscode.Range(document.positionAt(offset), document.positionAt(offset + dateHeader.length)));
			if (expression !== dateCall) {
				const at = resolved.indexOf(dateCall);
				remove.replace(uri, new vscode.Range(document.positionAt(at), document.positionAt(at + dateCall.length)), expression);
			}
			assert.ok(await vscode.workspace.applyEdit(remove));
			const atDate = document.positionAt(document.getText().indexOf("Date.new") + 2);
			await waitFor(folder + " missing Date", () => vscode.languages.getDiagnostics(uri)
				.some((d) => d.message.includes("Date") && document.getText(d.range) === "Date" && d.range.contains(atDate)));
			const version = document.version;
			let quickFix;
			// VS Code can cancel a provider request as diagnostics arrive.
			// Wait for the action only while the same diagnostic still applies.
			await waitFor(folder + " Date import action", async () => {
				assert.equal(document.version, version);
				assert.ok(vscode.languages.getDiagnostics(uri).some((d) => d.range.contains(atDate)));
				try {
					const actions = await vscode.commands.executeCommand("vscode.executeCodeActionProvider",
						uri, new vscode.Range(atDate, atDate), vscode.CodeActionKind.QuickFix.value);
					if (!actions.length) return false;
					quickFix = actions.find((entry) => entry.title === "Add import for Date");
					assert.ok(quickFix?.edit);
					return true;
				} catch (error) {
					if (error.name === "Canceled" && error.message === "Canceled") return false;
					throw error;
				}
			});
			assert.equal(document.version, version);
			assert.ok(await vscode.workspace.applyEdit(quickFix.edit));
			assert.equal(document.getText(), resolved.replace(dateCall, expression));
			await waitFor(folder + " quick fix clears the error", () => vscode.languages.getDiagnostics(uri).length === 0);
			assert.equal(await readFile(uri.fsPath, "utf8"), original);
		}
		const revert = new vscode.WorkspaceEdit();
		revert.replace(uri, new vscode.Range(document.positionAt(0), document.positionAt(document.getText().length)), original);
		assert.ok(await vscode.workspace.applyEdit(revert));
		const binding = original.indexOf("row := ");
		const compact = new vscode.WorkspaceEdit();
		compact.replace(uri, new vscode.Range(document.positionAt(binding), document.positionAt(binding + 7)), "row:=");
		assert.ok(await vscode.workspace.applyEdit(compact));
		await waitFor(folder + " format document", async () => {
			const edits = await vscode.commands.executeCommand("vscode.executeFormatDocumentProvider", uri,
				{ tabSize: 4, insertSpaces: false });
			if (!edits?.length) return false;
			const formatted = new vscode.WorkspaceEdit();
			formatted.set(uri, edits);
			return vscode.workspace.applyEdit(formatted);
		});
		assert.ok(document.getText().includes("row := Greeting.new"));
		await checkTyping(document);
		assert.equal(await readFile(uri.fsPath, "utf8"), original);
		console.log(folder + " extension-host navigation, type and implementation lookup, rename, semantic tokens, diagnostics, definitions, formatting, completion, hover and signature help passed");
	}
	await checkFolderReload();
	const project = path.join(root, "repl project");
	const source = vscode.Uri.file(path.join(project, "src", "main.trb"));
	const document = await vscode.workspace.openTextDocument(source);
	await vscode.window.showTextDocument(document);
	await waitFor("run action for mode trb", async () => {
		const lenses = await vscode.commands.executeCommand("vscode.executeCodeLensProvider", source);
		assert.ok(!lenses?.some((lens) => lens.command?.command === "typerb.debugFile"));
		return lenses?.some((lens) => lens.command?.command === "typerb.runProject");
	});
	let output = "";
	let ran = false;
	const tracker = vscode.debug.registerDebugAdapterTrackerFactory("typerb", {
		createDebugAdapterTracker: () => ({
			onDidSendMessage(message) {
				if (message.event === "output" && message.body.category === "stdout") output += message.body.output;
				if (message.event === "terminated") ran = true;
			},
		}),
	});
	try {
		await vscode.commands.executeCommand("typerb.runProject", source.toString());
		await waitFor("native run to exit", () => ran);
		assert.equal(output.trim(), "run-entry");
	} finally {
		tracker.dispose();
	}
	const existing = new Set(vscode.window.terminals);
	await vscode.commands.executeCommand("typerb.startRepl");
	await waitFor("new integrated terminal", () => vscode.window.terminals.some((item) => !existing.has(item)));
	const terminal = vscode.window.terminals.find((item) => !existing.has(item));
	assert.ok(terminal, "the command must open its own REPL");
	try {
		assert.deepEqual(terminal.creationOptions.shellArgs, ["repl", "--config", path.join(project, "trbconfig.jsonc")]);
		await terminal.processId;
		const accepted = async (text) => {
			try {
				const history = JSON.parse(await readFile(path.join(root, "history.json"), "utf8"));
				return history.includes(text);
			} catch (err) {
				if (err.code === "ENOENT" || err instanceof SyntaxError) return false;
				throw err;
			}
		};
		terminal.sendText('name := "Ada"');
		await waitFor("first terminal submission", () => accepted('name := "Ada"'));
		terminal.sendText("name.upc\t");
		await waitFor("tab completion in the integrated terminal", () => accepted("name.upcase()"));
		terminal.sendText(":quit");
		await waitFor("clean REPL exit", () => terminal.exitStatus?.code === 0);
		assert.equal(document.isDirty, false);
		console.log("integrated terminal REPL launch and Tab completion passed");
	} finally {
		terminal.dispose();
	}
};
