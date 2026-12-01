"use strict";

const { copyFileSync, mkdirSync } = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const extensionRoot = path.resolve(__dirname, "../..");
const repositoryRoot = path.resolve(extensionRoot, "../..");
const binaryDirectory = path.join(extensionRoot, ".vscode-test", "bin");
const binaryPath = path.join(binaryDirectory, process.platform === "win32" ? "trb.exe" : "trb");

mkdirSync(binaryDirectory, { recursive: true });
const testCompiler = process.env.TYPERB_VSCODE_TEST_TRB || execFileSync(
	path.join(repositoryRoot, "tools", "build-native.sh"),
	{ cwd: repositoryRoot, encoding: "utf8", stdio: ["ignore", "pipe", "inherit"] }
).trim();
copyFileSync(path.resolve(testCompiler), binaryPath);
