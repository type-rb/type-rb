"use strict";

const assert = require("node:assert/strict");
const { access } = require("node:fs/promises");
const { spawnSync } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");
const path = require("node:path");
const vscode = require("vscode");

async function until(read, description) {
	const deadline = Date.now() + 20000;
	while (Date.now() < deadline) {
		const result = await read();
		if (result) return result;
		await delay(50);
	}
	throw new Error(`Timed out waiting for ${description}`);
}

async function exists(filename) {
	try {
		await access(filename);
		return true;
	} catch (error) {
		if (error.code !== "ENOENT") throw error;
		return false;
	}
}

suite("Native Go application debugging", () => {
	test("stops in TypeRB and owns separate binaries for overlapping sessions", async function () {
		this.timeout(90000);
		assert.equal(spawnSync("dlv", ["version"], { stdio: "ignore" }).status, 0, "Delve is required");
		const folder = vscode.workspace.workspaceFolders[0];
		const project = path.join(folder.uri.fsPath, "trbconfig.jsonc");
		const totals = vscode.Uri.file(path.join(folder.uri.fsPath, "src", "totals.trb"));
		const extension = vscode.extensions.getExtension("type-rb.typerb");
		const compiler = path.join(extension.extensionPath, ".vscode-test", "bin", process.platform === "win32" ? "trb.exe" : "trb");
		const settings = vscode.workspace.getConfiguration("typerb");
		await settings.update("server.path", compiler, vscode.ConfigurationTarget.Global);
		await extension.activate();
		const breakpoint = new vscode.SourceBreakpoint(new vscode.Location(totals, new vscode.Position(1, 1)));
		vscode.debug.addBreakpoints([breakpoint]);
		const sessions = new Map();
		const stops = new Map();
		const listener = vscode.debug.onDidStartDebugSession((session) => {
			if (session.type === "typerb") sessions.set(session.name, session);
		});
		const tracker = vscode.debug.registerDebugAdapterTrackerFactory("typerb", {
			createDebugAdapterTracker(session) {
				return {
					onDidSendMessage(message) {
						if (message.type === "event" && message.event === "stopped") {
							stops.set(session.id, message.body.threadId);
						}
					}
				};
			}
		});
		const start = async (name) => {
			const started = await vscode.debug.startDebugging(folder, {
				type: "typerb", request: "launch", name, config: project,
			});
			assert.equal(started, true);
			return until(() => sessions.get(name), name);
		};
		try {
			const first = await start("TypeRB session one");
			const firstThread = await until(() => stops.get(first.id), "the first TypeRB breakpoint");
			const second = await start("TypeRB session two");
			await until(() => stops.get(second.id), "the second TypeRB breakpoint");

			const program = first.configuration.program;
			const otherProgram = second.configuration.program;
			assert.notEqual(path.dirname(program), path.dirname(otherProgram));
			assert.match(path.basename(path.dirname(program)), /^typerb-vscode-debug-/);
			assert.match(path.basename(path.dirname(otherProgram)), /^typerb-vscode-debug-/);
			assert.equal(await exists(program), true);
			assert.equal(await exists(otherProgram), true);

			const stack = await first.customRequest("stackTrace", { threadId: firstThread, levels: 4 });
			assert.equal(stack.stackFrames[0].source.path, totals.fsPath);
			assert.equal(stack.stackFrames[0].line, 2);
			assert.equal(path.basename(stack.stackFrames[1].source.path), "main.trb");
			assert.equal(stack.stackFrames[1].line, 4);
			const frameId = stack.stackFrames[0].id;
			for (const [expression, value] of [["left", "40"], ["right", "2"]]) {
				const evaluated = await first.customRequest("evaluate", { frameId, expression, context: "watch" });
				assert.equal(evaluated.result, value);
			}

			stops.delete(first.id);
			await first.customRequest("next", { threadId: firstThread });
			const nextThread = await until(() => stops.get(first.id), "step to the authored return");
			const stepped = await first.customRequest("stackTrace", { threadId: nextThread, levels: 1 });
			assert.equal(stepped.stackFrames[0].source.path, totals.fsPath);
			assert.equal(stepped.stackFrames[0].line, 3);
			const answer = await first.customRequest("evaluate", {
				frameId: stepped.stackFrames[0].id, expression: "answer", context: "watch",
			});
			assert.equal(answer.result, "42");

			await vscode.debug.stopDebugging(second);
			await until(async () => !(await exists(otherProgram)), "the second session binary to be released");
			assert.equal(await exists(program), true);
			await vscode.debug.stopDebugging(first);
			await until(async () => !(await exists(program)), "the first session binary to be released");
		} finally {
			await Promise.allSettled([...sessions.values()].map((session) => vscode.debug.stopDebugging(session)));
			tracker.dispose();
			listener.dispose();
			vscode.debug.removeBreakpoints([breakpoint]);
			await settings.update("server.path", undefined, vscode.ConfigurationTarget.Global);
		}
	});

	test("debugs the selected test file when two test names match", async function () {
		this.timeout(90000);
		const folder = vscode.workspace.workspaceFolders[0];
		const extension = vscode.extensions.getExtension("type-rb.typerb");
		const compiler = path.join(extension.extensionPath, ".vscode-test", "bin", process.platform === "win32" ? "trb.exe" : "trb");
		const settings = vscode.workspace.getConfiguration("typerb");
		await settings.update("server.path", compiler, vscode.ConfigurationTarget.Global);
		await extension.activate();
		const file = (name) => vscode.Uri.file(path.join(folder.uri.fsPath, "src", name));
		const first = file("first_test.trb");
		const second = file("second_test.trb");
		const breakpoints = [[first, 4], [second, 5]].map(([uri, line]) =>
			new vscode.SourceBreakpoint(new vscode.Location(uri, new vscode.Position(line, 2))));
		let active;
		let stopped;
		const tracker = vscode.debug.registerDebugAdapterTrackerFactory("typerb", {
			createDebugAdapterTracker(session) {
				active = session;
				return { onDidSendMessage(message) {
					if (message.type === "event" && message.event === "stopped") stopped = message.body.threadId;
				} };
			}
		});
		try {
			await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(second));
			vscode.debug.addBreakpoints(breakpoints);
			await vscode.commands.executeCommand("typerb.debugTest", second, "Numbers / same name");
			const threadId = await until(() => stopped, "the selected test breakpoint");
			const stack = await active.customRequest("stackTrace", { threadId, levels: 1 });
			assert.equal(stack.stackFrames[0].source.path, second.fsPath);
			assert.equal(stack.stackFrames[0].line, 6);
			const program = active.configuration.program;
			await vscode.debug.stopDebugging(active);
			await until(async () => !(await exists(program)), "the test executable to be released");
			active = undefined;
		} finally {
			if (active) await vscode.debug.stopDebugging(active);
			tracker.dispose();
			vscode.debug.removeBreakpoints(breakpoints);
			await settings.update("server.path", undefined, vscode.ConfigurationTarget.Global);
		}
	});
});
