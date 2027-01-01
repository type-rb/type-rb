local plugin_path = vim.fs.joinpath(vim.fn.getcwd(), "plugin", "typerb.lua")

local clients = {}
local format_calls = 0
local format_impl = function() end
local notifications = {}

local original_enable = vim.lsp.enable
local original_get_clients = vim.lsp.get_clients
local original_format = vim.lsp.buf.format
local original_notify = vim.notify

vim.lsp.enable = function() end
vim.lsp.get_clients = function()
	return clients
end
vim.lsp.buf.format = function(opts)
	format_calls = format_calls + 1
	return format_impl(opts)
end
vim.notify = function(message, level)
	table.insert(notifications, { message = message, level = level })
end

local function assert_equal(actual, expected, message)
	if actual ~= expected then
		error(string.format("%s: expected %s, got %s", message, vim.inspect(expected), vim.inspect(actual)))
	end
end

local function assert_true(value, message)
	assert_equal(value, true, message)
end

local function assert_false(value, message)
	assert_equal(value, false, message)
end

local function client(name, supports_formatting)
	return {
		name = name,
		supports_method = function(_, method, bufnr)
			assert_equal(method, "textDocument/formatting", "formatting capability method")
			assert_true(type(bufnr) == "number", "formatting capability buffer")
			return supports_formatting
		end,
	}
end

local buffer = vim.api.nvim_create_buf(false, true)
vim.api.nvim_buf_set_name(buffer, vim.fn.tempname() .. ".trb")

local function load_plugin(format_on_save)
	pcall(vim.api.nvim_del_augroup_by_name, "TypeRBNvim")
	vim.g.loaded_typerb_nvim = nil
	vim.g.typerb_auto_start = false
	vim.g.typerb_format_on_save = format_on_save
	dofile(plugin_path)
end

local function run_write_pre()
	vim.api.nvim_exec_autocmds("BufWritePre", { buffer = buffer })
end

local function reset()
	clients = {}
	format_calls = 0
	format_impl = function() end
	notifications = {}
end

reset()
clients = { client("typerb", true), client("lua_ls", true) }
format_impl = function(opts)
	assert_equal(opts.bufnr, buffer, "format buffer")
	assert_false(opts.async, "synchronous format")
	assert_equal(opts.timeout_ms, 2000, "format timeout")
	assert_true(opts.filter(clients[1]), "TypeRB client filter")
	assert_false(opts.filter(clients[2]), "non-TypeRB client filter")
end
load_plugin(nil)
run_write_pre()
assert_equal(format_calls, 1, "formatting is enabled by default")

for _, disabled in ipairs({ false, 0 }) do
	reset()
	clients = { client("typerb", true) }
	load_plugin(disabled)
	run_write_pre()
	assert_equal(format_calls, 0, "explicit format-on-save opt-out")
end

reset()
clients = { client("lua_ls", true), client("typerb", false) }
load_plugin(nil)
run_write_pre()
assert_equal(format_calls, 0, "formatting requires a capable TypeRB client")

reset()
clients = { client("typerb-standalone", true) }
format_impl = function()
	error("formatter failed")
end
load_plugin(nil)
local ok, err = pcall(run_write_pre)
assert_true(ok, "formatting failure must not abort the write: " .. tostring(err))
assert_equal(format_calls, 1, "standalone TypeRB formatting attempt")
assert_equal(#notifications, 1, "formatting failure warning")
assert_true(notifications[1].message:find("formatter failed", 1, true) ~= nil, "formatting failure message")
assert_equal(notifications[1].level, vim.log.levels.WARN, "formatting failure level")

-- The terminal must start only on request and preserve the edited buffer.
vim.lsp.enable = original_enable
vim.lsp.get_clients = original_get_clients
vim.lsp.buf.format = original_format
local original_jobstart, original_executable = vim.fn.jobstart, vim.fn.executable
local project = vim.fn.tempname() .. " project"
vim.fn.mkdir(project, "p")
project = assert(vim.uv.fs_realpath(project))
local config = vim.fs.joinpath(project, "trbconfig.jsonc")
local src = vim.fs.joinpath(project, "src")
vim.fn.mkdir(src, "p")
local edited = vim.api.nvim_create_buf(true, false)
vim.api.nvim_buf_set_name(edited, vim.fs.joinpath(src, "editor.trb"))
vim.api.nvim_set_current_buf(edited)
vim.api.nvim_buf_set_lines(edited, 0, -1, false, { "unsaved" })
local command, opts
vim.fn.executable = function(path)
	return path == "missing" and 0 or 1
end
vim.fn.jobstart = function(argv, options)
	command, opts = argv, options
	return 1
end
local function expect_repl(expected, cwd)
	command, opts = nil, nil
	vim.cmd("TypeRBRepl")
	assert_equal(command[1], expected, "REPL executable")
	assert_equal(command[2], "repl", "REPL subcommand")
	assert_true(opts.term, "REPL uses a terminal")
	assert_equal(opts.cwd, cwd, "REPL working directory")
	if cwd == project then
		assert_equal(command[3], "--config", "explicit configuration")
		assert_equal(command[4], config, "configuration is one argument")
	else
		assert_equal(#command, 2, "standalone arguments")
	end
	vim.cmd.close()
	assert_equal(vim.api.nvim_get_current_buf(), edited, "restore edited buffer")
	assert_true(vim.bo[edited].modified, "keep unsaved edits")
end
expect_repl("trb", src)
for _, mode in ipairs({ "trb", "go", "typescript", "ruby" }) do
	vim.fn.writefile({
		'{ /* "mode": "wrong" */ "url": "https://example.com",',
		'  "mode": "' .. mode .. '" // project mode',
		"}",
	}, config)
	expect_repl(mode == "trb" and "trb" or "trbg", project)
end
vim.g.typerb_server_path = "/local build/trb"
expect_repl(vim.g.typerb_server_path, project)
vim.g.typerb_repl_path = "/local build/trbg"
expect_repl(vim.g.typerb_repl_path, project)
vim.g.typerb_repl_path = "missing"
command = nil
vim.cmd("TypeRBRepl")
assert_equal(command, nil, "do not launch a missing executable")
assert_equal(vim.api.nvim_get_current_buf(), edited, "do not open an empty split")
vim.g.typerb_server_path, vim.g.typerb_repl_path = nil, nil
vim.fn.jobstart, vim.fn.executable = original_jobstart, original_executable
vim.api.nvim_buf_delete(edited, { force = true })
vim.fn.delete(project, "rf")

-- Exercise the real indent expression independently of an LSP.
vim.opt.runtimepath:prepend(vim.fn.getcwd())
vim.cmd("enew")
vim.bo.shiftwidth = 2
vim.bo.expandtab = true
vim.cmd("runtime indent/trb.lua")
local expected = {
	"def greet(",
	"    name: String,",
	"    ready: Boolean,",
	"  ): String",
	"  return name if ready",
	"  return name.upcase()",
	"end",
	"def display(ready: Boolean)",
	"  return if ready",
	'  puts(")]}") # (',
	"  puts(greet(",
	'      "Ada",',
	"      ready,",
	"    ))",
	"  puts(",
	'    "done")',
	"end",
	"def main()",
	"  names := [",
	'    "Ada",',
	'    "Grace",',
	"  ]",
	"  names.each do |name| # visit",
	"    if name.empty?()",
	"      next",
	"    elsif name == \"# do\"",
	"      puts(name)",
	"    else",
	"      # end",
	"      puts(name.upcase())",
	"    end",
	"  end",
	"  next if done",
	"  value := if ready",
	"    1",
	"  else",
	"    2",
	"  end",
	"  mut result: Integer := if done",
	"    3",
	"  else",
	"    4",
	"  end",
	"  callback := fn(value: Integer): Integer",
	"    return value if ready",
	"    return 0",
	"  end",
	"  return case state",
	"  when State::Ready",
	"    puts(\"ready\") # do",
	"  else",
	"    puts(\"later\")",
	"  end",
	"end",
}
local input = vim.tbl_map(vim.trim, expected)
vim.api.nvim_buf_set_lines(0, 0, -1, false, input)
vim.cmd("silent normal! gg=G")
assert_true(vim.deep_equal(vim.api.nvim_buf_get_lines(0, 0, -1, false), expected), "indent TypeRB blocks")
vim.api.nvim_buf_set_lines(0, 0, -1, false, { "" })
local keys = 'idef main()<CR>if true<CR>puts("yes")<CR>else<CR>puts("no")<CR>end<CR>end<Esc>'
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(keys, true, false, true), "nx", false)
assert_true(vim.deep_equal(vim.api.nvim_buf_get_lines(0, 0, -1, false), {
	"def main()", "  if true", '    puts("yes")', "  else", '    puts("no")', "  end", "end",
}), "autoindent during insertion")
vim.api.nvim_buf_set_lines(0, 0, -1, false, { "" })
local multiline = 'idef show(<CR>name: String,<CR>)<CR>return if name.empty?()<CR>puts(name)<CR>end<Esc>'
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(multiline, true, false, true), "nx", false)
assert_true(vim.deep_equal(vim.api.nvim_buf_get_lines(0, 0, -1, false), {
	"def show(", "    name: String,", "  )", "  return if name.empty?()", "  puts(name)", "end",
}), "multiline declaration and a guarded return")
vim.cmd(vim.b.undo_indent)
assert_equal(vim.bo.indentexpr, "", "indent cleanup")
vim.api.nvim_buf_delete(0, { force = true })

vim.notify = original_notify

print("Neovim plugin tests passed")
