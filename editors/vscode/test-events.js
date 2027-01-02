"use strict";

const { readFile } = require("node:fs/promises");
const path = require("node:path");
const { containsPath, isNativeCompiler } = require("./project-options");

function decodeTestEvent(line) {
	const value = line.trim();
	if (value === "") {
		return undefined;
	}
	let event;
	try {
		event = JSON.parse(value);
	} catch {
		return undefined;
	}
	if (event === null || typeof event !== "object" || typeof event.type !== "string") {
		return undefined;
	}
	if (!["test_started", "test_passed", "test_failed", "test_summary"].includes(event.type)) {
		return undefined;
	}
	return event;
}

async function testFailureLocation(project, event, sources) {
	if (typeof event.file !== "string" || !event.file || !Number.isSafeInteger(event.line)
		|| event.line < 1 || !Number.isSafeInteger(event.column) || event.column < 1) return;
	const file = path.resolve(project.root, event.file);
	const line = event.line - 1;
	const column = event.column - 1;
	const fallback = { file, line, character: column };
	if (column === 0 || !file.endsWith(".trb") || !containsPath(project.sourceRoot, file)) return fallback;
	if (!sources.has(file)) {
		sources.set(file, readFile(file, "utf8").then((source) => source.split(/\r?\n/)).catch(() => []));
	}
	const text = (await sources.get(file))[line];
	if (text === undefined) return fallback;
	// CLI reports count scalar values or UTF-8 bytes. VS Code uses UTF-16.
	const bytes = isNativeCompiler(project);
	let offset = 0;
	let character = 0;
	for (const scalar of text) {
		const width = bytes ? Buffer.byteLength(scalar) : 1;
		if (offset + width > column) break;
		offset += width;
		character += scalar.length;
	}
	return { file, line, character };
}

module.exports = { decodeTestEvent, testFailureLocation };
