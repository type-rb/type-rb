"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { decodeTestEvent, testFailureLocation } = require("../test-events");

test("decodes compiler-owned test events", () => {
	assert.deepEqual(
		decodeTestEvent('{"type":"test_failed","name":"Math / adds","test_file":"/src/math_test.trb","file":"/src/math.trb","line":4,"column":2,"message":"expected 2"}'),
		{ type: "test_failed", name: "Math / adds", test_file: "/src/math_test.trb", file: "/src/math.trb", line: 4, column: 2, message: "expected 2" }
	);
	assert.deepEqual(decodeTestEvent('{"type":"test_summary","total":3,"failed":1}'), {
		type: "test_summary",
		total: 3,
		failed: 1,
	});
	assert.equal(decodeTestEvent("not JSON"), undefined);
	assert.equal(decodeTestEvent('{"type":"unknown"}'), undefined);
});

test("converts assertion locations after multibyte and supplementary characters to UTF-16", async () => {
	const root = path.join(__dirname, "fixtures", "go-debug");
	const sourceRoot = path.join(root, "src");
	const file = path.join(sourceRoot, "first_test.trb");
	const sources = new Map();
	for (const [name, column] of [["TypeRB", 25], ["TypeRB Native", 30]]) {
		const project = { root, sourceRoot, client: { initializeResult: { serverInfo: { name } } } };
		assert.deepEqual(await testFailureLocation(project, { file, line: 9, column }, sources), {
			file, line: 8, character: 25,
		});
	}
	assert.equal(sources.size, 1);
	assert.deepEqual(await testFailureLocation({ root, sourceRoot }, {
		file: "src/missing.trb", line: 4, column: 7,
	}, sources), { file: path.join(sourceRoot, "missing.trb"), line: 3, character: 6 });
	assert.equal(await testFailureLocation({ root, sourceRoot }, { file, line: 0 }, sources), undefined);
});
