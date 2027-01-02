-- Run from the repository root with an isolated Neovim profile and a built server.
local root = vim.fn.tempname() .. " 95%+ editor"
local repository = vim.fn.getcwd()
local executable = arg[1]
if executable then
	vim.g.typerb_server_path = vim.fn.fnamemodify(executable, ":p")
end
vim.opt.runtimepath:prepend(repository)
vim.cmd("filetype plugin on")
vim.cmd("runtime plugin/typerb.lua")
for name, expected in pairs({
	["trbconfig.jsonc"] = "jsonc",
	["trbpackage.jsonc"] = "jsonc",
	["trb.lock"] = "json",
}) do
	assert(vim.filetype.match({ filename = name }) == expected, name .. " should open as " .. expected)
end
assert(vim.lsp.is_enabled("typerb"), "TypeRB must start without manual LSP configuration")

local function attached(buf, name)
	local client
	assert(vim.wait(10000, function()
		client = vim.lsp.get_clients({ bufnr = buf, name = name })[1]
		return client and client.initialized
	end, 25), "No initialized " .. name .. " client")
	assert(#vim.lsp.get_clients({ bufnr = buf }) == 1, "unexpected second language server")
	assert(client:supports_method("textDocument/completion", buf))
	assert(client:supports_method("textDocument/formatting", buf))
	return client
end

local function check_terminal(buf, file)
	vim.env.TRBN_HISTORY = vim.fs.joinpath(root, "history.json")
	vim.cmd("TypeRBRepl")
	local term = vim.api.nvim_get_current_buf()
	assert(vim.bo[term].buftype == "terminal")
	local job = vim.bo[term].channel
	local function output()
		return table.concat(vim.api.nvim_buf_get_lines(term, 0, -1, false), "\n")
	end
	local function expect(text)
		assert(vim.wait(10000, function()
			return output():find(text, 1, true) ~= nil
		end, 25), output())
	end
	expect("> ")
	vim.api.nvim_chan_send(job, 'name := "Ada"\r')
	expect('"Ada" : String')
	vim.api.nvim_chan_send(job, "name.upc\t\r")
	expect('"ADA" : String')
	vim.api.nvim_chan_send(job, ":quit\r")
	assert(vim.fn.jobwait({ job }, 5000)[1] == 0, "REPL did not exit normally")
	vim.api.nvim_buf_delete(term, { force = true })
	assert(vim.api.nvim_get_current_buf() == buf and vim.bo[buf].modified, "lost pending edits")
	assert(#vim.fn.readfile(file) == 2, "opening the REPL saved the file")
end

-- Drive the built-in menu. Applying textEdit directly skips the handling
-- of text after the cursor when an item is accepted in Insert mode.
local function check_completion_range(buf)
	local saved = vim.o.completeopt
	vim.o.completeopt = "menuone,noselect"
	local function complete(prefix, suffix, expected, cancel)
		local original = prefix .. suffix
		vim.api.nvim_buf_set_lines(buf, 2, 3, false, { original })
		vim.api.nvim_win_set_cursor(0, { 3, #prefix })
		local shown = false
		local menu = vim.api.nvim_create_autocmd("CompleteChanged", {
			buffer = buf,
			callback = function()
				if not shown and vim.fn.pumvisible() == 1 then
					shown = true
					local keys = cancel and "<C-n><C-e><Esc>" or "<C-n><C-y><Esc>"
					vim.api.nvim_feedkeys(vim.keycode(keys), "n", false)
				end
			end,
		})
		local timeout = vim.defer_fn(function()
			vim.api.nvim_feedkeys(vim.keycode("<Esc>"), "n", false)
		end, 5000)
		vim.api.nvim_feedkeys(vim.keycode("i<C-g>u<C-x><C-o>"), "nx!", false)
		if not timeout:is_closing() then
			timeout:close()
		end
		vim.api.nvim_del_autocmd(menu)
		assert(shown, "no completion menu for " .. original)
		local line = vim.api.nvim_get_current_line()
		assert(line == expected, original .. " became " .. line)
		if original ~= expected then
			vim.cmd("silent undo")
			assert(vim.api.nvim_get_current_line() == original, "completion should be one undo step")
		end
	end
	complete("puts(name.upc", "ase())", "puts(name.upcase())")
	complete("puts(name.upc", "xx())", "puts(name.upcxx())", true)
	complete('puts("📚 #{name.upc', 'xx()}")', 'puts("📚 #{name.upcase()}")')
	complete("puts(name.upc", "xx)", "puts(name.upcase())")
	-- A second handler may already have replaced the suffix. Leave the
	-- following parentheses intact even if the cursor did not move.
	local replaced = false
	local other = vim.api.nvim_create_autocmd("CompleteDonePre", {
		buffer = buf,
		callback = function()
			if vim.v.completed_item.word == "upcase" then
				local col = vim.api.nvim_win_get_cursor(0)[2]
				vim.api.nvim_buf_set_text(buf, 2, col, 2, col + 2, {})
				replaced = true
			end
		end,
	})
	complete("puts(name.upc", "xx())", "puts(name.upcase())")
	vim.api.nvim_del_autocmd(other)
	assert(replaced, "the second handler did not run")
	vim.api.nvim_buf_set_lines(buf, 2, 3, false, { "puts(name.upcase())" })
	vim.o.completeopt = saved
end

local function check_incomplete_navigation(buf, client)
	vim.api.nvim_buf_set_lines(buf, 3, 3, false, { "name." })
	local params = {
		textDocument = { uri = vim.uri_from_bufnr(buf) },
		position = { line = 3, character = 1 },
	}
	local reply, err = client:request_sync("textDocument/definition", params, 10000, buf)
	assert(reply and not reply.err, vim.inspect(err or reply))
	local target = reply.result
	assert(target and target.uri == params.textDocument.uri, vim.inspect(reply))
	assert(target.range.start.line == 1 and target.range.start.character == 0, vim.inspect(target))
	reply, err = client:request_sync("textDocument/documentHighlight", params, 10000, buf)
	assert(reply and not reply.err and #reply.result == 3, vim.inspect(err or reply))
	assert(vim.api.nvim_buf_get_lines(buf, 3, 4, false)[1] == "name.")
	vim.api.nvim_buf_set_lines(buf, 3, 4, false, {})
end

local function check_import_completion(buf, client)
	local saved = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
	local prefix = "puts(Date.new(2025, 1, 2).ye"
	vim.api.nvim_buf_set_lines(buf, 3, 3, false, { prefix .. ")" })
	local response, err = client:request_sync("textDocument/completion", {
		textDocument = { uri = vim.uri_from_bufnr(buf) },
		position = { line = 3, character = #prefix },
	}, 10000, buf)
	assert(response and not response.err, vim.inspect(err or response))
	local edits
	for _, item in ipairs(response.result.items or response.result) do
		if item.label == "year" then
			assert(#item.additionalTextEdits == 1, vim.inspect(item))
			edits = { item.textEdit, item.additionalTextEdits[1] }
		end
	end
	assert(edits, vim.inspect(response))
	vim.lsp.util.apply_text_edits(edits, buf, client.offset_encoding)
	local lines = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
	assert(lines[1] == "import { Date } from trb/std/time", vim.inspect(lines))
	assert(lines[5] == "puts(Date.new(2025, 1, 2).year())", vim.inspect(lines))
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, saved)
end

local function check_import_action(buf, client)
	local previous = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, {
		"def display(out: Process::Output)", "\tputs(out.stdout)", "end", "", "def main()", "end",
	})
	assert(vim.wait(10000, function()
		for _, diagnostic in ipairs(vim.diagnostic.get(buf)) do
			if diagnostic.message:find("Process::Output", 1, true) then
				return true
			end
		end
	end), "missing diagnostic for Process::Output")
	local cursor = { line = 0, character = #"def display(out: Process::Out" }
	local response, err = client:request_sync("textDocument/codeAction", {
		textDocument = { uri = vim.uri_from_bufnr(buf) },
		range = { start = cursor, ["end"] = cursor },
		context = { only = { "quickfix" }, diagnostics = {} },
	}, 10000, buf)
	assert(response and not response.err, vim.inspect(err or response))
	local action = response.result[1]
	assert(action and action.title == "Add import for Process", vim.inspect(response))
	vim.lsp.util.apply_workspace_edit(action.edit, client.offset_encoding)
	assert(vim.api.nvim_buf_get_lines(buf, 0, 1, false)[1] == "import trb/std/process")
	assert(vim.wait(10000, function() return #vim.diagnostic.get(buf) == 0 end), "import did not clear diagnostics")
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, previous)
end

local function check_inlay_hints(buf, client)
	assert(client:supports_method("textDocument/inlayHint", buf))
	local filter = { bufnr = buf }
	local original = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
	vim.lsp.inlay_hint.enable(true, filter)
	local function expect(label)
		assert(vim.wait(10000, function()
			for _, item in ipairs(vim.lsp.inlay_hint.get(filter)) do
				local hint = item.inlay_hint
				if item.client_id == client.id and hint.position.line == 1 and hint.position.character == 4
					and hint.kind == 1 and hint.label == label then
					return true
				end
			end
		end, 25), "missing inlay hint " .. label)
	end
	expect(": String")
	assert(vim.deep_equal(vim.api.nvim_buf_get_lines(buf, 0, -1, false), original))
	vim.api.nvim_buf_set_lines(buf, 1, 3, false, { "name := 1", "puts(name)" })
	expect(": Integer")
	-- An edit can affect another split while the current buffer has no hints.
	vim.cmd("new")
	vim.api.nvim_buf_set_lines(buf, 1, 2, false, { 'name := "Lin"' })
	expect(": String")
	vim.cmd("bwipeout!")
	assert(vim.api.nvim_get_current_buf() == buf)
	vim.lsp.inlay_hint.enable(false, filter)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, original)
end

local function check_implementation(buf, client)
	assert(client:supports_method("textDocument/implementation", buf))
	assert(client:supports_method("textDocument/typeDefinition", buf))
	local saved = vim.api.nvim_buf_get_lines(buf, 0, -1, false)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, {
		"interface Labeler", "\tlabel(input: String): String", "end", "",
		"class Plain implements Labeler", "\tdef label(input: String): String",
		"\t\treturn input", "\tend", "end", "",
		"def display(value: Labeler): String", '\treturn value.label("hello")', "end", "", "def main()", "end",
	})
	local uri = vim.uri_from_bufnr(buf)
	assert(vim.wait(10000, function()
		local reply, err = client:request_sync("textDocument/implementation", {
			textDocument = { uri = uri }, position = { line = 1, character = 3 },
		}, 5000, buf)
		assert(reply and not reply.err, vim.inspect(err or reply))
		local item = type(reply.result) == "table" and reply.result[1]
		return item and item.uri == uri and item.range.start.line == 5 and item.range.start.character == 5
	end, 100), "missing implementation in the unsaved buffer")
	local reply, err = client:request_sync("textDocument/typeDefinition", {
		textDocument = { uri = uri }, position = { line = 11, character = 10 },
	}, 5000, buf)
	assert(reply and not reply.err, vim.inspect(err or reply))
	local item = type(reply.result) == "table" and (reply.result[1] or reply.result)
	assert(item and (item.uri or item.targetUri) == uri, vim.inspect(reply))
	local range = item.range or item.targetSelectionRange
	assert(range.start.line == 0 and range.start.character == 10 and range["end"].character == 17,
		"expected the parameter type to point to Labeler")
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, saved)
end

local function exercise(configured)
	local project = vim.fs.joinpath(root, configured and "project" or "standalone")
	local dir = configured and vim.fs.joinpath(project, "src") or project
	vim.fn.mkdir(dir, "p")
	if configured then
		vim.fn.writefile({
			'{"name":"editor","mode":"trb","sourceDir":"src"}',
		}, vim.fs.joinpath(project, "trbconfig.jsonc"))
	end
	local file = vim.fs.joinpath(dir, "main.trb")
	vim.fn.writefile({ "def main()", "end" }, file)
	vim.cmd("edit " .. vim.fn.fnameescape(file))
	local buf = vim.api.nvim_get_current_buf()
	assert(vim.bo[buf].filetype == "trb")
	local client = attached(buf, configured and "typerb" or "typerb-standalone")
	local prefix = "puts(name.upc"
	vim.api.nvim_buf_set_lines(buf, 1, 1, false, { 'name := "Ada"', prefix .. ")" })
	local response, err = client:request_sync("textDocument/completion", {
		textDocument = { uri = vim.uri_from_bufnr(buf) },
		position = { line = 2, character = #prefix },
	}, 10000, buf)
	assert(response and not response.err, vim.inspect(err or response))
	local edit
	for _, item in ipairs(response.result.items or response.result) do
		if item.label == "upcase" then
			edit = item.textEdit
		end
	end
	assert(edit and edit.newText == "upcase()", vim.inspect(response))
	vim.lsp.util.apply_text_edits({ edit }, buf, client.offset_encoding)
	assert(vim.api.nvim_buf_get_lines(buf, 2, 3, false)[1] == "puts(name.upcase())")
	check_completion_range(buf)
	check_inlay_hints(buf, client)
	check_incomplete_navigation(buf, client)
	check_import_completion(buf, client)
	check_import_action(buf, client)
	check_implementation(buf, client)
	assert(#vim.fn.readfile(file) == 2, "completion wrote the file")
	if configured then
		check_terminal(buf, file)
	end
	vim.cmd("silent write")
	local lines = vim.fn.readfile(file)
	assert(lines[3]:match("^%s+puts%(name%.upcase%(%)%)$"), vim.inspect(lines))
	vim.cmd("bwipeout!")
	if not configured then
		assert(vim.wait(5000, function()
			return client:is_stopped()
		end), "standalone client did not stop")
	end
end

local function check_save_as()
	local project = vim.fs.joinpath(root, "renamed")
	vim.fn.mkdir(vim.fs.joinpath(project, "src"), "p")
	vim.fn.writefile({
		'{"name":"sample","mode":"go","sourceDir":"src","go":{"module":"example.com/sample"}}',
	}, vim.fs.joinpath(project, "trbconfig.jsonc"))
	local original = vim.fs.joinpath(root, "before.trb")
	local lines = { "def main()", '\tname := "Ada"', "\tputs(name)", "end" }
	vim.fn.writefile(lines, original)
	vim.cmd("edit " .. vim.fn.fnameescape(original))
	local buf = vim.api.nvim_get_current_buf()
	local client = attached(buf, "typerb-standalone")
	-- A restart uses Neovim's default client matching even for manually
	-- started clients. The entry must remain distinct from its neighbor.
	local neighbor = vim.fs.joinpath(root, "neighbor.trb")
	vim.fn.writefile({ "def main()", "\tn := 2", "\tputs(n)", "end" }, neighbor)
	vim.cmd("vsplit " .. vim.fn.fnameescape(neighbor))
	local other = vim.api.nvim_get_current_buf()
	local sibling = attached(other, "typerb-standalone")
	vim.cmd("wincmd p")
	assert(vim.api.nvim_get_current_buf() == buf)
	local old = client
	vim.cmd("lsp restart")
	assert(vim.wait(10000, function()
		local active = vim.lsp.get_clients({ bufnr = buf, name = "typerb-standalone" })
		return #active == 1 and active[1].id ~= old.id and active[1].id ~= sibling.id
			and active[1].config.cmd[3] == vim.api.nvim_buf_get_name(buf)
	end, 25), "restart reused the other standalone entry")
	client = attached(buf, "typerb-standalone")
	assert(attached(other, "typerb-standalone").id == sibling.id)
	local function save(path, name)
		local old = client
		vim.cmd("silent saveas " .. vim.fn.fnameescape(path))
		client = attached(buf, name)
		if old.name == "typerb-standalone" then
			assert(vim.wait(5000, function() return old:is_stopped() end), "old entry is still running")
		end
		local response, err = client:request_sync("textDocument/inlayHint", {
			textDocument = { uri = vim.uri_from_bufnr(buf) },
			range = { start = { line = 0, character = 0 }, ["end"] = { line = 4, character = 0 } },
		}, 10000, buf)
		assert(response and not response.err, vim.inspect(err or response))
		assert(response.result[1] and response.result[1].label == ": String", vim.inspect(response))
	end
	save(vim.fs.joinpath(root, "after.trb"), "typerb-standalone")
	assert(attached(other, "typerb-standalone").id == sibling.id)
	vim.api.nvim_buf_delete(other, { force = true })
	save(vim.fs.joinpath(project, "src", "main.trb"), "typerb")
	save(vim.fs.joinpath(root, "back.trb"), "typerb-standalone")
	assert(vim.deep_equal(vim.fn.readfile(original), lines))
	vim.cmd("bwipeout!")
end

local function check_immediate_close()
	local path = vim.fs.joinpath(root, "short.trb")
	vim.fn.writefile({ "def main()", "end" }, path)
	vim.cmd("edit " .. vim.fn.fnameescape(path))
	local client
	vim.api.nvim_create_autocmd("LspDetach", {
		buffer = 0,
		callback = function(args)
			client = vim.lsp.get_client_by_id(args.data.client_id)
		end,
	})
	vim.cmd("bwipeout!")
	assert(client and vim.wait(5000, function() return client:is_stopped() end), "left standalone server running")
end

local function check_imported_buffers()
	local dir = vim.fs.joinpath(root, "imports")
	vim.fn.mkdir(dir, "p")
	local helper = vim.fs.joinpath(dir, "price.trb")
	local invalid = { "def price(): Integer", '\treturn "Ada"', "end" }
	local integer = { "def price(): Integer", "\treturn 42", "end" }
	local string_price = { "def price(): String", '\treturn "Ada"', "end" }
	local caller = { 'import { price } from "./price.trb"', "", "def main()", "\tvalue := price()", "\tputs(value)", "end" }
	vim.fn.writefile(invalid, helper)

	local function open(path)
		vim.cmd("split " .. vim.fn.fnameescape(path))
		local buf = vim.api.nvim_get_current_buf()
		return buf, attached(buf, "typerb-standalone")
	end
	local function expect_hint(buf, label)
		assert(vim.wait(10000, function()
			for _, item in ipairs(vim.lsp.inlay_hint.get({ bufnr = buf })) do
				local hint = item.inlay_hint
				if hint.position.line == 3 and hint.label == label then
					return true
				end
			end
		end, 25), "missing updated hint " .. label)
	end
	local function expect_errors(count)
		assert(vim.wait(10000, function()
			local buf = vim.fn.bufnr(helper)
			return buf > 0 and #vim.diagnostic.get(buf) == count
		end, 25), "expected " .. count .. " diagnostics for price.trb")
	end

	local callers = {}
	for _, name in ipairs({ "first.trb", "second.trb" }) do
		local path = vim.fs.joinpath(dir, name)
		vim.fn.writefile(caller, path)
		local buf = open(path)
		vim.lsp.inlay_hint.enable(true, { bufnr = buf })
		expect_hint(buf, ": Integer")
		table.insert(callers, buf)
	end
	expect_errors(1)
	local buf, client = open(helper)
	expect_errors(1)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, integer)
	expect_errors(0)

	-- Closing a hidden helper with an unchanged return type does not
	-- refresh the caller. Its existing hints must stay on screen.
	vim.cmd("hide")
	local current = vim.api.nvim_get_current_buf()
	assert(current == callers[2])
	expect_hint(current, ": Integer")
	vim.api.nvim_buf_delete(buf, { force = true })
	assert(vim.wait(5000, function() return client:is_stopped() end))
	expect_errors(1)
	expect_hint(current, ": Integer")
	buf, client = open(helper)
	expect_errors(1)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, string_price)
	for _, other in ipairs(callers) do
		expect_hint(other, ": String")
		assert(#vim.lsp.get_clients({ bufnr = other }) == 1)
	end
	assert(#vim.lsp.get_clients({ bufnr = buf }) == 1)
	assert(vim.deep_equal(vim.fn.readfile(helper), invalid), "saved imported edits")

	-- Reload starts a fresh document version sequence even for the same path.
	vim.cmd("edit!")
	buf = vim.api.nvim_get_current_buf()
	client = attached(buf, "typerb-standalone")
	expect_hint(callers[1], ": Integer")
	expect_errors(1)
	vim.api.nvim_buf_set_lines(buf, 0, -1, false, string_price)
	expect_hint(callers[1], ": String")
	expect_errors(0)

	-- Discover a new file while the caller and both helpers are unsaved.
	local first = callers[1]
	vim.api.nvim_buf_set_lines(first, 0, 1, false, { 'import { price } from "./other.trb"' })
	local other = open(vim.fs.joinpath(dir, "other.trb"))
	vim.api.nvim_buf_set_lines(other, 0, -1, false, integer)
	expect_hint(first, ": Integer")
	expect_hint(callers[2], ": String")
	assert(vim.fn.filereadable(vim.api.nvim_buf_get_name(other)) == 0)
	vim.api.nvim_buf_set_lines(first, 0, 1, false, { caller[1] })
	expect_hint(first, ": String")
	vim.api.nvim_buf_delete(other, { force = true })

	-- Discarding the helper restores disk contents for both importers.
	vim.api.nvim_buf_delete(buf, { force = true })
	assert(vim.wait(5000, function() return client:is_stopped() end))
	for _, target in ipairs(callers) do
		expect_hint(target, ": Integer")
		expect_errors(1)
		vim.api.nvim_buf_delete(target, { force = true })
	end
	expect_errors(0)
end

local ok, err = xpcall(function()
	exercise(false)
	exercise(true)
	check_save_as()
	check_immediate_close()
	check_imported_buffers()
end, debug.traceback)
for _, client in ipairs(vim.lsp.get_clients()) do
	client:stop(true)
end
vim.fn.delete(root, "rf")
assert(ok, err)
print("Neovim standalone imports, project and standalone completion, inlay hints, type and implementation lookup, REPL and formatting passed")
