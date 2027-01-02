"use strict";

const { isNativeCompiler, projectRunnable } = require("./project-options");

// The Native CLI accepts file paths. Its compiled Go test program also
// accepts an explicit set of cases, just like the debugger.
function testSelection(project) {
	if (project.standalone || !projectRunnable(project)) return "none";
	if (project.client?.initializeResult?.serverInfo?.name === "TypeRB") return "pattern";
	if (isNativeCompiler(project) && project.mode === "go") return "compiled";
	return "file";
}

// Some servers publish full Test Explorer ranges without test CodeLens.
function discoveredTestLenses(project, uri, items) {
	const selection = testSelection(project);
	const cases = items.filter((item) => item.kind === "test");
	if (selection === "none" || !cases.length) return [];
	if (selection === "file") {
		return [{ range: items[0].range, command: {
			title: "▶ Run Test File", command: "typerb.runTestFile", arguments: [uri],
		} }];
	}
	return cases.flatMap(({ range, fullName }) => {
		const args = [uri, fullName];
		const lenses = [{ range, command: { title: "▶ Run Test", command: "typerb.runTest", arguments: args } }];
		if (project.mode === "go") {
			lenses.push({ range, command: { title: "Debug Test", command: "typerb.debugTest", arguments: args } });
		}
		return lenses;
	});
}

function testEnvironment(file, names, reporter) {
	return {
		TRB_TEST_NAMES: names.length === 0 ? "" : JSON.stringify(names),
		TRB_TEST_FILE: file,
		TRB_TEST_REPORTER: reporter,
	};
}

function exactTestNamePattern(names) {
	return `^(${[...new Set(names)].map((name) => name.replace(/[\\.^$|?*+()[\]{}]/g, "\\$&")).join("|")})$`;
}

async function runTests(project, file, names, token, artifacts, execute) {
	const selection = testSelection(project);
	if (selection === "none") throw new Error("This TypeRB project does not support running tests.");
	if (names.length && (!file || selection === "file")) {
		throw new Error("Run the entire test file or project with this compiler and mode.");
	}
	if (token.isCancellationRequested) return;
	const command = project.testCommand || "trb";
	const cwd = project.root;
	const args = ["test", "--config", project.configPath];
	if (names.length && selection === "compiled") {
		const artifact = await artifacts.create(process.platform === "win32" ? "tests.exe" : "tests");
		try {
			if (token.isCancellationRequested) return;
			const build = await execute({
				command, cwd, env: process.env,
				args: [...args, "--compile", "--outfile", artifact.program],
			}, true);
			if (build.code !== 0 || token.isCancellationRequested) return build;
			return await execute({
				command: artifact.program, cwd, args: [],
				env: { ...process.env, ...testEnvironment(file, names, "json") },
			}, false);
		} finally {
			await artifacts.release(artifact);
		}
	}
	args.push("--reporter", "json");
	if (names.length) args.push("--test-name-pattern", exactTestNamePattern(names));
	if (file) args.push(file);
	return execute({ command, cwd, args, env: { ...process.env, ...testEnvironment("", [], "json") } }, false);
}

module.exports = { discoveredTestLenses, runTests, testEnvironment, testSelection };
