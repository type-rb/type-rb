-- Each file keeps its own feature provider. Share only document snapshots
-- with importers, without attaching additional clients to the buffer.
local api = vim.api
local entries = {}
local published = {}
local diagnostics = "textDocument/publishDiagnostics"

local function publish(path)
	-- An open file owns its diagnostics, including an empty result. Otherwise
	-- prefer the first importer, regardless of the order replies arrive in.
	local owner
	for id, entry in pairs(entries) do
		if entry.path == path then
			owner = entry
			break
		end
		if entry.diagnostics[path] and (not entry.files or entry.files[path])
			and (not owner or id < owner.client.id) then
			owner = entry
		end
	end
	local packet = owner and owner.diagnostics[path]
	local previous = published[path]
	if previous == packet then
		return
	end
	if previous and (not packet or previous.ctx.client_id ~= packet.ctx.client_id) then
		local buf = vim.fn.bufnr(path)
		if buf > 0 then
			vim.diagnostic.reset(vim.lsp.diagnostic.get_namespace(previous.ctx.client_id, false), buf)
		end
	end
	published[path] = packet
	if packet then
		vim.lsp.handlers[diagnostics](nil, packet.params, packet.ctx, packet.config)
	end
end

local function snapshot(buf)
	local ending = ({ dos = "\r\n", mac = "\r" })[vim.bo[buf].fileformat] or "\n"
	local text = table.concat(api.nvim_buf_get_lines(buf, 0, -1, true), ending)
	return vim.bo[buf].eol and text .. ending or text
end

local function eligible(entry, source)
	if not api.nvim_buf_is_loaded(source.buf) or vim.bo[source.buf].filetype ~= "trb" then
		return false
	end
	local relative = vim.fs.relpath(entry.client.root_dir, source.path)
	if not relative then
		return false
	end
	for part in relative:gmatch("[^/]+") do
		if part == ".trb" or part == ".git" or part == "node_modules" then
			return false
		end
	end
	-- A new import cannot appear in the server's file list until it sees
	-- the contents of the file that has never been saved.
	return entry.files[source.path] or not vim.uv.fs_stat(source.path)
end

local function sync(entry, source, event)
	if entry == source or not entry.files or entry.client:is_stopped() then
		return
	end
	local client, path = entry.client, source.path
	local sent = entry.sent[path]
	local uri = vim.uri_from_fname(path)
	-- Give Neovim the source buffer. Otherwise it can treat a forwarded
	-- close as the current caller closing and clear its hints.
	if event == "textDocument/didClose" or not eligible(entry, source) then
		if sent then
			entry.sent[path] = nil
			entry.diagnostics[path] = nil
			client:notify("textDocument/didClose", { textDocument = { uri = uri } }, source.buf)
		end
		return
	end
	local version = vim.lsp.util.buf_versions[source.buf] or api.nvim_buf_get_changedtick(source.buf)
	if not sent then
		if client:notify("textDocument/didOpen", {
			textDocument = { uri = uri, version = version, languageId = "trb", text = snapshot(source.buf) },
		}, source.buf) then
			entry.sent[path] = version
		end
	elseif sent ~= version then
		if client:notify("textDocument/didChange", {
			textDocument = { uri = uri, version = version },
			contentChanges = { { text = snapshot(source.buf) } },
		}, source.buf) then
			entry.sent[path] = version
		end
	end
	if event == "textDocument/didSave" and entry.sent[path] then
		client:notify(event, { textDocument = { uri = uri }, text = snapshot(source.buf) }, source.buf)
	end
end

local function update(entry, paths)
	if type(paths) ~= "table" then
		return
	end
	local previous = entry.files or entry.diagnostics
	entry.files = {}
	for _, path in ipairs(paths) do
		if type(path) == "string" then
			entry.files[vim.fs.normalize(path)] = true
		end
	end
	for _, source in pairs(entries) do
		sync(entry, source)
	end
	for path in pairs(previous) do
		if not entry.files[path] then
			entry.diagnostics[path] = nil
			publish(path)
		end
	end
	for path in pairs(entry.files) do
		publish(path)
	end
end

local handlers = {
	[diagnostics] = function(err, params, ctx, config)
		local entry = entries[ctx.client_id]
		if not entry or err or not params then
			return
		end
		local path = vim.fs.normalize(vim.uri_to_fname(params.uri))
		entry.diagnostics[path] = #params.diagnostics > 0 and { params = params, ctx = ctx, config = config } or nil
		publish(path)
	end,
	["typerb/fileRootFilesChanged"] = function(err, params, ctx)
		local entry = entries[ctx.client_id]
		if entry and not err and params then
			update(entry, params.files)
		end
	end,
}

local start
local function attach(client, buf)
	local path = vim.fs.normalize(api.nvim_buf_get_name(buf))
	if path ~= client.config.cmd[3] then
		-- :lsp restart can reuse a neighbor by name and root directory.
		-- Leave its entry intact and reopen this buffer with path matching.
		vim.schedule(function()
			if not api.nvim_buf_is_loaded(buf) or not vim.lsp.buf_is_attached(buf, client.id) then
				return
			end
			vim.lsp.buf_detach_client(buf, client.id)
			if vim.fs.normalize(api.nvim_buf_get_name(buf)) == path and vim.lsp.is_enabled("typerb") then
				start(buf, path)
			end
		end)
		return
	end
	local entry = entries[client.id] or { path = path, client = client, sent = {}, diagnostics = {} }
	entry.buf = buf
	entries[client.id] = entry
	publish(path)
	local initial = entry.files
	client:request("typerb/fileRootFiles", vim.empty_dict(), function(err, files)
		-- A change notification can overtake the initial reply.
		if entries[client.id] == entry and entry.files == initial and not err then
			update(entry, files)
		end
	end, buf)
end

local function detach(id)
	local entry = entries[id]
	if not entry then
		return
	end
	entries[id] = nil
	for _, importer in pairs(entries) do
		sync(importer, entry, "textDocument/didClose")
	end
	publish(entry.path)
	for path in pairs(entry.diagnostics) do
		publish(path)
	end
end

-- In Neovim 0.12 LspNotify uses the current buffer, which can differ
-- from the edited document after switching windows or applying an edit.
local function refresh_background_hints(args)
	local data = args.data
	if data.method ~= "textDocument/didChange" and data.method ~= "textDocument/didOpen" then
		return
	end
	local client = vim.lsp.get_client_by_id(data.client_id)
	if not client or (client.name ~= "typerb" and client.name ~= "typerb-standalone") then
		return
	end
	local doc = data.params.textDocument
	local buf = vim.fn.bufnr(vim.uri_to_fname(doc.uri))
	if buf == args.buf or not client.attached_buffers[buf] or not api.nvim_buf_is_loaded(buf)
		or not vim.lsp.inlay_hint.is_enabled({ bufnr = buf }) or not client:supports_method("textDocument/inlayHint", buf) then
		return
	end
	client:request("textDocument/inlayHint", {
		textDocument = { uri = doc.uri },
		range = { start = { line = 0, character = 0 }, ["end"] = { line = api.nvim_buf_line_count(buf), character = 0 } },
	}, nil, buf)
end

local group = api.nvim_create_augroup("TypeRBStandalone", { clear = true })
if vim.fn.has("nvim-0.13") == 0 then
	api.nvim_create_autocmd("LspNotify", { group = group, callback = refresh_background_hints })
end
-- :edit! closes and reopens a document with a fresh version sequence.
local document_events = {
	["textDocument/didOpen"] = true,
	["textDocument/didChange"] = true,
	["textDocument/didSave"] = true,
	["textDocument/didClose"] = true,
}
api.nvim_create_autocmd("LspNotify", {
	group = group,
	callback = function(args)
		local data = args.data
		local entry = entries[data.client_id]
		if not entry or not document_events[data.method] then
			return
		end
		-- Forwarded notifications also generate LspNotify.
		if vim.fs.normalize(vim.uri_to_fname(data.params.textDocument.uri)) ~= entry.path then
			return
		end
		for _, importer in pairs(entries) do
			sync(importer, entry, data.method)
		end
	end,
})
api.nvim_create_autocmd("LspDetach", {
	group = group,
	callback = function(args)
		local id = args.data.client_id
		-- A buffer can be wiped before the server is initialized and attach runs.
		local client = vim.lsp.get_client_by_id(id)
		if not client or client.config.on_attach ~= attach then
			return
		end
		vim.schedule(function()
			if next(client.attached_buffers) == nil then
				detach(id)
				if not client:is_stopped() then
					client:stop(client.exit_timeout)
				end
			end
		end)
	end,
})

start = function(bufnr, filename)
	local root_dir = vim.fs.dirname(filename)
	return vim.lsp.start({
		name = "typerb-standalone",
		cmd = { vim.g.typerb_server_path or "trb", "lsp", filename },
		cmd_cwd = root_dir,
		root_dir = root_dir,
		handlers = handlers,
		on_attach = attach,
		on_exit = function(_, _, id)
			vim.schedule(function() detach(id) end)
		end,
	}, {
		bufnr = bufnr,
		reuse_client = function(client, config)
			return client.name == config.name
				and not client:is_stopped()
				and vim.deep_equal(client.config.cmd, config.cmd)
		end,
	})
end

-- Neovim keeps the buffer when :saveas changes its name. Close the old
-- document while its URI is still available, then resolve the new entry.
local function setup(buf)
	local id
	local function activate(renamed)
		if not vim.lsp.is_enabled("typerb") or vim.bo[buf].filetype ~= "trb" or vim.bo[buf].buftype ~= "" then
			return
		end
		local path = vim.fs.normalize(api.nvim_buf_get_name(buf))
		if path == "" or (renamed and not path:match("%.trb$")) then
			return
		end
		local project = vim.fs.root(path, { "trbconfig.jsonc" })
		if not project then
			id = start(buf, path)
		elseif renamed then
			-- The normal FileType activation already handles initial project opens.
			local config = vim.tbl_extend("force", vim.lsp.config.typerb, { root_dir = project })
			id = vim.lsp.start(config, { bufnr = buf })
		end
	end

	api.nvim_clear_autocmds({ group = group, buffer = buf })
	api.nvim_create_autocmd("BufFilePre", {
		group = group,
		buffer = buf,
		callback = function()
			if id and vim.lsp.buf_is_attached(buf, id) then
				vim.lsp.buf_detach_client(buf, id)
			end
			id = nil
			-- Restarting replaces the client id returned by start().
			for _, client in ipairs(vim.lsp.get_clients({ bufnr = buf })) do
				if client.name == "typerb" or client.config.on_attach == attach then
					vim.lsp.buf_detach_client(buf, client.id)
				end
			end
		end,
	})
	api.nvim_create_autocmd("BufFilePost", {
		group = group,
		buffer = buf,
		callback = function() activate(true) end,
	})
	activate(false)
end

return { setup = setup }
