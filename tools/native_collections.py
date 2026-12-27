"""Rewrite emitted QBE so that every managed allocation collects first."""


def collect_at_allocations(il: str) -> str:
    # The compact cell entry defers to the general one, which then collects.
    for pacing, forced in (
            ('\tjnz %none, @ordinary, @account\n', '\tjnz 1, @ordinary, @account\n'),
            ('\tjnz %over, @collect, @account\n', '\tjnz 1, @collect, @account\n')):
        assert il.count(pacing) == 1, pacing
        il = il.replace(pacing, forced)
    return il


_ALLOCATES = ('call %', *('call $trbn_' + name for name in (
    'gc_cell(', 'gc_alloc(', 'array_new', 'array_push_', 'array_grow_paced(', 'array_copy(',
    'string_concat', 'hash_new(', 'hash_set', 'hash_delete(', 'hash_update(', 'hash_entries(',
    'integer_to_string(', 'puts_integer(')))


def collect_in_authored_code(il: str, functions=('$trbnf',)) -> tuple[str, int]:
    """Collect wherever authored code may collect, and count those points.

    The emitter publishes live references before a call which may collect, unless
    they still hold from the preceding one. A call which cannot collect has no
    published roots, so it is not a collection point.
    """
    forced, authored, published, hooks = [], False, False, 0
    for line in il.splitlines():
        if line.startswith('function '):
            authored = any(name in line for name in functions)
        elif line == '}':
            authored = False
        calls = 'call ' in line
        if authored and calls and (published or any(name in line for name in _ALLOCATES)):
            forced.append('\tcall $trbn_gc_collect(w 0)')
            hooks += 1
        # An indirect call loads its target after publication.
        if calls or line.startswith('@'):
            published = False
        elif line.startswith('\tstorel ') and line.endswith(', $trbn_gc_temp_count'):
            published = True
        forced.append(line)
    return '\n'.join(forced) + '\n', hooks
