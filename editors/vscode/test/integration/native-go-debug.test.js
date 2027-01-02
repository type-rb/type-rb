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

async function checkBindings(session, threadId, source, line, bindings) {
	const { stackFrames: [frame] } = await session.customRequest("stackTrace", { threadId, levels: 1 });
	assert.equal(frame.source.path, source.fsPath);
	assert.equal(frame.line, line);
	for (const [expression, value] of Object.entries(bindings)) {
		const evaluate = () => session.customRequest("evaluate", { frameId: frame.id, expression, context: "watch" });
		if (value === null) {
			await assert.rejects(evaluate, /could not find symbol|not found/);
		} else {
			assert.equal((await evaluate()).result, value, expression);
		}
	}
}

function lineBreakpoint(source, line) {
	return new vscode.SourceBreakpoint(new vscode.Location(source, new vscode.Position(line - 1, 1)));
}

suite("Native Go application debugging", () => {
	test("steps through authored branches with independent session binaries", async function () {
		this.timeout(90000);
		assert.equal(spawnSync("dlv", ["version"], { stdio: "ignore" }).status, 0, "Delve is required");
		const folder = vscode.workspace.workspaceFolders[0];
		const project = path.join(folder.uri.fsPath, "trbconfig.jsonc");
		const totals = vscode.Uri.file(path.join(folder.uri.fsPath, "src", "totals.trb"));
		await vscode.extensions.getExtension("type-rb.typerb").activate();
		const breakpoints = [2, 13, 19, 23].map((line) => lineBreakpoint(totals, line));
		vscode.debug.addBreakpoints(breakpoints);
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

			assert.equal(first.configuration.command, path.resolve(folder.uri.fsPath, "../../../.vscode-test/bin/trb"));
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

			for (const [line, bindings] of [
				[13, { base: "40", total: "42", inside: "42", label: '"positive"' }],
				[23, { total: "42", result: "43", inside: null, label: '"outer"' }],
				[19, { total: "-42", inside: "-42", label: '"negative"' }],
				[23, { total: "-42", result: "-41", inside: null, label: '"outer"' }],
			]) {
				const threadId = stops.get(first.id);
				stops.delete(first.id);
				await first.customRequest("continue", { threadId });
				const stoppedThread = await until(() => stops.get(first.id), "a branch or join breakpoint");
				await checkBindings(first, stoppedThread, totals, line, bindings);
			}

			await vscode.debug.stopDebugging(second);
			await until(async () => !(await exists(otherProgram)), "the second session binary to be released");
			assert.equal(await exists(program), true);
			stops.delete(first.id);
			await vscode.commands.executeCommand("workbench.action.debug.restart", undefined, { sessionId: first.id });
			const restarted = await until(() => {
				const session = sessions.get(first.name);
				return session && stops.has(session.id) ? session : undefined;
			}, "a restarted application breakpoint");
			await checkBindings(restarted, stops.get(restarted.id), totals, 2, { left: "40", right: "2" });
			const restartedProgram = restarted.configuration.program;
			await vscode.debug.stopDebugging(restarted);
			await until(async () => !(await exists(restartedProgram)), "the restarted binary to be released");
			await until(async () => !(await exists(program)), "the first session binary to be released");
		} finally {
			await Promise.allSettled([...sessions.values()].map((session) => vscode.debug.stopDebugging(session)));
			tracker.dispose();
			listener.dispose();
			vscode.debug.removeBreakpoints(breakpoints);
		}
	});

	test("runs the test under the cursor, a CodeLens target and the current file", async function () {
		this.timeout(90000);
		const folder = vscode.workspace.workspaceFolders[0];
		const file = (name) => vscode.Uri.file(path.join(folder.uri.fsPath, "src", name));
		await vscode.extensions.getExtension("type-rb.typerb").activate();
		const first = file("first_test.trb");
		const editor = await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(first));
		editor.selection = new vscode.Selection(8, 2, 8, 2);
		assert.equal(await vscode.commands.executeCommand("typerb.runTest"), true);
		const lenses = await vscode.commands.executeCommand("vscode.executeCodeLensProvider", first);
		const command = (id) => lenses.find((lens) => lens.command?.command === id && lens.range.start.line === 7).command;
		const run = command("typerb.runTest");
		assert.deepEqual(run.arguments, [first.toString(), "Numbers / 桁 + [1].*"]);
		assert.deepEqual(command("typerb.debugTest").arguments, run.arguments);
		await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(file("second_test.trb")));
		assert.equal(await vscode.commands.executeCommand(run.command, ...run.arguments), true);
		assert.equal(await vscode.commands.executeCommand("typerb.runTestFile", first), true);
		assert.equal(await vscode.commands.executeCommand("typerb.runTestFile"), true);
	});

	test("debugs a selected same-name test while the application restarts", async function () {
		this.timeout(90000);
		const folder = vscode.workspace.workspaceFolders[0];
		await vscode.extensions.getExtension("type-rb.typerb").activate();
		const file = (name) => vscode.Uri.file(path.join(folder.uri.fsPath, "src", name));
		const first = file("first_test.trb");
		const second = file("second_test.trb");
		const totals = file("totals.trb");
		const breakpoints = [lineBreakpoint(first, 5), lineBreakpoint(second, 6), lineBreakpoint(totals, 13),
			lineBreakpoint(totals, 37), lineBreakpoint(totals, 41), lineBreakpoint(totals, 59), lineBreakpoint(totals, 54)];
		let active;
		let stopped;
		let application;
		let applicationThread;
		const applicationBreakpoint = lineBreakpoint(totals, 2);
		const tracker = vscode.debug.registerDebugAdapterTrackerFactory("typerb", {
			createDebugAdapterTracker(session) {
				if (typeof session.configuration.testFilter !== "string") {
					application = session;
					return { onDidSendMessage(message) {
						if (message.type === "event" && message.event === "stopped") applicationThread = message.body.threadId;
					} };
				}
				active = session;
				return { onDidSendMessage(message) {
					if (message.type === "event" && message.event === "stopped") stopped = message.body.threadId;
				} };
			}
		});
		try {
			const main = file("main.trb");
			const project = path.join(folder.uri.fsPath, "trbconfig.jsonc");
			await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(main));
			vscode.debug.addBreakpoints([applicationBreakpoint]);
			assert.ok(await vscode.debug.startDebugging(folder, {
				type: "typerb", request: "launch", name: "TypeRB application", config: project,
			}));
			await until(() => applicationThread, "the application breakpoint");
			vscode.debug.removeBreakpoints([applicationBreakpoint]);
			await vscode.window.showTextDocument(await vscode.workspace.openTextDocument(second));
			vscode.debug.addBreakpoints(breakpoints);
			const actions = await until(async () => {
				const lenses = await vscode.commands.executeCommand("vscode.executeCodeLensProvider", second);
				const commands = lenses?.map((lens) => lens.command);
				return commands?.length === 2 && commands;
			}, "the selected test actions");
			const command = (id) => actions.find((item) => item.command === id);
			const run = command("typerb.runTest");
			const debug = command("typerb.debugTest");
			assert.deepEqual(run.arguments, [second.toString(), "Numbers / same name"]);
			assert.deepEqual(debug.arguments, run.arguments);
			assert.equal(await vscode.commands.executeCommand(run.command, ...run.arguments), true);
			vscode.window.activeTextEditor.selection = new vscode.Selection(5, 2, 5, 2);
			assert.equal(await vscode.commands.executeCommand("typerb.runTest"), true);
			assert.equal(await vscode.commands.executeCommand("typerb.runTestFile"), true);
			await vscode.commands.executeCommand(debug.command, ...debug.arguments);
			const threadId = await until(() => stopped, "the selected test breakpoint");
			const stack = await active.customRequest("stackTrace", { threadId, levels: 1 });
			assert.equal(stack.stackFrames[0].source.path, second.fsPath);
			assert.equal(stack.stackFrames[0].line, 6);
			assert.ok(await exists(application.configuration.program), "debugging a test terminated the application");
			await checkBindings(application, applicationThread, totals, 2, { left: "40", right: "2" });
			await until(async () => {
				const lenses = await vscode.commands.executeCommand("vscode.executeCodeLensProvider", main);
				return lenses?.some((lens) => lens.command?.command === "typerb.runProject" && lens.command.title.includes("Restart"));
			}, "the application Restart action while debugging tests");
			for (const [line, bindings] of [
				[13, { base: "40", total: "42", inside: "42", label: '"positive"' }],
				[37, { round: "0", before: "40", after: "41", total: "41" }],
				[37, { round: "1", before: "41", after: "42", total: "42" }],
				[41, { round: "2", total: "42", before: null, after: null }],
				[59, { "単価": "21", "個数": "2", "小計": "42" }],
				[54, { saved_title: '"April"' }],
			]) {
				const currentThread = stopped;
				stopped = undefined;
				await active.customRequest("continue", { threadId: currentThread });
				const nextThread = await until(() => stopped, "a selected test breakpoint");
				await checkBindings(active, nextThread, totals, line, bindings);
			}
			const program = active.configuration.program;
			applicationThread = undefined;
			await vscode.commands.executeCommand("typerb.runProject", main.toString());
			await until(() => applicationThread, "the application to restart beside a paused test");
			await checkBindings(application, applicationThread, totals, 13, { total: "42" });
			await checkBindings(active, stopped, totals, 54, { saved_title: '"April"' });
			await vscode.debug.stopDebugging(active);
			await until(async () => !(await exists(program)), "the test executable to be released");
			active = undefined;
			await checkBindings(application, applicationThread, totals, 13, { total: "42" });
		} finally {
			if (active) await vscode.debug.stopDebugging(active);
			if (application) await vscode.debug.stopDebugging(application);
			vscode.debug.removeBreakpoints([applicationBreakpoint]);
			tracker.dispose();
			vscode.debug.removeBreakpoints(breakpoints);
		}
	});
});
