"use strict";

const { lstat, readFile, stat } = require("node:fs/promises");
const path = require("node:path");
const vscode = require("vscode");
const { LanguageClient, State } = require("vscode-languageclient/node");
const { TypeRBDebugSession, TypeRBProcess } = require("./debug-session");
const { DlvDAPProcess } = require("./go-debug-adapter");
const { containsPath, excludeGeneratedProjects, literalGlobPattern, modeRunnable, projectForPath, projectPaths, projectRunnable } = require("./project-options");
const { DebugArtifactSessions, DebugArtifactStore, reserveDebugArtifact } = require("./debug-artifacts");
const { resolveReplOptions, resolveRunOptions, resolveServerOptions, resolveStandaloneDebugBuildOptions, runCodeLensTitle } = require("./server-options");
const { transitionStandaloneClient } = require("./standalone-client-state");
const { discoveredTestLenses, runTests, testEnvironment, testSelection } = require("./test-runner");
const { decodeTestEvent, testFailureLocation } = require("./test-events");

let projectManager;
let runCodeLensProvider;
let typeRBTests;
let debugArtifacts;
let debugAdapterFactory;
const debugSessions = new Map();
const clearDebugConsoleCommand = "workbench.debug.panel.action.clearReplAction";

async function activate(context) {
	debugArtifacts = new DebugArtifactStore();
	debugAdapterFactory = new TypeRBDebugAdapterFactory(debugArtifacts);
	const factory = debugAdapterFactory;
	context.subscriptions.push(
		vscode.commands.registerCommand("typerb.startRepl", startRepl),
		vscode.commands.registerCommand("typerb.runProject", runProject),
		vscode.commands.registerCommand("typerb.debugFile", debugFile),
		vscode.commands.registerCommand("typerb.runTestFile", (uri) => typeRBTests?.select(uri, "file", undefined, false)),
		vscode.commands.registerCommand("typerb.runTest", (uri, fullName) => typeRBTests?.select(uri, "test", fullName, false)),
		vscode.commands.registerCommand("typerb.debugTest", (uri, fullName) => typeRBTests?.select(uri, "test", fullName, true)),
		vscode.commands.registerCommand("typerb.stopProject", stopProject),
		vscode.debug.onDidStartDebugSession((session) => {
			const key = debugSessionKey(session);
			if (key !== undefined) {
				debugSessions.set(session.id, session);
				runCodeLensProvider?.refresh();
			}
		}),
		vscode.debug.onDidTerminateDebugSession((session) => {
			const key = debugSessionKey(session);
			if (key !== undefined && debugSessions.delete(session.id)) {
				runCodeLensProvider?.refresh();
			}
		})
	);
	projectManager = new ProjectManager();
	context.subscriptions.push({
		dispose() {
			void projectManager?.stop();
		}
	});
	const configs = vscode.workspace.createFileSystemWatcher("**/trbconfig.jsonc");
	const refresh = () => projectManager?.scheduleReload();
	context.subscriptions.push(
		projectManager.watchDirectories(),
		configs, configs.onDidCreate(refresh), configs.onDidChange(refresh), configs.onDidDelete(refresh),
		vscode.workspace.onDidChangeWorkspaceFolders(refresh),
		vscode.workspace.onDidChangeConfiguration((event) => {
			if (event.affectsConfiguration("typerb.server") || event.affectsConfiguration("typerb.standalone")) refresh();
		}),
		vscode.commands.registerCommand("typerb.restartLanguageServers", () => projectManager?.reload(true))
	);
	context.subscriptions.push(
		vscode.workspace.onDidOpenTextDocument((document) => void projectManager?.openDocument(document)),
		vscode.workspace.onDidChangeTextDocument((event) => void projectManager?.changeDocument(event)),
		vscode.workspace.onDidSaveTextDocument((document) => void projectManager?.saveDocument(document)),
		vscode.workspace.onDidCloseTextDocument((document) => void projectManager?.closeDocument(document))
	);
	await projectManager.reload();
	typeRBTests = new TypeRBTestController(projectManager);
	context.subscriptions.push(typeRBTests);
	await typeRBTests.refresh();
	context.subscriptions.push(vscode.workspace.onDidSaveTextDocument((document) => {
		if (document.languageId === "trb") {
			void typeRBTests?.refreshProject(projectManager?.projectForURI(document.uri));
		}
	}));
	context.subscriptions.push(
		vscode.debug.registerDebugConfigurationProvider(
			"typerb",
			new TypeRBDebugConfigurationProvider(projectManager),
			vscode.DebugConfigurationProviderTriggerKind.Dynamic
		),
		vscode.debug.registerDebugAdapterDescriptorFactory("typerb", {
			createDebugAdapterDescriptor(session) {
				return factory.createDebugAdapterDescriptor(session);
			}
		}),
		factory,
		vscode.debug.onDidTerminateDebugSession((session) => {
			void factory.terminate(session).catch((error) => {
				console.error("Cannot clean up TypeRB debug session:", error);
			});
		})
	);
	runCodeLensProvider = new RunCodeLensProvider(projectManager);
	context.subscriptions.push(
		runCodeLensProvider,
		vscode.languages.registerCodeLensProvider(
			[{ scheme: "file", language: "trb" }],
			runCodeLensProvider
		)
	);
}

class ProjectManager {
	constructor() {
		this.projects = [];
		this.standalones = new Map();
		this.nextStandaloneID = 0;
		this.nextProjectID = 0;
		this.configWatchers = new Map();
		this.documentQueue = Promise.resolve();
		this.standaloneDiagnostics = vscode.languages.createDiagnosticCollection("typerb-standalone");
	}

	// A save can deliver a create/change pair. Serialize rediscovery with
	// document ownership changes and always read the latest editor buffers.
	scheduleReload() {
		if (this.stopping) return;
		clearTimeout(this.reloadTimer);
		this.reloadTimer = setTimeout(() => {
			void this.reload().catch((error) => console.error("Cannot reload TypeRB projects:", error));
		}, 100);
	}

	enqueue(action) {
		const queued = this.documentQueue.then(() => this.stopping ? undefined : action());
		this.documentQueue = queued.catch(() => {});
		return queued;
	}

	reload(force = false) {
		clearTimeout(this.reloadTimer);
		return this.enqueue(() => this.reloadNow(force));
	}

	watchExplicitConfigs(configs) {
		for (const [file, watcher] of this.configWatchers) {
			if (!configs.has(file)) {
				watcher.dispose();
				this.configWatchers.delete(file);
			}
		}
		for (const file of configs.keys()) {
			if (this.configWatchers.has(file)) continue;
			const watcher = vscode.workspace.createFileSystemWatcher(
				new vscode.RelativePattern(path.dirname(file), literalGlobPattern(path.basename(file)))
			);
			const refresh = () => this.scheduleReload();
			watcher.onDidCreate(refresh);
			watcher.onDidChange(refresh);
			watcher.onDidDelete(refresh);
			this.configWatchers.set(file, watcher);
		}
	}

	async reloadNow(force) {
		const configs = explicitConfigs();
		this.watchExplicitConfigs(configs);
		const candidates = await discoverProjects(configs);
		const retired = new Set(this.projects);
		this.projects = candidates.map((project) => {
			const previous = this.projectForConfigPath(project.configPath);
			if (!force && previous?.client && !previous.rescanSources && previous.source === project.source
				&& previous.workspaceFolder?.uri.fsPath === project.workspaceFolder?.uri.fsPath
				&& previous.testCommand === project.server.command) {
				retired.delete(previous);
				return previous;
			}
			return project;
		});
		for (const [file, project] of this.standalones) {
			const options = standaloneOptions(project.configUri);
			if (!force && !this.configured(file) && project.mode === options.mode
				&& (project.mode !== "typescript" || project.runtime === options.runtime)
				&& project.testCommand === options.server.command
				&& project.workspaceFolder?.uri.fsPath === options.workspaceFolder?.uri.fsPath) continue;
			this.standalones.delete(file);
			retired.add(project);
		}
		this.refreshStandaloneDiagnostics();
		await Promise.all([...retired].map(async (project) => {
			if (!project.standalone) typeRBTests?.removeProject(project);
			await disposeClient(project);
		}));
		if (this.stopping) return;
		const added = this.projects.filter((project) => !project.client);
		await Promise.all(added.map(async (project) => {
			try {
				await this.startProject(project, this.nextProjectID++);
			} catch (error) {
				await disposeClient(project);
				project.client = undefined;
				void vscode.window.showErrorMessage(`Cannot start TypeRB project ${project.configPath}: ${error.message ?? error}`);
			}
		}));
		for (const document of vscode.workspace.textDocuments) {
			await this.openDocumentNow(document);
		}
		runCodeLensProvider?.refresh();
		await Promise.all(added.map((project) => typeRBTests?.refreshProject(project)));
	}

	configured(filename) {
		return this.projects.some((project) => containsPath(project.root, filename) || containsPath(project.sourceRoot, filename));
	}

	// When a directory moves VS Code can report just its path. Watch the
	// workspace even when no project has been discovered yet.
	watchDirectories(pattern = "**/*") {
		const watcher = vscode.workspace.createFileSystemWatcher(pattern, false, true, false);
		const ignored = (file) => file.split(path.sep).some((part) => [".git", ".trb", "node_modules"].includes(part))
			|| this.projects.some((project) => containsPath(project.outputRoot, file));
		watcher.onDidDelete(({ fsPath }) => {
			if (ignored(fsPath)) return;
			for (const project of this.projects) {
				if (containsPath(fsPath, project.root)) this.scheduleReload();
				if (containsPath(fsPath, project.sourceRoot)
					|| (containsPath(project.sourceRoot, fsPath) && typeRBTests?.hasTestsBelow(project, fsPath))) {
					project.rescanSources = true;
					this.scheduleReload();
				}
			}
		});
		watcher.onDidCreate(async (uri) => {
			const directory = uri.fsPath;
			const folder = vscode.workspace.getWorkspaceFolder(uri);
			if (ignored(directory)) return;
			try {
				if (!(await lstat(directory)).isDirectory()) return;
				const contains = async (glob) => (await vscode.workspace.findFiles(
					new vscode.RelativePattern(uri, glob), "**/{.git,.trb,node_modules}/**", 1
				)).length > 0;
				// Servers can cache file paths. Restart only the affected
				// projects, keeping unsaved documents in the editor.
				const owners = this.projects.filter((project) => containsPath(project.sourceRoot, directory));
				const tests = owners.length > 0 && await contains("**/*_test.trb");
				for (const project of this.projects) {
					if (containsPath(directory, project.sourceRoot) || (tests && owners.includes(project))) {
						project.rescanSources = true;
						this.scheduleReload();
					}
				}
				if (folder && await contains("**/trbconfig.jsonc")) this.scheduleReload();
			} catch (error) {
				if (error.code !== "ENOENT" && error.code !== "ENOTDIR") console.error("Cannot scan TypeRB directory:", error);
			}
		});
		return watcher;
	}

	async startProject(project, index) {
		const server = project.server;
		// Deleting a whole project can produce only a directory event, with
		// no individual changes for its configuration or test files.
		project.rootWatcher = vscode.workspace.createFileSystemWatcher(
			new vscode.RelativePattern(path.dirname(project.root), literalGlobPattern(path.basename(project.root))),
			true, true, false
		);
		project.rootWatcher.onDidDelete(() => this.scheduleReload());
		if (!vscode.workspace.getWorkspaceFolder(vscode.Uri.file(project.sourceRoot))) {
			const root = containsPath(project.root, project.sourceRoot) ? project.root : project.sourceRoot;
			project.directoryWatcher = this.watchDirectories(new vscode.RelativePattern(root, "**/*"));
		}
		// A server may exit at startup when sourceDir is absent. Keep the
		// directory watcher alive until it returns, even for an empty folder.
		try {
			await stat(project.sourceRoot);
		} catch (error) {
			if (error.code === "ENOENT" || error.code === "ENOTDIR") return;
			throw error;
		}
		project.watcher = vscode.workspace.createFileSystemWatcher(
			new vscode.RelativePattern(project.sourceRoot, "**/*.trb")
		);
		project.client = new LanguageClient(
			`typerb-${index}`,
			`TypeRB Language Server (${project.label})`,
			{
				command: server.command,
				args: server.args,
				options: { cwd: project.root }
			},
			{
				documentSelector: [{
					scheme: "file",
					language: "trb",
					pattern: languageClientRelativePattern(project.sourceRoot, "**/*.trb")
				}],
				synchronize: { fileEvents: project.watcher },
				middleware: {
					workspace: {
						async didChangeWatchedFile(event, next) {
							await next(event);
							if (/_test\.trb$/i.test(event.uri)) await typeRBTests?.refreshProject(project);
						}
					},
					provideCodeLenses() {
						return [];
					}
				}
			}
		);
		project.testCommand = server.command;
		await project.client.start();
	}

	openDocument(document) {
		return this.enqueue(() => this.openDocumentNow(document));
	}

	async openDocumentNow(document) {
		if (document.languageId !== "trb" || document.uri.scheme !== "file") {
			return;
		}
		const filename = path.resolve(document.uri.fsPath);
		if (this.configured(filename) || this.standalones.has(filename)) return;
		// VS Code can retain a clean document after both its tab and the
		// underlying directory go away. Never launch a server in a missing cwd.
		try {
			await stat(document.isDirty ? path.dirname(filename) : filename);
		} catch (error) {
			if (error.code !== "ENOENT" && error.code !== "ENOTDIR") {
				void vscode.window.showErrorMessage(`Cannot read TypeRB file ${filename}: ${error.message}`);
			}
			return;
		}
		if (document.isClosed) return;
		await this.reconcileStandaloneDocuments();
		const { workspaceFolder, mode, runtime, server } = standaloneOptions(document.uri);
		const root = path.dirname(filename);
		const project = {
			standalone: true,
			filename,
			configUri: document.uri,
			workspaceFolder,
			root,
			sourceRoot: root,
			outputRoot: path.join(root, "build"),
			label: path.basename(filename),
			mode,
			runtime,
			runnable: modeRunnable(mode, runtime),
			files: new Set([filename]),
			forwardedDocuments: new Set(),
			diagnostics: new Map(),
		};
		this.standalones.set(filename, project);
		this.refreshStandaloneDiagnostics();
		try {
			project.watcher = vscode.workspace.createFileSystemWatcher(
				new vscode.RelativePattern(root, "**/*.trb")
			);
			project.client = new LanguageClient(
				`typerb-standalone-${this.nextStandaloneID++}`,
				`TypeRB Language Server (${project.label})`,
				{
					command: server.command,
					args: server.args,
					options: { cwd: root }
				},
				{
					documentSelector: [{
						scheme: "file",
						language: "trb",
						pattern: languageClientRelativePattern(root, literalGlobPattern(path.basename(filename)))
					}],
					synchronize: { fileEvents: project.watcher },
					middleware: {
						handleDiagnostics: (uri, diagnostics, next) => {
							next(uri, []);
							this.cacheStandaloneDiagnostics(project, uri, diagnostics);
						},
						provideCodeLenses() {
							return [];
						}
					}
				}
			);
			project.testCommand = server.command;
			project.clientStarted = false;
			project.clientRunning = false;
			project.clientState = project.client.onDidChangeState((event) => {
				const running = event.newState === State.Running;
				const replay = transitionStandaloneClient(project, running);
				if (!running) {
					project.diagnostics.clear();
					this.refreshStandaloneDiagnostics();
				}
				if (!replay) {
					return;
				}
				void (async () => {
					await this.refreshStandaloneFiles(project);
					await this.reconcileStandaloneDocuments();
				})().catch((error) => {
					console.error(`Cannot replay TypeRB helper documents for ${project.filename}:`, error);
				});
			});
			project.fileRootNotification = project.client.onNotification(
				"typerb/fileRootFilesChanged",
				(params) => void this.updateStandaloneFiles(project, params?.files)
			);
			await project.client.start();
			await this.refreshStandaloneFiles(project);
			await this.reconcileStandaloneDocuments();
		} catch (error) {
			this.standalones.delete(filename);
			this.refreshStandaloneDiagnostics();
			await disposeClient(project);
			project.client = undefined;
			void vscode.window.showErrorMessage(`Cannot start TypeRB standalone file ${filename}: ${error.message ?? error}`);
		}
	}

	async changeDocument(event) {
		const document = event.document;
		if (document.languageId !== "trb" || document.uri.scheme !== "file") {
			return;
		}
		const filename = path.resolve(document.uri.fsPath);
		await Promise.all([...this.standalones.values()].map(async (project) => {
			if (project.filename === filename || !project.forwardedDocuments.has(filename)) {
				return;
			}
			await project.client?.sendNotification("textDocument/didChange", {
				textDocument: { uri: document.uri.toString(), version: document.version },
				contentChanges: event.contentChanges.map(textDocumentContentChange)
			});
		}));
	}

	async saveDocument(document) {
		if (document.languageId !== "trb" || document.uri.scheme !== "file") {
			return;
		}
		const filename = path.resolve(document.uri.fsPath);
		await Promise.all([...this.standalones.values()].map(async (project) => {
			if (project.filename === filename || !project.forwardedDocuments.has(filename)) {
				return;
			}
			await project.client?.sendNotification("textDocument/didSave", {
				textDocument: { uri: document.uri.toString() },
				text: document.getText()
			});
		}));
	}

	closeDocument(document) {
		return this.enqueue(() => this.closeDocumentNow(document));
	}

	async closeDocumentNow(document) {
		if (document.uri.scheme !== "file") {
			return;
		}
		const filename = path.resolve(document.uri.fsPath);
		const project = this.standalones.get(filename);
		if (project !== undefined) {
			this.standalones.delete(filename);
			this.refreshStandaloneDiagnostics();
		}
		await Promise.all([...this.standalones.values()].map((candidate) =>
			this.closeForwardedDocument(candidate, document)
		));
		if (project === undefined) {
			return;
		}
		await disposeClient(project);
		await this.reconcileStandaloneDocuments();
		for (const candidate of vscode.workspace.textDocuments) {
			await this.openDocumentNow(candidate);
		}
	}

	projectForURI(uri) {
		if (uri?.scheme !== "file") {
			return undefined;
		}
		const filename = path.resolve(uri.fsPath);
		return projectForPath(this.projects, filename)
			?? this.standalones.get(filename)
			?? this.standaloneProjectsForPath(filename)[0];
	}

	diagnosticProjectForURI(uri) {
		return this.projectForURI(uri);
	}

	cacheStandaloneDiagnostics(project, uri, diagnostics) {
		if (this.standalones.get(project.filename) !== project) {
			return;
		}
		project.diagnostics.set(uri.toString(), { uri, diagnostics });
		this.publishStandaloneDiagnostics(uri);
	}

	publishStandaloneDiagnostics(uri) {
		const owner = this.diagnosticProjectForURI(uri);
		const diagnostics = owner?.standalone
			? owner.diagnostics.get(uri.toString())?.diagnostics
			: undefined;
		if (diagnostics === undefined || diagnostics.length === 0) {
			this.standaloneDiagnostics.delete(uri);
		} else {
			this.standaloneDiagnostics.set(uri, diagnostics);
		}
	}

	refreshStandaloneDiagnostics() {
		const uris = new Map();
		this.standaloneDiagnostics.forEach((uri) => uris.set(uri.toString(), uri));
		for (const project of this.standalones.values()) {
			for (const cached of project.diagnostics.values()) {
				uris.set(cached.uri.toString(), cached.uri);
			}
		}
		for (const uri of uris.values()) {
			this.publishStandaloneDiagnostics(uri);
		}
	}

	standaloneProjectsForPath(filename) {
		const resolved = path.resolve(filename);
		return [...this.standalones.values()].filter((project) => project.files.has(resolved));
	}

	async refreshStandaloneFiles(project) {
		if (project.client === undefined) {
			return;
		}
		try {
			await this.updateStandaloneFiles(project, await project.client.sendRequest("typerb/fileRootFiles", {}));
		} catch {
			// Older language servers only report the standalone entry file.
		}
	}

	async updateStandaloneFiles(project, values) {
		if (!Array.isArray(values) || this.standalones.get(project.filename) !== project) {
			return;
		}
		project.files = new Set([
			project.filename,
			...values.filter((value) => typeof value === "string").map((value) => path.resolve(value))
		]);
		this.refreshStandaloneDiagnostics();
		await this.reconcileStandaloneDocuments();
	}

	async reconcileStandaloneDocuments() {
		const documents = vscode.workspace.textDocuments.filter((document) =>
			document.languageId === "trb" && document.uri.scheme === "file"
		);
		await Promise.all([...this.standalones.values()].flatMap((project) => documents.map(async (document) => {
			const filename = path.resolve(document.uri.fsPath);
			const shouldForward = project.filename !== filename && containsPath(project.root, filename);
			if (shouldForward && !project.forwardedDocuments.has(filename) && project.clientRunning) {
				project.forwardedDocuments.add(filename);
				try {
					await project.client.sendNotification("textDocument/didOpen", {
						textDocument: {
							uri: document.uri.toString(),
							languageId: document.languageId,
							version: document.version,
							text: document.getText()
						}
					});
				} catch (error) {
					project.forwardedDocuments.delete(filename);
					throw error;
				}
			} else if (!shouldForward && project.forwardedDocuments.has(filename)) {
				await this.closeForwardedDocument(project, document);
			}
		})));
	}

	async closeForwardedDocument(project, document) {
		const filename = path.resolve(document.uri.fsPath);
		if (!project.forwardedDocuments.delete(filename)) {
			return;
		}
		await project.client?.sendNotification("textDocument/didClose", {
			textDocument: { uri: document.uri.toString() }
		});
	}

	firstProject() {
		return this.allProjects().find((project) => projectRunnable(project));
	}

	projectForConfigPath(configPath) {
		const resolved = path.resolve(configPath);
		return this.projects.find((project) => project.configPath === resolved);
	}

	allProjects() {
		return [...this.projects, ...this.standalones.values()];
	}

	stop() {
		if (this.stopping) return this.stopping;
		clearTimeout(this.reloadTimer);
		this.stopping = this.documentQueue.then(async () => {
			this.watchExplicitConfigs(new Map());
			const projects = this.allProjects();
			this.projects = [];
			this.standalones.clear();
			await Promise.all(projects.map(disposeClient));
			this.standaloneDiagnostics.dispose();
		});
		return this.stopping;
	}
}

async function disposeClient(project) {
	project.clientState?.dispose();
	project.fileRootNotification?.dispose();
	project.rootWatcher?.dispose();
	project.directoryWatcher?.dispose();
	project.watcher?.dispose();
	try {
		if (project.client?.needsStop()) await project.client.dispose();
	} catch (error) {
		console.error(`Cannot dispose TypeRB client for ${project.label}:`, error);
	}
}

function standaloneOptions(uri) {
	const workspaceFolder = vscode.workspace.getWorkspaceFolder(uri);
	const settings = vscode.workspace.getConfiguration("typerb", uri);
	const mode = settings.get("standalone.mode", "go");
	const runtime = settings.get("standalone.typescript.runtime", "node");
	const server = resolveServerOptions({
		path: settings.get("server.path", "trb"),
		file: uri.fsPath, mode, runtime
	}, workspaceFolder?.uri.fsPath);
	return { workspaceFolder, mode, runtime, server };
}

function languageClientRelativePattern(root, pattern) {
	// LanguageClient converts protocol selectors back to VS Code selectors.
	// Supplying the protocol shape preserves the base URI; a vscode.RelativePattern
	// instance is otherwise reduced to an unscoped language selector.
	return { baseUri: vscode.Uri.file(root).toString(), pattern };
}

function textDocumentContentChange(change) {
	if (change.range === undefined) {
		return { text: change.text };
	}
	return {
		range: {
			start: { line: change.range.start.line, character: change.range.start.character },
			end: { line: change.range.end.line, character: change.range.end.character }
		},
		rangeLength: change.rangeLength,
		text: change.text
	};
}

function projectSettings(project) {
	return vscode.workspace.getConfiguration("typerb", project.workspaceFolder?.uri ?? project.configUri);
}

function explicitConfigs() {
	const candidates = new Map();
	for (const workspaceFolder of vscode.workspace.workspaceFolders ?? []) {
		const settings = vscode.workspace.getConfiguration("typerb", workspaceFolder.uri);
		const configured = settings.get("server.config", "").trim();
		if (configured === "") {
			continue;
		}
		const configPath = path.isAbsolute(configured)
			? configured
			: path.resolve(workspaceFolder.uri.fsPath, configured);
		candidates.set(path.resolve(configPath), {
			configUri: vscode.Uri.file(configPath),
			workspaceFolder
		});
	}
	return candidates;
}

async function discoverProjects(explicit) {
	const candidates = new Map();
	const found = await vscode.workspace.findFiles(
		"**/trbconfig.jsonc",
		"**/{.git,.trb,node_modules}/**"
	);
	for (const configUri of found) {
		const workspaceFolder = vscode.workspace.getWorkspaceFolder(configUri);
		candidates.set(path.resolve(configUri.fsPath), { configUri, workspaceFolder });
	}
	for (const [file, candidate] of explicit) candidates.set(file, candidate);
	const projects = [];
	for (const [configPath, candidate] of candidates) {
		try {
			const source = await readFile(configPath, "utf8");
			const paths = projectPaths(configPath, source);
			const relative = candidate.workspaceFolder === undefined
				? configPath
				: path.relative(candidate.workspaceFolder.uri.fsPath, paths.root) || ".";
			projects.push({
				...candidate,
				...paths,
				source,
				server: resolveServerOptions({
					path: projectSettings(candidate).get("server.path", "trb"),
					config: configPath
				}, candidate.workspaceFolder?.uri.fsPath),
				configPath,
				label: paths.name || relative
			});
		} catch (error) {
			void vscode.window.showErrorMessage(`Cannot load TypeRB project ${configPath}: ${error.message}`);
		}
	}
	return excludeGeneratedProjects(projects).sort((left, right) => left.configPath.localeCompare(right.configPath));
}

class RunCodeLensProvider {
	constructor(manager) {
		this.manager = manager;
		this.changed = new vscode.EventEmitter();
		this.onDidChangeCodeLenses = this.changed.event;
	}

	refresh() {
		this.changed.fire();
	}

	async provideCodeLenses(document, token) {
		const project = this.manager.projectForURI(document.uri);
		if (project?.client === undefined) {
			return [];
		}
		if (project.standalone && path.resolve(document.uri.fsPath) !== project.filename) {
			return [];
		}
		let items;
		try {
			items = await project.client.sendRequest(
				"textDocument/codeLens",
				{ textDocument: { uri: document.uri.toString() } },
				token
			);
			if (items.length === 0 && /_test\.trb$/i.test(document.uri.fsPath)
				&& testSelection(project) !== "none" && !token.isCancellationRequested) {
				const tests = await project.client.sendRequest("typerb/discoverTests", {}, token);
				const local = tests.filter((test) => vscode.Uri.parse(test.uri).fsPath === document.uri.fsPath);
				items = discoveredTestLenses(project, document.uri.toString(), local);
			}
		} catch {
			return [];
		}
		const running = debugSessionFor(projectSessionKey(project), "application") !== undefined;
		return items.flatMap((item) => {
			const range = new vscode.Range(
				item.range.start.line,
				item.range.start.character,
				item.range.end.line,
				item.range.end.character
			);
			if (["typerb.runTest", "typerb.debugTest", "typerb.runTestFile"].includes(item.command?.command)) {
				const selection = testSelection(project);
				if (selection === "none" || (selection === "file" && item.command.command !== "typerb.runTestFile")) return [];
			}
			if (item.command?.command !== "typerb.runProject") {
				return [new vscode.CodeLens(range, item.command)];
			}
			const run = new vscode.CodeLens(range, {
				title: runCodeLensTitle(running),
				command: item.command.command,
				arguments: item.command.arguments
			});
			if (!project.standalone || project.mode !== "go") {
				return [run];
			}
			return [run, new vscode.CodeLens(range, {
				title: "$(debug-alt) Debug",
				command: "typerb.debugFile",
				arguments: item.command.arguments
			})];
		});
	}

	dispose() {
		this.changed.dispose();
	}
}

class TypeRBTestController {
	constructor(manager) {
		this.manager = manager;
		this.controller = vscode.tests.createTestController("typerb", "TypeRB");
		this.metadata = new Map();
		this.runTag = new vscode.TestTag("typerb-run");
		this.debugTag = new vscode.TestTag("typerb-go-debug");
		this.controller.refreshHandler = () => this.refresh();
		this.controller.createRunProfile(
			"Run",
			vscode.TestRunProfileKind.Run,
			(request, token) => this.run(request, token),
			true,
			this.runTag
		);
		this.controller.createRunProfile(
			"Debug",
			vscode.TestRunProfileKind.Debug,
			(request, token) => this.debug(request, token),
			true,
			this.debugTag
		);
	}

	async refresh() {
		await Promise.all(this.manager.projects.map((project) => this.refreshProject(project)));
	}

	hasTestsBelow(project, directory) {
		for (const entry of this.metadata.values()) {
			if (entry.project !== project || entry.kind !== "file") continue;
			const file = entry.item.uri.fsPath;
			if (file !== directory && containsPath(directory, file)) return true;
		}
		return false;
	}

	removeProject(project) {
		this.controller.items.delete(`project:${project.configPath}`);
		this.clearMetadata(project);
	}

	clearMetadata(project) {
		for (const [id, metadata] of this.metadata) {
			if (metadata.project === project) this.metadata.delete(id);
		}
	}

	async refreshProject(project) {
		if (project?.client === undefined || project.standalone || !this.manager.projects.includes(project)) {
			return false;
		}
		const revision = (project.testDiscoveryRevision ?? 0) + 1;
		project.testDiscoveryRevision = revision;
		project.testDiscovery = this.discover(project, revision);
		return project.testDiscovery;
	}

	async discover(project, revision) {
		let discovered;
		try {
			discovered = await project.client.sendRequest("typerb/discoverTests", {});
		} catch {
			// A save may supersede the command's request with a newer discovery.
		}
		const missing = new Set();
		// VS Code can retain a clean document after its last tab and file are
		// gone. The server still sees an open document until didClose arrives.
		await Promise.all(vscode.workspace.textDocuments.map(async (document) => {
			const { uri } = document;
			if (uri.scheme !== "file" || document.isDirty || !/_test\.trb$/i.test(uri.fsPath)
				|| !containsPath(project.sourceRoot, uri.fsPath)) return;
			try {
				await stat(uri.fsPath);
			} catch (error) {
				if (error.code === "ENOENT" || error.code === "ENOTDIR") missing.add(uri.fsPath);
			}
		}));
		if (revision !== project.testDiscoveryRevision) return project.testDiscovery;
		if (!Array.isArray(discovered) || !this.manager.projects.includes(project)) return false;
		const rootID = `project:${project.configPath}`;
		let root = this.controller.items.get(rootID);
		if (root === undefined) {
			root = this.controller.createTestItem(rootID, project.label, project.configUri);
			this.controller.items.add(root);
		}
		const selection = testSelection(project);
		const tags = selection === "none" ? [] : [this.runTag];
		if (project.mode === "go" && selection !== "none") tags.push(this.debugTag);
		root.tags = tags;
		this.clearMetadata(project);
		root.children.replace([]);
		this.metadata.set(root.id, { project, item: root, kind: "project", fullName: "" });
		const byID = new Map();
		const byFile = new Map();
		for (const raw of discovered) {
			const uri = vscode.Uri.parse(raw.uri);
			if (missing.has(uri.fsPath)) continue;
			let file = byFile.get(raw.uri);
			if (file === undefined) {
				file = this.controller.createTestItem(`file:${project.configPath}:${raw.uri}`, path.relative(project.sourceRoot, uri.fsPath), uri);
				file.tags = root.tags;
				byFile.set(raw.uri, file);
				this.metadata.set(file.id, { project, item: file, kind: "file", fullName: "" });
				root.children.add(file);
			}
			const id = `${project.configPath}:${raw.id}`;
			const item = this.controller.createTestItem(id, raw.name, uri);
			item.tags = selection === "file" ? [] : tags;
			item.range = new vscode.Range(raw.range.start.line, raw.range.start.character, raw.range.end.line, raw.range.end.character);
			byID.set(raw.id, item);
			this.metadata.set(item.id, { project, item, kind: raw.kind, fullName: raw.fullName });
			(byID.get(raw.parentId) ?? file).children.add(item);
		}
		return true;
	}

	async select(uriValue, kind, fullName, debug) {
		const uri = uriValue?.fsPath ? uriValue : runURI(uriValue);
		const project = uri && this.manager.projectForURI(uri);
		if (!project || project.standalone) {
			void vscode.window.showErrorMessage("Open a TypeRB project test file first.");
			return false;
		}
		const editor = vscode.window.activeTextEditor;
		const cursor = editor?.document.uri.fsPath === uri.fsPath ? editor.selection.active : undefined;
		const selection = testSelection(project);
		if (selection === "none" || (selection === "file" && kind !== "file")) {
			void vscode.window.showErrorMessage(selection === "none"
				? "This project does not support running tests."
				: "Run the entire test file or project with this compiler.");
			return false;
		}
		if (!(await this.refreshProject(project))) {
			void vscode.window.showErrorMessage("Could not refresh TypeRB tests. Check the language server and try again.");
			return false;
		}
		let selected;
		for (const metadata of this.metadata.values()) {
			if (metadata.project !== project || metadata.kind !== kind) continue;
			const item = metadata.item;
			if (item.uri.fsPath !== uri.fsPath) continue;
			if (kind === "test") {
				if (fullName === undefined && (!cursor || !item.range?.contains(cursor))) continue;
				if (fullName !== undefined && metadata.fullName !== fullName) continue;
			}
			selected = item;
			break;
		}
		if (selected === undefined) {
			void vscode.window.showErrorMessage(fullName ? `TypeRB could not find test ${fullName}.` :
				kind === "file" ? "Open a TypeRB test file." : "Place the cursor inside a TypeRB test.");
			return false;
		}
		const cancellation = new vscode.CancellationTokenSource();
		try {
			const request = new vscode.TestRunRequest([selected]);
			if (debug) {
				await this.debug(request, cancellation.token);
			} else {
				return await this.run(request, cancellation.token);
			}
		} finally {
			cancellation.dispose();
		}
	}

	async debug(request, token) {
		const invocations = this.invocations(request);
		if (invocations.length === 0 || token.isCancellationRequested) {
			return;
		}
		if (invocations.length > 1) {
			void vscode.window.showInformationMessage("TypeRB debugs one selected test group at a time. Start another debug session for the remaining selection.");
		}
		const invocation = invocations[0];
		if (invocation.project.mode !== "go") {
			void vscode.window.showErrorMessage(`Source debugging tests is not yet available for mode: ${invocation.project.mode}. Run the tests normally instead.`);
			return;
		}
		if (!(await saveTypeRBDocuments(invocation.project))) {
			void vscode.window.showErrorMessage("Save TypeRB project files before debugging tests.");
			return;
		}
		if (token.isCancellationRequested) return;
		const running = debugSessionFor(invocation.project.configPath, "test");
		if (running !== undefined) {
			await vscode.debug.stopDebugging(running);
		}
		if (token.isCancellationRequested) return;
		const configuration = debugConfigurationForTest(invocation.project, invocation.filter, invocation.file, invocation.names);
		const started = await vscode.debug.startDebugging(invocation.project.workspaceFolder, configuration);
		if (!started) {
			void vscode.window.showErrorMessage(`Cannot debug TypeRB tests in ${invocation.project.label}.`);
		}
	}

	leafTests(item, result = []) {
		const metadata = this.metadata.get(item.id);
		if (metadata?.kind === "test") {
			result.push(item);
			return result;
		}
		item.children.forEach((child) => this.leafTests(child, result));
		return result;
	}

	invocations(request) {
		const excluded = new Set();
		for (const item of request.exclude ?? []) {
			for (const leaf of this.leafTests(item)) {
				excluded.add(leaf.id);
			}
		}
		const selected = [];
		if (request.include === undefined) {
			this.controller.items.forEach((item) => {
				if (item.tags.length) selected.push(item);
			});
		} else {
			selected.push(...request.include);
		}
		const result = [];
		const covered = new Set();
		for (const item of selected) {
			const metadata = this.metadata.get(item.id);
			if (metadata === undefined) {
				continue;
			}
			const children = this.leafTests(item);
			const leaves = children.filter((leaf) => !excluded.has(leaf.id) && !covered.has(leaf.id));
			if (leaves.length === 0) {
				continue;
			}
			for (const leaf of leaves) {
				covered.add(leaf.id);
			}
			if (leaves.length === children.length) {
				const files = new Set(leaves.map((leaf) => leaf.uri.fsPath));
				const file = metadata.kind === "project" || files.size !== 1 ? "" : leaves[0].uri.fsPath;
				result.push({ project: metadata.project, filter: metadata.fullName, file, tests: leaves });
			} else {
				for (const leaf of leaves) {
					const leafMetadata = this.metadata.get(leaf.id);
					result.push({ project: leafMetadata.project, filter: leafMetadata.fullName, file: leaf.uri.fsPath, tests: [leaf] });
				}
			}
		}
		// Saving can refresh Test Explorer and replace the discovered item IDs.
		return result.map((invocation) => ({
			...invocation, names: invocation.tests.map((item) => this.metadata.get(item.id).fullName),
		}));
	}

	async run(request, token) {
		const testRun = this.controller.createTestRun(request);
		const cancellation = new vscode.CancellationTokenSource();
		const stop = () => cancellation.cancel();
		const subscriptions = [token, testRun.token].map((source) => source.onCancellationRequested(stop));
		try {
			if (token.isCancellationRequested || testRun.token.isCancellationRequested) return false;
			const invocations = this.invocations(request);
			let passed = invocations.length > 0;
			for (const invocation of invocations) {
				if (cancellation.token.isCancellationRequested) return false;
				const result = await this.runInvocation(testRun, invocation, cancellation.token);
				if (!result) passed = false;
			}
			return passed;
		} finally {
			for (const subscription of subscriptions) subscription.dispose();
			cancellation.dispose();
			testRun.end();
		}
	}

	async runInvocation(testRun, invocation, token) {
		if (!(await saveTypeRBDocuments(invocation.project))) {
			for (const item of invocation.tests) {
				testRun.errored(item, new vscode.TestMessage("Save TypeRB project files before running tests."));
			}
			return;
		}
		if (token.isCancellationRequested) return false;
		const byIdentity = new Map(invocation.tests.map((item, i) => [
			testIdentity(invocation.names[i], item.uri.fsPath), item,
		]));
		const byName = new Map();
		for (const [i, name] of invocation.names.entries()) {
			byName.set(name, byName.has(name) ? undefined : invocation.tests[i]);
		}
		const pending = new Set(invocation.tests);
		let buffer = "";
		let diagnostic = "";
		const sources = new Map();
		const failures = [];
		const reportFailure = async (item, event) => {
			const message = new vscode.TestMessage(event.message || "Test failed");
			const position = await testFailureLocation(invocation.project, event, sources);
			if (position) {
				const { file, line, character } = position;
				message.location = new vscode.Location(vscode.Uri.file(file), new vscode.Position(line, character));
			}
			testRun.failed(item, message);
		};
		let total;
		const consume = (text) => {
			buffer += text;
			const lines = buffer.split(/\r?\n/);
			buffer = lines.pop() ?? "";
			for (const line of lines) {
				const event = decodeTestEvent(line);
				if (event === undefined) {
					if (line !== "") testRun.appendOutput(line + "\r\n");
					continue;
				}
				if (event.type === "test_summary") {
					total = event.total;
					continue;
				}
				const item = typeof event.test_file === "string"
					? byIdentity.get(testIdentity(event.name, event.test_file))
					: byName.get(event.name);
				if (!pending.has(item)) continue;
				if (event.type === "test_passed" || event.type === "test_failed") pending.delete(item);
				if (event.type === "test_started") testRun.started(item);
				if (event.type === "test_passed") testRun.passed(item);
				if (event.type === "test_failed") failures.push(reportFailure(item, event));
			}
		};
		const execute = (specification, build) => {
			const runner = new TypeRBProcess(specification);
			let cancellation;
			return new Promise((resolve) => {
				cancellation = token.onCancellationRequested(() => {
					void runner.stop().catch((error) => resolve({ code: -1, error }));
				});
				runner.on("output", (category, text) => {
					if (category === "stdout" && !build) {
						consume(text);
					} else if (category === "stderr") {
						if (diagnostic === "") diagnostic = text.trim().split(/\r?\n/, 1)[0].slice(0, 500);
						testRun.appendOutput(text.replace(/\r?\n/g, "\r\n"));
					}
				});
				runner.once("error", (error) => resolve({ code: -1, error }));
				runner.once("exit", (code) => resolve({ code: code ?? -1 }));
				runner.start();
			}).finally(() => cancellation?.dispose());
		};
		const names = invocation.filter === "" ? [] : invocation.names;
		const status = await runTests(invocation.project, invocation.file, names, token, debugArtifacts, execute)
			.catch((error) => ({ code: -1, error }));
		if (!token.isCancellationRequested && buffer !== "") consume("\n");
		await Promise.all(failures);
		if (token.isCancellationRequested || !status) return false;
		if (total !== undefined && total !== invocation.tests.length) {
			const message = new vscode.TestMessage(`Expected ${invocation.tests.length} tests but the runner reported ${total}. Refresh Test Explorer and try again.`);
			for (const item of invocation.tests) testRun.errored(item, message);
			return false;
		}
		if (status.code !== 0 && failures.length === 0) {
			const message = new vscode.TestMessage(status.error?.message || diagnostic || `trb test exited with status ${status.code}`);
			for (const item of invocation.tests) testRun.errored(item, message);
		} else {
			for (const item of pending) testRun.errored(item, new vscode.TestMessage("No test result received. Refresh Test Explorer and try again."));
		}
		return status.code === 0 && failures.length === 0 && pending.size === 0;
	}

	dispose() {
		this.metadata.clear();
		this.controller.dispose();
	}
}

function testIdentity(name, filename) {
	return `${name}\0${path.resolve(filename)}`;
}

async function startRepl() {
	const uri = runURI();
	let project = uri && projectManager?.projectForURI(uri);
	if (!uri) {
		const projects = projectManager?.allProjects() ?? [];
		if (projects.length > 1) {
			const selection = await vscode.window.showQuickPick(projects.map((item) => ({
				label: item.label,
				description: item.standalone ? item.filename : item.configPath,
				project: item,
			})), { placeHolder: "Choose a TypeRB REPL context" });
			if (!selection) return;
			project = selection.project;
		} else {
			project = projects[0];
		}
	}
	const resource = project?.configUri ?? uri;
	const folder = project?.workspaceFolder ?? (resource && vscode.workspace.getWorkspaceFolder(resource));
	const settings = vscode.workspace.getConfiguration("typerb", folder?.uri ?? resource);
	// The default standalone editing mode and server path do not select a
	// REPL. A configured project or explicit setting supplies that context.
	function explicit(key) {
		const value = settings.inspect(key);
		return value?.workspaceFolderValue ?? value?.workspaceValue ?? value?.globalValue;
	}
	const options = resolveReplOptions({
		path: explicit("server.path"),
		replPath: settings.get("repl.path"),
		config: project?.standalone ? undefined : project?.configPath,
		file: project?.filename ?? (uri?.scheme === "file" ? uri.fsPath : undefined),
		mode: project?.configPath ? project.mode : explicit("standalone.mode"),
	}, folder?.uri.fsPath);
	vscode.window.createTerminal(options).show();
}

async function runProject(uriValue) {
	const uri = runURI(uriValue);
	const project = uri === undefined
		? projectManager?.firstProject()
		: projectManager?.projectForURI(uri);
	if (project === undefined) {
		void vscode.window.showErrorMessage("Open a TypeRB project or standalone file before running main().");
		return;
	}
	if (!(await saveTypeRBDocuments(project))) {
		void vscode.window.showErrorMessage("Save TypeRB files before running main().");
		return;
	}
	const running = debugSessionFor(projectSessionKey(project), "application");
	if (running !== undefined) {
		if (vscode.debug.activeDebugSession?.id === running.id) {
			await vscode.commands.executeCommand(clearDebugConsoleCommand);
		}
		// Delve reads rebuild from the launch arguments of each restart request.
		await running.customRequest("restart", { arguments: running.configuration });
		return;
	}
	const configuration = debugConfigurationForProject(project, [], true);
	const started = await vscode.debug.startDebugging(project.workspaceFolder, configuration);
	if (!started) {
		void vscode.window.showErrorMessage(`Cannot start TypeRB ${project.standalone ? "file" : "project"} ${project.label}.`);
	}
}

async function debugFile(uriValue) {
	const uri = runURI(uriValue);
	const project = uri === undefined ? undefined : projectManager?.projectForURI(uri);
	if (
		project?.standalone !== true ||
		uri.scheme !== "file" ||
		path.resolve(uri.fsPath) !== project.filename
	) {
		void vscode.window.showErrorMessage("Open a standalone TypeRB file with main() before debugging it.");
		return;
	}
	if (project.mode !== "go") {
		void vscode.window.showErrorMessage(`Source debugging is not yet available for mode: ${project.mode}.`);
		return;
	}
	if (!(await saveTypeRBDocuments(project))) {
		void vscode.window.showErrorMessage("Save the standalone TypeRB file before debugging it.");
		return;
	}
	const running = debugSessionFor(projectSessionKey(project), "application");
	if (running !== undefined) {
		await vscode.debug.stopDebugging(running);
	}
	const started = await vscode.debug.startDebugging(
		project.workspaceFolder,
		debugConfigurationForProject(project)
	);
	if (!started) {
		void vscode.window.showErrorMessage(`Cannot debug TypeRB file ${project.label}.`);
	}
}

function runURI(value) {
	if (typeof value === "string" && value !== "") {
		return vscode.Uri.parse(value);
	}
	const editor = vscode.window.activeTextEditor;
	if (editor?.document.languageId === "trb") {
		return editor.document.uri;
	}
	return undefined;
}

async function saveTypeRBDocuments(project) {
	if (project.standalone) {
		await projectManager?.refreshStandaloneFiles(project);
	}
	const documents = vscode.workspace.textDocuments.filter((document) =>
		document.languageId === "trb" &&
		document.isDirty &&
		(project.standalone
			? document.uri.scheme === "file" && project.files.has(path.resolve(document.uri.fsPath))
			: projectManager?.projectForURI(document.uri) === project)
	);
	const saved = await Promise.all(documents.map((document) => document.save()));
	return saved.every(Boolean);
}

async function stopProject(uriValue) {
	const uri = runURI(uriValue);
	const project = uri === undefined ? undefined : projectManager?.projectForURI(uri);
	const session = project === undefined
		? vscode.debug.activeDebugSession
		: debugSessionFor(projectSessionKey(project));
	if (session?.type !== "typerb") {
		return;
	}
	await vscode.debug.stopDebugging(session);
}

async function deactivate() {
	await Promise.all([...debugSessions.values()].map((session) => vscode.debug.stopDebugging(session)));
	debugSessions.clear();
	try {
		await debugAdapterFactory?.stop();
	} catch (error) {
		console.error("Cannot fully stop the TypeRB debugger during deactivation:", error);
	}
	try {
		await projectManager?.stop();
	} catch (error) {
		console.error("Cannot fully stop TypeRB language servers during deactivation:", error);
	}
	try {
		await debugArtifacts?.dispose();
	} catch (error) {
		console.error("Cannot fully remove TypeRB debug artifacts during deactivation:", error);
	}
	debugAdapterFactory = undefined;
	projectManager = undefined;
	debugArtifacts = undefined;
	typeRBTests = undefined;
	runCodeLensProvider = undefined;
}

class TypeRBDebugConfigurationProvider {
	constructor(manager) {
		this.manager = manager;
	}

	provideDebugConfigurations(folder) {
		return this.manager.allProjects()
			.filter((project) => projectRunnable(project) && (folder === undefined || project.workspaceFolder === folder))
			.map((project) => debugConfigurationForProject(
				project,
				[],
				project.mode !== "go"
			));
	}

	async resolveDebugConfiguration(folder, configuration, token) {
		const project = this.selectProject(folder, configuration);
		if (project === undefined) {
			void vscode.window.showErrorMessage("TypeRB could not find a runnable project for this debug configuration.");
			return undefined;
		}
		if (!projectRunnable(project)) {
			void vscode.window.showErrorMessage(project.mode === "trb"
				? "Use the Native compiler to run a trb project."
				: "Start TypeRB browser projects with the browser toolchain.");
			return undefined;
		}
		const programArgs = Array.isArray(configuration.args) ? configuration.args : [];
		const noDebug = configuration.noDebug === true;
		if (!noDebug && project.mode !== "go") {
			void vscode.window.showErrorMessage(`Source debugging is not yet available for mode: ${project.mode}. Use Run Without Debugging instead.`);
			return undefined;
		}
		if (!(await saveTypeRBDocuments(project))) {
			void vscode.window.showErrorMessage("Save TypeRB files before starting Run and Debug.");
			return undefined;
		}
		const resolved = {
			...configuration,
			...debugConfigurationForProject(project, programArgs, noDebug),
			name: configuration.name || `TypeRB: ${project.label}`,
			env: configuration.env ?? {},
		};
		if (token?.isCancellationRequested) {
			return undefined;
		}
		if (noDebug) {
			return resolved;
		}
		const settings = projectSettings(project);
		const test = typeof configuration.testFilter === "string";
		const standalone = project.standalone && !test;
		const name = test ? "tests" : "app";
		const artifact = reserveDebugArtifact(process.platform === "win32" ? name + ".exe" : name);
		return {
			...resolved,
			mode: "exec",
			// Delve restarts the session executable built by the TypeRB compiler.
			rebuild: false,
			standaloneDebugBuild: standalone,
			configuredDebugBuild: !standalone,
			program: artifact.program,
			debugArtifactDirectory: artifact.directory,
			dlvToolPath: resolveDebugToolPath(settings.get("debug.go.path", "dlv"), project.workspaceFolder?.uri.fsPath),
		};
	}

	selectProject(folder, configuration) {
		const configured = configuration.config ?? configuration.configPath;
		if (typeof configured === "string" && configured !== "") {
			const root = folder?.uri.fsPath;
			const workspaceRelative = root === undefined
				? configured
				: configured.replace(/^\$\{workspaceFolder\}[\\/]/, "");
			const configPath = path.isAbsolute(workspaceRelative) || root === undefined
				? workspaceRelative
				: path.resolve(root, workspaceRelative);
			return this.manager.projectForConfigPath(configPath);
		}
		if (typeof configuration.file === "string" && configuration.file !== "") {
			return this.manager.projectForURI(vscode.Uri.file(configuration.file));
		}
		const editor = vscode.window.activeTextEditor;
		const active = editor?.document.languageId === "trb"
			? this.manager.projectForURI(editor.document.uri)
			: undefined;
		if (active !== undefined && (folder === undefined || active.workspaceFolder === folder)) {
			return active;
		}
		return this.manager.allProjects().find((project) =>
			projectRunnable(project) && (folder === undefined || project.workspaceFolder === folder)
		);
	}
}

function debugConfigurationForProject(project, programArgs = [], noDebug = false) {
	const settings = projectSettings(project);
	const workspaceRoot = project.workspaceFolder?.uri.fsPath;
	const run = resolveRunOptions(
		project.standalone ? {
			path: settings.get("server.path", "trb"),
			config: "",
			file: project.filename,
			mode: project.mode,
			runtime: project.runtime,
		} : {
			path: settings.get("server.path", "trb"),
			config: project.configPath,
		},
		workspaceRoot,
		programArgs
	);
	return {
		type: "typerb",
		request: "launch",
		name: `TypeRB: ${project.label}`,
		...(project.standalone ? {
			file: project.filename,
			mode: project.mode,
			runtime: project.runtime,
		} : {
			config: project.configPath,
			configPath: project.configPath,
		}),
		projectKey: projectSessionKey(project),
		command: run.command,
		commandArgs: run.args,
		cwd: project.root,
		projectName: project.label,
		args: [...programArgs],
		noDebug,
		internalConsoleOptions: "openOnSessionStart",
	};
}

function projectSessionKey(project) {
	return path.resolve(project.standalone ? project.filename : project.configPath);
}

function debugSessionKey(session) {
	if (session.type !== "typerb") {
		return undefined;
	}
	const value = session.configuration.projectKey ?? session.configuration.configPath ?? session.configuration.file;
	return typeof value === "string" && value !== "" ? path.resolve(value) : undefined;
}

function debugSessionFor(projectKey, kind) {
	const matches = (session) => {
		if (debugSessionKey(session) !== projectKey) return false;
		const sessionKind = typeof session.configuration.testFilter === "string" ? "test" : "application";
		return kind === undefined || kind === sessionKind;
	};
	const active = debugSessions.get(vscode.debug.activeDebugSession?.id);
	return active && matches(active) ? active : Array.from(debugSessions.values()).findLast(matches);
}

function debugConfigurationForTest(project, filter, file, names) {
	return {
		...debugConfigurationForProject(project),
		name: filter === "" ? `TypeRB Tests: ${project.label}` : `TypeRB Test: ${filter}`,
		testFilter: filter,
		env: testEnvironment(file, names, "human"),
	};
}

class TypeRBDebugAdapterFactory {
	constructor(artifacts) {
		this.artifactSessions = new DebugArtifactSessions(artifacts);
		this.processes = new Map();
	}

	async createDebugAdapterDescriptor(session) {
		if (session.configuration.noDebug === true) {
			return new vscode.DebugAdapterInlineImplementation(new TypeRBDebugSession());
		}
		const configuration = session.configuration;
		const builds = configuration.standaloneDebugBuild === true || configuration.configuredDebugBuild === true;
		if (configuration.mode !== "exec" || typeof configuration.program !== "string") {
			throw new Error("TypeRB source debugging requires a prepared Go executable");
		}
		if (builds) {
			try {
				const artifact = await this.artifactSessions.prepare(
					session.id,
					path.basename(configuration.program),
					(program, signal) => buildDebugExecutable(configuration, program, signal),
					{
						directory: configuration.debugArtifactDirectory,
						program: configuration.program
					}
				);
				configuration.program = artifact.program;
				configuration.debugArtifactDirectory = artifact.directory;
			} catch (error) {
				if (error.name === "AbortError") {
					throw error;
				}
				throw new Error(`Cannot prepare TypeRB debugger: ${debugBuildError(error)}`, { cause: error });
			}
		}
		const debuggerProcess = new DlvDAPProcess(session.configuration.dlvToolPath || "dlv");
		this.processes.set(session.id, debuggerProcess);
		try {
			const port = await debuggerProcess.start();
			return new vscode.DebugAdapterServer(port, "127.0.0.1");
		} catch (error) {
			this.processes.delete(session.id);
			try {
				await this.releaseAfterProcess(session, debuggerProcess);
			} catch (cleanupError) {
				console.error("Cannot clean up failed TypeRB debugger startup:", cleanupError);
			}
			throw error;
		}
	}

	async terminate(session) {
		const process = this.processes.get(session.id);
		this.processes.delete(session.id);
		await this.releaseAfterProcess(session, process);
	}

	async releaseAfterProcess(session, process) {
		const errors = [];
		try {
			await process?.stop();
		} catch (error) {
			errors.push(error);
		}
		try {
			await this.artifactSessions.release(session.id);
		} catch (error) {
			errors.push(error);
		}
		if (errors.length > 0) {
			throw new AggregateError(errors, "Cannot fully clean up the TypeRB debug session");
		}
	}

	async stop() {
		const processes = [...this.processes.values()];
		this.processes.clear();
		const results = await Promise.allSettled([
			...processes.map((process) => process.stop()),
			this.artifactSessions.dispose()
		]);
		const errors = results.filter((result) => result.status === "rejected").map((result) => result.reason);
		if (errors.length > 0) {
			throw new AggregateError(errors, "Cannot fully stop the TypeRB debugger");
		}
	}

	dispose() {
		void this.stop().catch((error) => {
			console.error("Cannot dispose TypeRB debugger:", error);
		});
	}
}

async function buildDebugExecutable(configuration, program, signal) {
	const build = configuration.standaloneDebugBuild === true
		? resolveStandaloneDebugBuildOptions({ path: configuration.command, file: configuration.file }, undefined, program)
		: {
			command: configuration.command,
			args: [
				typeof configuration.testFilter === "string" ? "test" : "build",
				"--config", configuration.configPath, "--compile", "--debug", "--outfile", program,
			],
		};
	await executeDebugBuild(build.command, build.args, {
		cwd: configuration.cwd,
		maxBuffer: 10 * 1024 * 1024,
	}, signal);
}

async function executeDebugBuild(command, args, options, signal) {
	if (signal.aborted) {
		throw debugBuildAbortError();
	}
	const runner = new TypeRBProcess({
		command,
		args,
		cwd: options.cwd,
		env: process.env,
	});
	let stdout = "";
	let stderr = "";
	let failure;
	const maxBuffer = options.maxBuffer ?? 10 * 1024 * 1024;
	const collect = (category, output) => {
		if (category === "stdout") stdout += output;
		else stderr += output;
		if (failure === undefined && Buffer.byteLength(stdout) + Buffer.byteLength(stderr) > maxBuffer) {
			failure = new Error(`TypeRB debug build output exceeded ${maxBuffer} bytes`);
			stopRunner();
		}
	};
	let rejectStopFailure;
	const stopFailure = new Promise((_, reject) => {
		rejectStopFailure = reject;
	});
	const stopRunner = () => {
		void runner.stop().catch(rejectStopFailure);
	};
	const exited = new Promise((resolve) => {
		runner.on("output", collect);
		runner.once("error", (error) => {
			failure = error;
			stopRunner();
		});
		runner.once("exit", (code, exitSignal) => resolve({ code, signal: exitSignal }));
	});
	const completed = Promise.race([exited, stopFailure]);
	const cancel = () => stopRunner();
	signal.addEventListener("abort", cancel, { once: true });
	try {
		runner.start();
		const result = await completed;
		if (signal.aborted) {
			await runner.stop();
			throw debugBuildAbortError();
		}
		if (failure !== undefined) {
			throw failure;
		}
		if (result.code !== 0) {
			throw new Error(`TypeRB debug build exited with status ${result.code}`);
		}
	} catch (error) {
		await runner.stop().catch(() => {});
		error.debugOutput = [stdout, stderr].filter(Boolean).join("\n");
		throw error;
	} finally {
		signal.removeEventListener("abort", cancel);
	}
}

function debugBuildAbortError() {
	const error = new Error("TypeRB debug build was cancelled");
	error.name = "AbortError";
	return error;
}

function resolveDebugToolPath(value, workspaceRoot) {
	if (value === "" || path.isAbsolute(value) || workspaceRoot === undefined || (!value.includes("/") && !value.includes("\\"))) {
		return value || "dlv";
	}
	return path.resolve(workspaceRoot, value);
}

function debugBuildError(error) {
	const output = typeof error.debugOutput === "string" ? error.debugOutput.trim() : "";
	return output || error.message;
}

module.exports = { activate, deactivate };
