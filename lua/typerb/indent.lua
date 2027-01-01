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
	-- A bare "return if condition" guards a transfer and needs no end.
	local returning = head:match("^%s*return%s+(.+)")
	local rhs = returning
		or head:match("^%s*[%w_@]+%s*:?=%s*(.+)")
		or head:match("^%s*mut%s+[%w_]+%s*:?=%s*(.+)")
		or head:match("^%s*[%w_@%s]+:%s*[^=]-:=%s*(.+)")
	local first = word(rhs or "")
	return (not returning and first == "if") or first == "case" or open[word(text)] or head:match("%sdo%s*$") or head:match("%scatch%s*$")
		or (rhs and rhs:match("^fn%s*%("))
end

local function closing(text)
	return text:match("^%s*[%)%]%}]") and 1 or 0
end

local function get(line)
	local prev = vim.fn.prevnonblank(line - 1)
	if prev == 0 then
		return 0
	end
	local depth = vim.fn.indent(prev)
	local width = vim.fn.shiftwidth()
	local previous = code:match(vim.fn.getline(prev))
	-- A definition and the start of its parameter list can share a line.
	-- The formatter outdents the first leading closer on its own line.
	-- Include every additional closer when calculating the next line.
	local _, opened = previous:gsub("[%(%[%{]", "")
	local _, closed = previous:gsub("[%)%]%}]", "")
	depth = depth + width * (opened - closed + closing(previous))
	if opens(previous) then
		depth = depth + width
	end
	local current = vim.fn.getline(line)
	if close[word(current)] then
		depth = depth - width
	end
	return math.max(0, depth - width * closing(current))
end

return { get = get }
