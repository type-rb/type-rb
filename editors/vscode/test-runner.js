"use strict";

// The Native CLI accepts file paths. Its compiled Go test program also
// accepts an explicit set of cases, just like the debugger.
function testSelection(project) {
	if (!project.runnable) return "none";
	const server = project.client?.initializeResult?.serverInfo?.name;
	if (server === "TypeRB") return "pattern";
	if (server === "TypeRB Native" && project.mode === "go") return "compiled";
	return "file";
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
	if (selection === "none") throw new Error("TypeRB browser projects require a browser test host.");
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
	return execute({ command, cwd, args, env: process.env }, false);
}

module.exports = { runTests, testEnvironment, testSelection };
