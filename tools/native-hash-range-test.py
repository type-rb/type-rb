#!/usr/bin/env python3
"""Check Hash snapshot and Range roots, accounting and retained REPL values."""
import argparse
import os
from pathlib import Path
import subprocess
import tempfile

from native_collections import collect_in_authored_code

parser = argparse.ArgumentParser()
parser.add_argument('binary', type=Path)
binary = parser.parse_args().binary.resolve()
repository = Path(__file__).resolve().parent.parent

with tempfile.TemporaryDirectory(prefix='native-hash-range-') as temporary:
    root = Path(temporary)
    env = dict(os.environ, NO_COLOR='1', TERM='dumb', TRBN_HISTORY=str(root / 'history'))

    def run(command, *, data=None, stats=False):
        environment = dict(env, TYPE_RB_NATIVE_RUNTIME_STATS='1') if stats else env
        result = subprocess.run(list(map(str, command)), input=data, cwd=root,
                                env=environment, text=True, capture_output=True, timeout=60)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
        return result

    # Recovery-unit fixtures use the preceding seed's literal subset. Ordinary
    # compilers additionally exercise byte-preserving Unicode and embedded NUL.
    fixture = repository / 'compiler/conformance/valid/hash-iteration-managed-mir'
    ranges = repository / 'compiler/conformance/valid/range-materialization-mir'
    body = fixture.with_suffix('.trb').read_text().replace('def main()', 'def hash_exercise()')
    body = body.replace('"hel" + "lo"', '"こんに" + "ちは"')
    body = body.replace('"left"', '"あいうえ"').replace('"right"', '"A\\x00CDE"')
    body += ranges.with_suffix('.trb').read_text().replace('def main()', 'def range_exercise()')
    # Cross both of the first two Array growth boundaries. Keep tombstones
    # among live keys, including an entry with a zero value. The projections
    # must stay paired, independently mutable and rooted across collection.
    body += """
def reuse()
    mut table := { -9007199254740991 => 2, 0 => 0, 9007199254740991 => 3 }
    table.delete(0)
    puts(table.values().size())
    table[0] = 0
    mut sum := 0
    table.each do |key, value|
        sum += value
        table.delete(key)
    end
    puts(sum)
    puts(table.size())
end

def project(count: Integer)
    mut table: Hash<String, Integer> := {}
    mut i := 0
    while i < count + 2
        table["k" + i.to_s()] = i - 1
        i += 1
    end
    table.delete("k0")
    table.delete("k" + (count + 1).to_s())
    mut keys := table.keys()
    mut values := table.values()
    mut matched := 0
    keys.each do |key|
        if table[key] == values[matched]
            matched += 1
        end
    end
    keys.push("extra")
    values.push(42)
    puts(matched)
    puts(table.size())
    puts(keys[count])
    puts(values[count])
end
"""
    source = root / 'main.trb'
    sizes = (0, 1, 4, 5, 16, 17)
    projections = ''.join(f'project({size})\n' for size in sizes)
    source.write_text(body + '\ndef main()\nreuse()\n' + projections
                      + '(0...20).each do |_index|\nhash_exercise()\nrange_exercise()\nend\nend\n')
    emitted = run([binary, '--internal-driver', 'emit-qbe', source])
    assert emitted.stderr == '', emitted
    entries = emitted.stdout.split('function l $trbn_hash_entries(', 1)[1].split('\n}', 1)[0]
    assert 'call $trbn_array_new_reserved(' in entries, entries
    assert 'call $trbn_array_push_paced(' not in entries, entries
    assert 'call $trbn_hash_value_address(' not in entries, entries
    assert 'jnz %clean, @clean, @loop' in entries, entries
    clean, deleted = entries.split('\n@clean\n', 1)[1].split('\n@loop\n', 1)
    assert 'cnel %clean_key, 0' in clean and '%tomb' not in clean, clean
    assert 'cnel %key, %tomb' in deleted, deleted
    forced, hooks = collect_in_authored_code(emitted.stdout)
    assert hooks >= 15, hooks
    il, assembly, program = [root / name for name in ('program.ssa', 'program.s', 'program')]
    il.write_text(forced)
    run([binary.with_name('qbe'), '-o', assembly, il])
    run(['/usr/bin/cc', assembly, '-lm', '-o', program])
    result = run([program], stats=True)
    expected = '2\n5\n0\n' + ''.join(f'{size}\n{size}\nextra\n42\n' for size in sizes)
    expected += (fixture.with_suffix('.out').read_text() + ranges.with_suffix('.out').read_text()) * 20
    assert result.stdout == expected, result
    statistics = {}
    for line in result.stderr.splitlines():
        prefix, key, value = line.split(',')
        assert prefix == 'type-rb-native-gc-stat-v1' and key not in statistics, line
        statistics[key] = int(value)
    assert statistics['collections'] >= 600, statistics
    assert statistics['live-bytes'] == 0, statistics
    assert statistics['allocated-bytes'] == statistics['reclaimed-bytes'], statistics
    assert statistics['peak-heap-bytes'] < 4 * 1024 * 1024, statistics

    retained = run([binary, 'repl'], data='''enum Direction
Left
Right
end
mut values := {left: Direction::Left, right: Direction::Right}
span := (1..2)
enum Extra
First
Second
Third
end
mut count := 0
puts("collections")
values.each do |key, value|
if value == Direction::Left
count += 1
end
values[key] = Direction::Right
end
puts(count)
span.to_a().each { |value| puts(value) }
:quit
''')
    assert retained.stderr == '', retained
    assert retained.stdout.split('collections\n')[-1] == '1\n1\n2\n', retained

print('Hash snapshot, Range GC/accounting and retained REPL checks passed')
