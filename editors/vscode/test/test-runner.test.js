"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { discoveredTestLenses, runTests, testSelection } = require("../test-runner");

const file = "/sample/a test.trb";
const names = ["小計 / 0 杯", "A / size? [1]"];
const go = {
	runnable: true, mode: "go", root: "/sample", testCommand: "compiler",
	configPath: "/sample/trbconfig.jsonc", client: { initializeResult: { serverInfo: { name: "TypeRB Native" } } },
};

test("runs exact cases in a compiled Go test executable and releases it", async () => {
	const calls = [];
	const artifact = { program: "/temp/tests" };
	let released = false;
	const status = await runTests(go, file, names, {}, {
		async create() { return artifact; },
		async release(item) { assert.equal(item, artifact); released = true; },
	}, async (spec, build) => {
		assert.equal(released, false);
		assert.equal(spec.cwd, go.root);
		calls.push([spec.command, spec.args, build]);
		if (!build) {
			assert.equal(spec.env.TRB_TEST_FILE, file);
			assert.deepEqual(JSON.parse(spec.env.TRB_TEST_NAMES), names);
			assert.equal(spec.env.TRB_TEST_REPORTER, "json");
		}
		return { code: build ? 0 : 1 };
	});
	assert.deepEqual(calls, [
		["compiler", ["test", "--config", go.configPath, "--compile", "--outfile", artifact.program], true],
		[artifact.program, [], false],
	]);
	assert.equal(status.code, 1);
	assert.equal(released, true);
});

test("stops between compilation and execution on errors or cancellation", async () => {
	for (const reason of ["build", "cancel", "exception"]) {
		const token = {};
		let released = 0;
		const run = runTests(go, file, names, token, {
			async create() { return { program: "out" }; },
			async release() { released++; },
		}, async (_, build) => {
			assert.ok(build);
			if (reason === "exception") throw new Error("cannot start compiler");
			token.isCancellationRequested = reason === "cancel";
			return { code: reason === "build" ? 1 : 0 };
		});
		if (reason === "exception") await assert.rejects(run, /cannot start/);
		else await run;
		assert.equal(released, 1);
	}
});

test("supports complete project and file runs without broadening a case selection", async () => {
	for (const mode of ["trb", "typescript", "ruby", "go"]) {
		const project = { ...go, mode };
		for (const path of ["", file]) {
			const result = await runTests(project, path, [], {}, undefined, async (spec) => {
				assert.equal(spec.env.TRB_TEST_FILE, "");
				assert.equal(spec.env.TRB_TEST_NAMES, "");
				assert.equal(spec.env.TRB_TEST_REPORTER, "json");
				return spec.args;
			});
			assert.deepEqual(result, ["test", "--config", go.configPath, "--reporter", "json", ...(path ? [path] : [])]);
		}
		if (mode !== "go") {
			assert.equal(testSelection(project), "file");
			await assert.rejects(runTests(project, file, names, {}, undefined, assert.fail), /entire test file/);
		}
	}
	await assert.rejects(runTests({ ...go, client: undefined }, file, names, {}, undefined, assert.fail), /entire test file/);
	await assert.rejects(runTests(go, "", names, {}, undefined, assert.fail), /entire test file/);
	await assert.rejects(runTests({ ...go, runnable: false }, file, [], {}, undefined, assert.fail), /does not support running tests/);
});

test("offers only the selections supported by the project and language server", () => {
	const project = { ...go, client: { initializeResult: { serverInfo: { name: "TypeRB" } } } };
	assert.equal(testSelection(project), "pattern");
	assert.equal(testSelection({ ...go, client: undefined }), "file");
	assert.equal(testSelection({ ...go, standalone: true }), "none");
	assert.equal(testSelection({ ...go, mode: "typescript", runnable: false }), "none");
	assert.equal(testSelection({ ...go, mode: "trb", runnable: false }), "file");
	assert.equal(testSelection({ ...project, mode: "trb", runnable: false }), "none");
});

test("uses discovered ranges when a server supplies no test lenses", () => {
	const uri = "file:///sample/test.trb";
	const suite = { kind: "suite", range: { start: 1 } };
	const item = { kind: "test", range: { start: 2 }, fullName: names[0] };
	const items = [suite, item];
	const lenses = discoveredTestLenses(go, uri, items);
	assert.deepEqual(lenses.map((lens) => lens.command.command), ["typerb.runTest", "typerb.debugTest"]);
	for (const lens of lenses) {
		assert.equal(lens.range, item.range);
		assert.deepEqual(lens.command.arguments, [uri, names[0]]);
	}
	const ruby = { ...go, mode: "ruby" };
	const [file] = discoveredTestLenses(ruby, uri, items);
	assert.equal(file.range, suite.range);
	assert.equal(file.command.command, "typerb.runTestFile");
	assert.deepEqual(file.command.arguments, [uri]);
	assert.deepEqual(discoveredTestLenses(ruby, uri, [suite]), []);
	assert.deepEqual(discoveredTestLenses({ ...go, standalone: true }, uri, items), []);
	assert.deepEqual(discoveredTestLenses({ ...go, mode: "typescript", runnable: false }, uri, items), []);
});

test("keeps the Go compiler's exact name pattern and file together", async () => {
	const project = { ...go, client: { initializeResult: { serverInfo: { name: "TypeRB" } } } };
	const args = await runTests(project, file, names, {}, undefined, async (spec) => spec.args);
	assert.deepEqual(args, ["test", "--config", go.configPath, "--reporter", "json",
		"--test-name-pattern", "^(小計 / 0 杯|A / size\\? \\[1\\])$", file]);
});
