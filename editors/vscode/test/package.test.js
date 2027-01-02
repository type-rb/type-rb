"use strict";

const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const path = require("node:path");
const test = require("node:test");
const { excludeGeneratedProjects, literalGlobPattern, modeRunnable, projectForPath, projectPaths, projectRunnable } = require("../project-options");
const { resolveReplOptions, resolveRunOptions, resolveServerOptions, resolveStandaloneDebugBuildOptions, runCodeLensTitle } = require("../server-options");
const { transitionStandaloneClient } = require("../standalone-client-state");

const extensionRoot = path.resolve(__dirname, "..");
const repositoryRoot = path.resolve(extensionRoot, "../..");

test("applies compiler, terminal and debug settings per workspace folder", async () => {
	const manifest = JSON.parse(await readFile(path.join(extensionRoot, "package.json"), "utf8"));
	const settings = manifest.contributes.configuration.properties;
	for (const key of [
		"typerb.server.path",
		"typerb.server.config",
		"typerb.standalone.mode",
		"typerb.standalone.typescript.runtime",
		"typerb.repl.path",
		"typerb.debug.go.path"
	]) {
		assert.equal(settings[key].scope, "resource", key);
	}
});

test("registers the canonical TypeRB language, grammar, and debugger", async () => {
	const manifest = JSON.parse(await readFile(path.join(extensionRoot, "package.json"), "utf8"));
	assert.equal(manifest.version, "0.4.1");
	assert.deepEqual(manifest.activationEvents, ["onLanguage:trb", "onDebug:typerb", "workspaceContains:trbconfig.jsonc"]);
	assert.deepEqual(manifest.contributes.languages[0].extensions, [".trb"]);
	assert.deepEqual(manifest.contributes.languages.slice(1), [
		{ id: "jsonc", filenames: ["trbconfig.jsonc", "trbpackage.jsonc"] },
		{ id: "json", filenames: ["trb.lock"] }
	]);
	assert.equal(manifest.contributes.grammars[0].scopeName, "source.trb");
	assert.deepEqual(
		manifest.contributes.commands.map((command) => command.command),
		["typerb.startRepl", "typerb.restartLanguageServers", "typerb.runProject", "typerb.debugFile", "typerb.runTestFile", "typerb.runTest", "typerb.debugTest", "typerb.stopProject"]
	);
	assert.equal(manifest.contributes.configuration.properties["typerb.repl.path"].default, "");
	assert.equal(manifest.contributes.debuggers[0].type, "typerb");
	assert.deepEqual(manifest.contributes.debuggers[0].languages, ["trb"]);
	assert.deepEqual(manifest.contributes.breakpoints, [{ language: "trb" }]);
	assert.equal(manifest.contributes.configuration.properties["typerb.standalone.mode"].default, "go");
	assert.deepEqual(manifest.contributes.configuration.properties["typerb.standalone.mode"].enum, ["go", "ruby", "typescript", "trb"]);
	assert.equal(manifest.contributes.configuration.properties["typerb.standalone.typescript.runtime"].default, "node");
	assert.deepEqual(manifest.contributes.configurationDefaults["[trb]"], {
		"editor.insertSpaces": false,
		"editor.quickSuggestions": { other: "on", comments: "off", strings: "off" },
		"editor.suggestOnTriggerCharacters": true,
	});

	const canonical = await readFile(path.join(repositoryRoot, "syntaxes/typerb.tmLanguage.json"));
	const packaged = await readFile(path.join(extensionRoot, "syntaxes/typerb.tmLanguage.json"));
	assert.deepEqual(packaged, canonical, "the packaged grammar must match the repository grammar");
	const grammar = JSON.parse(canonical);
	const controlPattern = grammar.repository.keywords.patterns.find((pattern) => pattern.name === "keyword.control.trb");
	assert.ok(controlPattern, "the grammar must define control-flow keywords");
	const controlKeywords = new RegExp(controlPattern.match);
	for (const keyword of ["try", "catch"]) assert.equal(controlKeywords.test(keyword), true, `${keyword} must be highlighted`);
	for (const legacy of ["attempt", "fails"]) assert.equal(controlKeywords.test(legacy), false, `${legacy} must not be highlighted`);
	const declarationPattern = grammar.repository.declarations.patterns[0];
	const declarations = new RegExp(declarationPattern.match, "u");
	for (const keyword of ["alias", "newtype"]) assert.equal(declarations.test(`${keyword} UserId`), true, `${keyword} declarations must be highlighted`);

	const snippets = JSON.parse(await readFile(path.join(extensionRoot, "snippets/typerb.json"), "utf8"));
	const prefixes = Object.values(snippets).map((snippet) => snippet.prefix);
	assert.ok(prefixes.includes("try"));
	assert.ok(prefixes.includes("catch"));
	assert.ok(prefixes.includes("alias"));
	assert.ok(prefixes.includes("newtype"));
	assert.ok(!prefixes.includes("attempt"));
	assert.ok(!prefixes.includes("fails"));

	const repositoryLicense = await readFile(path.join(repositoryRoot, "LICENSE"));
	const extensionLicense = await readFile(path.join(extensionRoot, "LICENSE"));
	assert.deepEqual(extensionLicense, repositoryLicense, "the packaged license must match the repository license");
});

test("offers entry point, control flow and receiver-relative collection snippets", async () => {
	const snippets = JSON.parse(await readFile(path.join(extensionRoot, "snippets/typerb.json"), "utf8"));
	const bodies = new Map(Object.values(snippets).map(({ prefix, body }) => [prefix, body]));
	for (const name of ["main", "module", "if", "ifelse", "case", "while", "fn", "each"]) {
		assert.equal(bodies.get(name).at(-1), "end", name);
	}
	assert.equal(bodies.get("main")[0], "def main()");
	assert.match(bodies.get("case")[1], /^when /);
	assert.deepEqual(bodies.get("when"), ['when ${1:"other"}', "\t${0:puts($1)}"]);
	assert.equal(bodies.get("while")[1], "\t${0:break}");
	assert.equal(bodies.get("interface")[2], "end");
	assert.equal(bodies.get("fn")[1], "\treturn ${0:$1}");
	assert.match(bodies.get("each")[0], /^each do \|/);
	assert.match(bodies.get("map"), /^map \{ \|/);
});

test("indents TypeRB declarations, blocks and branches without matching modifiers or comments", async () => {
	const config = JSON.parse(await readFile(path.join(extensionRoot, "language-configuration.json"), "utf8"));
	const increase = new RegExp(config.indentationRules.increaseIndentPattern);
	const decrease = new RegExp(config.indentationRules.decreaseIndentPattern);
	for (const line of ["def main()", "\tclass Box<T>", "record Person", "module Hello", "enum State",
		"interface Display", "if ok", "while enabled", "case state", "rows.each do |row| # visit",
		"newtype Name = String do", "find(name) catch |err|", "result := if enabled", "return case value",
		"mut result: String := if ok", "callback := fn(value: Integer): String", "return fn(name: String): String"]) {
		assert.ok(increase.test(line) && !decrease.test(line), line);
	}
	for (const line of ["else", "  elsif ready", "when State::Ready"]) {
		assert.ok(increase.test(line) && decrease.test(line), line);
	}
	assert.ok(decrease.test("\tend # done"));
	for (const line of ["end", "next if done", "return if enabled", "  return  if active", "  # rows.each do", "puts(\"if\")", "name := \"do\"",
		"if ready then return true end", "value := if ok then 1 else 2 end", "return value if ok",
		"flag := iffy()", "name := \"return case value\"", "name := \"Ada\" # do", "  endif"]) {
		assert.ok(!increase.test(line), line);
	}
	assert.ok(!decrease.test("  endpoint := 1"));
});

test("launches a REPL directly with the selected project or standalone directory", () => {
	const root = path.resolve("Example folder");
	const config = path.join("project notes", "trbconfig.jsonc");
	assert.deepEqual(resolveReplOptions({ path: "bin/trb", config, mode: "ruby" }, root), {
		name: "TypeRB REPL",
		shellPath: path.join(root, "bin", "trb"),
		shellArgs: ["repl", "--config", path.join(root, config)],
		cwd: path.join(root, "project notes"),
	});
	const file = path.join(root, "example", "start.trb");
	assert.deepEqual(resolveReplOptions({ path: "trb", replPath: "trbg", file, mode: "go" }, root), {
		name: "TypeRB REPL",
		shellPath: "trbg",
		shellArgs: ["repl", "--mode", "go"],
		cwd: path.dirname(file),
	});
	assert.deepEqual(resolveReplOptions({ file }, root).shellArgs, ["repl"]);
	assert.equal(resolveReplOptions({ path: "  ", replPath: " " }).shellPath, "trb");
	for (const mode of ["go", "ruby", "typescript", "trb"]) {
		const expected = mode === "trb" ? "trb" : "trbg";
		const project = resolveReplOptions({ config, mode }, root);
		assert.equal(project.shellPath, expected);
		assert.deepEqual(project.shellArgs, ["repl", "--config", path.resolve(root, config)]);
		const standalone = resolveReplOptions({ file, mode }, root);
		assert.equal(standalone.shellPath, expected);
		assert.deepEqual(standalone.shellArgs, ["repl", "--mode", mode]);
	}
});

test("runs the project with the configured TypeRB compiler", () => {
	assert.equal(runCodeLensTitle(false), "▶ Run");
	assert.equal(runCodeLensTitle(true), "↻ Restart");
	assert.deepEqual(resolveRunOptions({ path: "trb", config: "" }, "/workspace"), {
		command: "trb",
		args: ["run"]
	});
	assert.deepEqual(
		resolveRunOptions(
			{ path: "./bin/trb", config: "./apps/api/trbconfig.jsonc" },
			"/workspace"
		),
		{
			command: path.resolve("/workspace/bin/trb"),
			args: ["run", "--config", path.resolve("/workspace/apps/api/trbconfig.jsonc")]
		}
	);
	assert.deepEqual(
		resolveRunOptions({ path: "trb", config: "/workspace/trbconfig.jsonc" }, "/workspace", ["serve", "4000"]),
		{
			command: "trb",
			args: ["run", "--config", "/workspace/trbconfig.jsonc", "--", "serve", "4000"]
		}
	);
});

test("runs a standalone file with its configured mode and runtime", () => {
	assert.deepEqual(
		resolveRunOptions(
			{ path: "trb", config: "", file: "/workspace/hello.trb", mode: "go" },
			"/workspace"
		),
		{ command: "trb", args: ["run", "--mode", "go", "/workspace/hello.trb"] }
	);
	assert.deepEqual(
		resolveRunOptions(
			{ path: "trb", config: "", file: "hello.trb", mode: "typescript", runtime: "bun" },
			"/workspace",
			["Ada"]
		),
		{
			command: "trb",
			args: ["run", "--mode", "typescript", "--runtime", "bun", "/workspace/hello.trb", "--", "Ada"]
		}
	);
});

test("builds a standalone Go debug executable at the session-private path", () => {
	assert.deepEqual(
		resolveStandaloneDebugBuildOptions(
			{ path: "./bin/trb", file: "src/hello.trb" },
			"/workspace",
			"/private/session-42/app"
		),
		{
			command: path.resolve("/workspace/bin/trb"),
			args: [
				"build",
				"--mode",
				"go",
				"--compile",
				"--debug",
				"--outfile",
				"/private/session-42/app",
				path.resolve("/workspace/src/hello.trb")
			]
		}
	);
});

test("starts trb lsp from PATH by default", () => {
	assert.deepEqual(resolveServerOptions({ path: "trb", config: "" }, "/workspace"), {
		command: "trb",
		args: ["lsp"]
	});
});

test("starts a standalone language server for one file", () => {
	assert.deepEqual(
		resolveServerOptions(
			{ path: "trb", config: "", file: "/workspace/hello.trb", mode: "ruby" },
			"/workspace"
		),
		{ command: "trb", args: ["lsp", "--mode", "ruby", "/workspace/hello.trb"] }
	);
	assert.deepEqual(
		resolveServerOptions(
			{ path: "trb", config: "", file: "hello.trb", mode: "typescript", runtime: "node" },
			"/workspace"
		),
		{
			command: "trb",
			args: ["lsp", "--mode", "typescript", "--runtime", "node", "/workspace/hello.trb"]
		}
	);
});

test("resolves configured paths from the workspace", () => {
	assert.deepEqual(
		resolveServerOptions(
			{ path: "./bin/trb", config: "./apps/api/trbconfig.jsonc" },
			"/workspace"
		),
		{
			command: path.resolve("/workspace/bin/trb"),
			args: ["lsp", "--config", path.resolve("/workspace/apps/api/trbconfig.jsonc")]
		}
	);
});

test("derives independent project roots from JSONC configuration", () => {
	const api = {
		configPath: path.resolve("/workspace/apps/api/trbconfig.jsonc"),
		...projectPaths(
			"/workspace/apps/api/trbconfig.jsonc",
			'{\n  // API source\n  "name": "todo-api",\n  "sourceDir": "src",\n  "outDir": "generated"\n}\n'
		)
	};
	const web = {
		configPath: path.resolve("/workspace/apps/web/trbconfig.jsonc"),
		...projectPaths(
			"/workspace/apps/web/trbconfig.jsonc",
			'{\n  "sourceDir": "src",\n  "homepage": "https://type-rb.github.io/"\n}\n'
		)
	};
	assert.equal(api.sourceRoot, path.resolve("/workspace/apps/api/src"));
	assert.equal(api.name, "todo-api");
	assert.equal(api.mode, "");
	assert.equal(api.outputRoot, path.resolve("/workspace/apps/api/generated"));
	assert.equal(api.runnable, true);
	assert.equal(web.outputRoot, path.resolve("/workspace/apps/web/build"));
	assert.equal(web.runnable, true);
	assert.equal(projectForPath([api, web], "/workspace/apps/api/src/models/todo.trb"), api);
	assert.equal(projectForPath([api, web], "/workspace/apps/web/src/models/todo.trb"), web);
	assert.equal(projectForPath([api, web], "/workspace/shared/todo.trb"), undefined);
});

test("allows native projects and standalone files to run without the Go debugger", () => {
	const project = projectPaths("/workspace/apps/native/trbconfig.jsonc", '{"mode":"trb"}');
	assert.equal(project.runnable, true);
	assert.equal(project.mode, "trb");
	assert.equal(projectRunnable(project), true);
	const client = { initializeResult: { serverInfo: { name: "TypeRB" } } };
	assert.equal(projectRunnable({ ...project, client }), false);
	client.initializeResult.serverInfo.name = "TypeRB Native";
	assert.equal(projectRunnable({ ...project, client }), true);
	assert.equal(projectRunnable({ ...project, client, mode: "typescript", runnable: false }), false);
	assert.equal(modeRunnable("trb", "node"), true);
	assert.equal(modeRunnable("go"), true);
	assert.equal(modeRunnable("typescript", "browser"), false);
	assert.equal(modeRunnable("typescript", "bun"), true);
});

test("marks TypeScript browser projects as non-runnable", () => {
	const project = projectPaths(
		"/workspace/apps/web/trbconfig.jsonc",
		'{"mode":"typescript","typescript":{"runtime":"browser"}}'
	);
	assert.equal(project.runnable, false);
	assert.equal(project.mode, "typescript");
});

test("does not start language servers for copied build projects", () => {
	const project = {
		configPath: path.resolve("/workspace/apps/api/trbconfig.jsonc"),
		sourceRoot: path.resolve("/workspace/apps/api/src"),
		outputRoot: path.resolve("/workspace/apps/api/build")
	};
	const generated = {
		configPath: path.resolve("/workspace/apps/api/build/trbconfig.jsonc"),
		sourceRoot: path.resolve("/workspace/apps/api/build/src"),
		outputRoot: path.resolve("/workspace/apps/api/build/build")
	};
	assert.deepEqual(excludeGeneratedProjects([project, generated]), [project]);
});

test("matches standalone filenames literally in language client selectors", () => {
	assert.equal(literalGlobPattern("[slug] {draft}*.trb"), "[[]slug[]] [{]draft[}][*].trb");
});

test("replays manually forwarded helpers after a standalone language server restart", () => {
	const project = {
		clientStarted: false,
		clientRunning: false,
		forwardedDocuments: new Set()
	};
	assert.equal(transitionStandaloneClient(project, true), false, "initial startup is reconciled by activation");
	project.forwardedDocuments.add("/workspace/helper.trb");
	assert.equal(transitionStandaloneClient(project, false), false);
	assert.deepEqual([...project.forwardedDocuments], []);
	assert.equal(project.clientRunning, false);
	assert.equal(transitionStandaloneClient(project, true), true, "a restarted client needs full didOpen replay");
	assert.equal(project.clientRunning, true);
});
