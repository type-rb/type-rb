if vim.g.loaded_typerb_nvim then
	return
end
vim.g.loaded_typerb_nvim = true

local auto_start = vim.g.typerb_auto_start
if auto_start ~= false and auto_start ~= 0 then
	vim.lsp.enable("typerb")
end

local function is_typerb(client)
	return client.name == "typerb" or client.name == "typerb-standalone"
end

local function project_repl(config)
	-- Ignore comments outside quoted strings. The compiler validates the
	-- project itself, including whether the requested mode is supported.
	local P, S, Cs = vim.lpeg.P, vim.lpeg.S, vim.lpeg.Cs
	local quoted = P('"') * (P("\\") * P(1) + (P(1) - S('"\r\n\\'))) ^ 0 * P('"')
	local line = P("//") * (P(1) - S("\r\n")) ^ 0
	local block = P("/*") * (P(1) - P("*/")) ^ 0 * P("*/")
	local clean = Cs((quoted + (line + block) / " " + P(1)) ^ 0)
	local source = table.concat(vim.fn.readfile(config), "\n")
	local ok, value = pcall(vim.json.decode, clean:match(source))
	if ok and type(value) == "table" and vim.tbl_contains({ "go", "ruby", "typescript" }, value.mode) then
		return "trbg"
	end
	return "trb"
end

vim.api.nvim_create_user_command("TypeRBRepl", function()
	local filename = vim.api.nvim_buf_get_name(0)
	local dir = filename ~= "" and vim.fs.dirname(filename) or vim.fn.getcwd()
	local root = vim.fs.root(dir, { "trbconfig.jsonc" })
	local config = root and vim.fs.joinpath(root, "trbconfig.jsonc")
	local executable = vim.g.typerb_repl_path or vim.g.typerb_server_path or (config and project_repl(config)) or "trb"
	if vim.fn.executable(executable) ~= 1 then
		vim.notify("TypeRB REPL could not find " .. executable .. ". Set vim.g.typerb_repl_path.", vim.log.levels.ERROR)
		return
	end
	local args = { executable, "repl" }
	if config then
		vim.list_extend(args, { "--config", config })
	end
	vim.cmd("botright 12new")
	local ok, job = pcall(vim.fn.jobstart, args, { term = true, cwd = root or dir })
	if not ok or job <= 0 then
		vim.cmd.close()
		vim.notify("TypeRB REPL failed to start " .. executable, vim.log.levels.ERROR)
		return
	end
	vim.cmd.startinsert()
end, { desc = "Start a TypeRB REPL in the current project" })

local group = vim.api.nvim_create_augroup("TypeRBNvim", { clear = true })
vim.api.nvim_create_autocmd("BufWritePre", {
	group = group,
	pattern = "*.trb",
	desc = "Format TypeRB before saving",
	callback = function(args)
		local format_on_save = vim.g.typerb_format_on_save
		if format_on_save == false or format_on_save == 0 then
			return
		end

		local available = false
		for _, client in ipairs(vim.lsp.get_clients({ bufnr = args.buf })) do
			if is_typerb(client) and client:supports_method("textDocument/formatting", args.buf) then
				available = true
				break
			end
		end
		if not available then
			return
		end

		local ok, err = pcall(vim.lsp.buf.format, {
			bufnr = args.buf,
			async = false,
			timeout_ms = 2000,
			filter = is_typerb,
		})
		if not ok then
			pcall(vim.notify, "TypeRB format on save failed: " .. tostring(err), vim.log.levels.WARN)
		end
	end,
})
