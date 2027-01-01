if vim.b.did_indent then
	return
end
vim.b.did_indent = true
vim.bo.indentexpr = "v:lua.require'typerb.indent'.get(v:lnum)"
vim.bo.indentkeys = "o,O,0),0],0},0=end,0=else,0=elsif,0=when,!^F"
vim.b.undo_indent = "setlocal indentexpr< indentkeys<"
