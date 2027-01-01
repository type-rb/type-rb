#!/usr/bin/env python3
"""Check builtin scalar output independently of REPL value inspection."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from native_collections import collect_at_allocations

parser = argparse.ArgumentParser()
parser.add_argument('binary', type=Path)
parser.add_argument('--reference', type=Path)
args = parser.parse_args()
binary = args.binary.resolve()
reference = args.reference.resolve() if args.reference else None

with tempfile.TemporaryDirectory(prefix='native puts ') as temporary:
    root = Path(temporary)
    source = root / 'main.trb'
    source.write_text('''def count_once(mut calls: Array<Integer>): Integer
    calls[0] += 1
    return 123
end

def main()
    puts(123)
    puts(0)
    puts(-9007199254740991)
    puts(9007199254740991)
    puts(1.5)
    puts(-0.0)
    puts(true)
    puts(false)
    puts(1 < 2)
    puts("text")
    puts("")
    mut calls := [0]
    puts(count_once(calls))
    puts(calls[0])
end
''')
    expected = '123\n0\n-9007199254740991\n9007199254740991\n1.5\n0.0\ntrue\nfalse\ntrue\ntext\n\n123\n1\n'

    def run(tool, *arguments, text=None, success=True):
        result = subprocess.run([str(tool), *map(str, arguments)], cwd=root,
                                input=text, capture_output=True, text=True,
                                env=dict(os.environ, NO_COLOR='1',
                                         TRBN_HISTORY=str(root / 'history')),
                                timeout=60)
        assert (result.returncode == 0) == success, result
        return result

    for tool in [binary] + ([reference] if reference else []):
        result = run(tool, 'run', source)
        assert result.stdout == expected and not result.stderr, result
        result = run(tool, 'repl', text='puts(123)\nputs(true)\nputs(false)\nputs(1.5)\nputs(-0.0)\n:quit\n')
        assert result.stdout == '123\ntrue\nfalse\n1.5\n0.0\n' and not result.stderr, result

    for expression in ['puts()', 'puts(1, 2)', 'puts(1 + true)', 'takes_string(123)']:
        source.write_text('def takes_string(value: String)\nend\ndef main()\n' + expression + '\nend\n')
        assert 'TRBN4004' in run(binary, 'check', source, success=False).stderr

    # Link each shape independently. An unrelated output can otherwise
    # supply a runtime table missing from the program under test.
    def check_program(body, expected, declarations=''):
        source.write_text(declarations + 'def main()\n' + body + '\nend\n')
        program = root / 'program'
        run(binary, 'build', '--compile', '--outfile', program, source)
        result = run(program)
        assert result.stdout == expected + '\n' and not result.stderr, result

    for element, literal in [('Integer', '[1, -2]'), ('Float', '[8.0, 0.5]'),
                             ('String', '["a", "b"]'), ('Boolean', '[true, false]')]:
        check_program(f'puts({literal})', literal)
        nullable = literal[:-1] + ', nil]'
        check_program(f'items: Array<{element}?> := {nullable}\n    puts(items)', nullable)
        check_program(f'items: Array<Array<{element}>?> := [{literal}, nil]\n    puts(items)', f'[{literal}, nil]')
        check_program(f'puts([{literal}])', f'[{literal}]')
        for other in ('String', 'Array<String>' if element != 'String' else 'Array<Boolean>'):
            check_program(f'show({literal})', literal,
                          f'def show(value: Array<{element}> | {other})\n    puts(value)\nend\n')

    check_program('empty: Array<Any> := []\n    puts(empty)', '[]')
    check_program('values: Array<Float | String> := [8.0, "s"]\n    puts(values)', '[8.0, "s"]')
    check_program('items: Array<Id?> := [Id.new(3), nil]\n    puts([items])',
                  '[[3, nil]]', 'newtype Id = Integer\n')
    check_program('mut a: Array<Any> := []\n    a.push(a)\n    puts(a)', '[[...]]')
    check_program('child := ["a"]\n    items: Array<Any> := [child, child]\n    puts(items)',
                  '[["a"], ["a"]]')
    source.write_text('def main()\n    puts([{"x" => 1}])\nend\n')
    rejected = run(binary, 'check', source, success=False)
    assert 'puts does not yet support Array<Hash<String, Integer>>' in rejected.stderr, rejected

    # A statically resolved enum keeps its REPL presentation. Passing the
    # same value to a function accepting Any uses dynamic output instead.
    modes = """import trb/std/io
enum Mode
    Cold
    Hot
end
def show(mode: Mode)
    IO.puts(mode)
end
def dynamic(value: Any)
    puts(value)
end
"""
    printed = run(binary, 'repl', text=modes + 'puts(Mode::Cold)\nshow(Mode::Hot)\n:quit\n')
    assert printed.stdout == 'Mode::Cold\nMode::Hot\n' and not printed.stderr, printed
    failed = run(binary, 'repl', text=modes + 'dynamic(Mode::Cold)\n:quit\n')
    assert not failed.stdout and 'Any value cannot be printed' in failed.stderr, failed

    # A non-printable tagged element fails before publishing any part of the line.
    for value in ['Point.new(x: 2)', '{"a" => 1}']:
        body = f'item: Any := {value}\n    values: Array<Any> := [1, item]\n    puts([values])'
        source.write_text('record Point\n    x: Integer\nend\ndef main()\n    ' + body + '\nend\n')
        failed = run(binary, 'run', source, success=False)
        assert (failed.returncode, failed.stdout, failed.stderr) == (2, '', 'panic: Any value cannot be printed\n'), failed
        repl = source.read_text().replace('def main()', 'def display()') + 'display()\n:quit\n'
        failed = run(binary, 'repl', text=repl)
        assert not failed.stdout and 'Any value cannot be printed' in failed.stderr, failed

    check_program('show([3])\n    show(["a", "b"])\n    show(8.0)\n    show(0.00001)\n    show(nil)',
                  '[3]\n["a", "b"]\n8.0\n0.00001\nnil', 'def show(value: Any)\n    puts(value)\nend\n')
    check_program('''values: Array<Integer>? := [2]
    missing: Array<Integer>? := nil
    score: Float? := 8.0
    none: Float? := nil
    show(values)
    show(missing)
    show(score)
    show(none)
    show("")
    show([["a"], ["b"]])''',
                  '[2]\nnil\n8.0\nnil\n\n[["a"], ["b"]]', 'def show(value: Any)\n    puts(value)\nend\n')
    for literal, size in [('[["a"], []]', '2'), ('[[], ["a"]]', '2'), ('[[1], [], [2]]', '3')]:
        check_program(f'values := {literal}\n    puts(values.size())', size)
    # An untyped [] contributes Array<Any>, not its sibling's type.
    source.write_text('def main()\n    mut values := [["a"], []]\n    values[1].push("b")\nend\n')
    failed = run(binary, 'check', source, success=False)
    assert 'push is unavailable on Array<Any> | Array<String>' in failed.stderr, failed
    result = run(binary, 'repl', text='x := [["a"], []]\nputs(x.size())\n:quit\n')
    assert result.stdout == '[["a"], []] : Array<Array<Any> | Array<String>>\n2\n' and not result.stderr, result

    arrays = r"""puts([1, -2])
IO.puts(["a", "b\n\"c", "日本語"])
puts([true, false])
puts([[1.5, 2.0], [0.0]])
empty: Array<Integer> := []
puts(empty)
"""
    source.write_text('import trb/std/io\ndef main()\n' + arrays + 'end\n')
    expected = '[1, -2]\n["a", "b\\n\\"c", "日本語"]\n[true, false]\n[[1.5, 2.0], [0.0]]\n[]\n'
    repl_expected = expected.removesuffix("[]\n")
    for tool in [binary] + ([reference] if reference else []):
        result = run(tool, 'run', source)
        assert result.stdout == expected and not result.stderr, result
        repl = 'import trb/std/io\n' + arrays.split('empty:')[0] + ':quit\n'
        result = run(tool, 'repl', text=repl)
        assert result.stdout == repl_expected and not result.stderr, result

    # A single puts call owns the newline and retries any partial writes.
    emitted = run(binary, '--internal-driver', 'emit-qbe', source).stdout
    write = 'call $writev(w 1, l %active, w %count)'
    assert emitted.count(write) == 1
    # Trace the line writer on stderr. Force short writes on a second run
    # so only the first vector (and at most three bytes of it) is consumed.
    for short in (False, True):
        trace = 'call $write(w 2, l $trbn_newline, l 1)\n'
        call = write
        if short:
            trace += (' %ptr =l loadl %active\n %lenp =l add %active, 8\n'
                      ' %len =l loadl %lenp\n %small =w cultl %len, 3\n'
                      ' jnz %small, @small_write, @capped_write\n'
                      '@small_write\n jmp @write_chunk\n@capped_write\n jmp @write_chunk\n'
                      '@write_chunk\n %chunk =l phi @small_write %len, @capped_write 3\n')
            call = 'call $write(w 1, l %ptr, l %chunk)'
        instrumented = collect_at_allocations(emitted).replace(
            '%written =l ' + write, trace + ' %written =l ' + call)
        (root / 'puts.ssa').write_text(instrumented)
        run(binary.with_name('qbe'), '-o', 'puts.s', 'puts.ssa')
        run('/usr/bin/cc', 'puts.s', '-lm', '-o', 'puts')
        result = run(root / 'puts')
        assert result.stdout == expected, result
        lines = expected.splitlines()
        calls = sum((len(line.encode()) + 2) // 3 + 1 for line in lines) if short else len(lines)
        assert result.stderr == '\n' * calls, result

print('Native scalar and array puts, reference output and strict argument checks passed')
