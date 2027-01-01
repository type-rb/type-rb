-- Keep editing local. Formatting on save is handled by the language server.
local P, Cs = vim.lpeg.P, vim.lpeg.Cs
local function quoted(delimiter)
	return P(delimiter) * (P("\\") * P(1) + (P(1) - P(delimiter))) ^ 0 * P(delimiter) / "x"
end
local code = Cs((quoted('"') + quoted("'") + quoted("`") + (P("#") * P(1) ^ 0) / "" + P(1)) ^ 0)
local open = {
	["def"] = true, class = true, record = true, module = true, enum = true, interface = true,
	["if"] = true, ["while"] = true, case = true, when = true, ["else"] = true, elsif = true,
}
local close = { ["end"] = true, ["else"] = true, elsif = true, when = true }

local function word(text)
	return text:match("^%s*([%w_]+)")
end

local function opens(text)
	if text:match("%f[%w_]end%s*$") then
		return false
	end
	local head = text:gsub("%s*|[^|]*|%s*$", "")
	-- A branch expression can start on the right of a binding or return.
	local rhs = head:match("^%s*return%s+(.+)")
		or head:match("^%s*[%w_@]+%s*:?=%s*(.+)")
		or head:match("^%s*mut%s+[%w_]+%s*:?=%s*(.+)")
		or head:match("^%s*[%w_@%s]+:%s*[^=]-:=%s*(.+)")
	local first = word(rhs or "")
	return first == "if" or first == "case" or open[word(text)] or head:match("%sdo%s*$") or head:match("%scatch%s*$")
		or (rhs and rhs:match("^fn%s*%(")) or head:match("[%(%[%{]%s*$")
end

local function get(line)
	local prev = vim.fn.prevnonblank(line - 1)
	if prev == 0 then
		return 0
	end
	local depth = vim.fn.indent(prev)
	local width = vim.fn.shiftwidth()
	if opens(code:match(vim.fn.getline(prev))) then
		depth = depth + width
	end
	local current = vim.fn.getline(line)
	if close[word(current)] or current:match("^%s*[%)%]%}]") then
		depth = depth - width
	end
	return math.max(0, depth)
end

return { get = get }
