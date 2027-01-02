#!/usr/bin/env python3
"""Compare public diagnostic origins with the pinned reference renderer."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

parser = argparse.ArgumentParser()
parser.add_argument('binary', type=Path)
parser.add_argument('--reference', type=Path)
args = parser.parse_args()
binary = args.binary.resolve()
reference = args.reference.resolve() if args.reference else None


def run(tool, root, command, source=None):
    result = subprocess.run([str(tool), *map(str, command)], cwd=root,
                            input=source, text=True, capture_output=True,
                            env=dict(os.environ, NO_COLOR='1',
                                     TRBN_HISTORY=str(root / 'history')))
    assert '\x1b' not in result.stderr, result
    return result


def origin(text):
    # Compare shared locations without erasing each diagnostic's own span.
    match = re.fullmatch(r'(.+?):(\d+)(?::\d+)?: (error)(?:\[[A-Z0-9]+\])?: .+\n', text)
    assert match, text
    return match.groups()


def check_report(tool, root, *args, errors=0):
    result = run(tool, root, ('check', *args))
    assert result.returncode == int(errors > 0) and result.stderr == '', result
    report = json.loads(result.stdout)
    assert report['schemaVersion'] == 1 and len(report['diagnostics']) == errors, report
    assert report['summary'] == {'errors': errors, 'warnings': 0}, report
    for issue in report['diagnostics']:
        assert issue['severity'] == 'error' and issue['code'] and issue['message'], issue
    return report


def check_json(root):
    root.mkdir()
    entry = root / 'main.trb'
    library = root / 'helper.trb'
    config = root / 'trbconfig.jsonc'
    flag = '--diagnostic-format=json'
    tools = (binary, reference) if reference else (binary,)
    for args in [(), ('missing.trb',), ('--config', 'missing.jsonc')]:
        for tool in tools:
            issue, = check_report(tool, root, flag, *args, errors=1)['diagnostics']
            assert issue['code'] == 'TRB4000' and 'location' not in issue, issue
    for mode in ['trb', 'go', 'ruby', 'typescript']:
        project = {'name': 'sample', 'mode': mode, 'sourceDir': '.', 'packageManagement': 'external'}
        if mode == 'go':
            project['go'] = {'module': 'example.com/sample'}
        for configured in (False, True):
            if configured:
                config.write_text(json.dumps(project))
            args = ('--config', config) if configured else ('--mode', mode, entry)
            entry.write_text('import { answer } from helper\ndef main()\n  puts(answer())\nend\n')
            library.write_text('def answer(): Integer\n  return 1\nend\n')
            success = check_report(binary, root, '--diagnostic-format', 'json', *args)
            if reference:
                assert success == check_report(reference, root, flag, *args)
            assert run(binary, root, ('check', '--diagnostic-format=human', *args)).stdout == 'ok\n'

            # The operator belongs to the imported file. A non-ASCII
            # identifier makes the lexer column differ from the byte offset.
            library.write_text('def answer(): Integer\n\t名前 := 1\n\treturn 名前 + "x"\nend\n')
            issue, = check_report(binary, root, flag, *args, errors=1)['diagnostics']
            point = {'offset': library.read_bytes().index(b'+'), 'line': 3, 'column': 12}
            assert issue['location'] == {'path': str(library), 'span': {'start': point, 'end': point}}, issue
            assert issue['code'] == 'TRBN4004' and 'operator +' in issue['message'], issue
            if configured:
                config.unlink()
    entry.write_text('def main()\n  missing\nend\n')
    issue, = check_report(binary, root, flag, entry, errors=1)['diagnostics']
    assert issue['location']['span']['start'] == {'offset': 11, 'line': 2, 'column': 0}, issue
    if reference:
        other, = check_report(reference, root, flag, entry, errors=1)['diagnostics']
        assert other['location']['path'] == issue['location']['path'] == str(entry)
        assert other['location']['span']['start']['line'] == issue['location']['span']['start']['line']
    entry.write_text('def main()\n  puts("あ🙂" + 2)\nend\n')
    issue, = check_report(binary, root, flag, entry, errors=1)['diagnostics']
    assert issue['location']['span']['start'] == {
        'offset': entry.read_bytes().index(b'+'), 'line': 2, 'column': 13}, issue
    # Columns count Unicode scalars, including quoted text. Offsets count bytes.
    for line, token, column in [('  puts("📚 #{name.upc} / #{name}")', 'upc', 18),
                                ('  表示 := "📚 #{名前.upc} / #{名前}"', 'upc', 17),
                                ('  puts("📚 #{名前 + 2}")', '+', 16)]:
        entry.write_text('def main()\n  name := "Ada"\n  名前 := name\n' + line + '\nend\n')
        issue, = check_report(binary, root, flag, entry, errors=1)['diagnostics']
        point = {'offset': entry.read_bytes().index(token.encode()), 'line': 4, 'column': column}
        assert issue['location']['span'] == {'start': point, 'end': point}, issue
    config.write_text('{')
    issue, = check_report(binary, root, flag, errors=1)['diagnostics']
    assert issue['code'] == 'TRB4000', issue
    for args in [('check', '--diagnostic-format'), ('check', '--diagnostic-format=xml'), ('build', flag)]:
        result = run(binary, root, args)
        assert result.returncode == 1 and result.stderr and not result.stdout, result


with tempfile.TemporaryDirectory(prefix='check-report-') as temporary:
    check_json(Path(temporary).resolve() / 'quoted "path"')


with tempfile.TemporaryDirectory(prefix='native-diagnostics-') as temporary:
    root = Path(temporary).resolve()
    entry = root / 'main.trb'
    entry.write_text('def main()\n  missing\nend\n')
    expected = (str(entry), '2', 'error')
    for command in [('check', entry), ('build', entry, '--stdout'),
                    ('build', entry), ('build', entry, '--compile'), ('run', entry)]:
        result = run(binary, root, command)
        assert result.returncode == 1 and result.stdout == '', result
        assert origin(result.stderr) == expected, result
    if reference:
        result = run(reference, root, ('check', entry))
        assert result.returncode == 1 and origin(result.stderr) == expected, result
    assert not list(root.rglob('*.ssa')), list(root.rglob('*'))
    assert not (root / 'bin/main').exists()

    library = root / 'helper.trb'
    library.write_text('def answer(): Integer\n  return missing\nend\n')
    entry.write_text('import { answer } from helper\ndef main()\n  puts(answer())\nend\n')
    result = run(binary, root, ('check', entry))
    assert origin(result.stderr) == (str(library), '2', 'error'), result
    if reference:
        assert origin(run(reference, root, ('check', entry)).stderr) == origin(result.stderr)

    # Project mode and imported REPL modules must keep the real file origin.
    (root / 'trbconfig.jsonc').write_text('{"name":"diagnostics","mode":"trb","sourceDir":"."}')
    result = run(binary, root, ('check',))
    assert origin(result.stderr) == (str(library), '2', 'error'), result
    (root / 'trbconfig.jsonc').unlink()
    entry.unlink()
    result = run(binary, root, ('repl',), 'import { answer } from helper\n:quit\n')
    assert origin(result.stderr) == (str(library), '2', 'error'), result
    library.unlink()

    # A panic reports the operation, including after inlining or check reuse.
    def panic(source, message, line, detail='', filename='main.trb'):
        entry.write_text(source)
        result = run(binary, root, ('run', entry))
        expected = f'panic: {message}\n  at {filename}:{line}\n' + detail
        assert (result.returncode, result.stdout, result.stderr) == (2, '', expected), result

    bounds = 'index is out of bounds'
    missing = 'Hash key is missing'
    overflow = 'Integer is outside the portable range'
    library.write_text('def pick(values: Array<Integer>, index: Integer): Integer\n'
                       '  return values[index]\nend\n')
    panic('import { pick } from helper\ndef main()\n  puts(pick([1, 2], 5))\nend\n',
          bounds, 2, '  index: 5\n', 'helper.trb')
    library.unlink()
    panic('def main()\n  numbers := [0]\n  numbers.each do |n|\n'
          '    puts(20 / n)\n  end\nend\n', 'division by zero', 4)
    panic('def main()\n  text := "abc"\n  puts(text[-4])\nend\n',
          bounds, 3, '  index: -4\n')
    panic('def main()\n  values := {1 => 1}\n  puts(values[-8])\nend\n',
          missing, 3, '  key: -8\n')
    for key, detail in [('x' * 48, '  key: "' + 'x' * 48 + '"\n'),
                        ('x' * 49, ''), (r'unsafe\nkey', ''), (r'unsafe\x00key', '')]:
        panic('def main()\n  mut values: Hash<String, Integer> := {}\n'
              f'  key := "{key}"\n  values[key] = values[key] + 1\nend\n',
              missing, 4, detail)
    for first, second, line in [(1, 0, 2), (0, 1, 3)]:
        panic('def add(a: Integer, b: Integer): Integer\n'
              '  value := 9007199254740991 + a\n  return value + b\nend\n'
              f'def main()\n  puts(add({first}, {second}))\nend\n', overflow, line)
    # The lifted length guard can fail before the loop body. Its checked
    # fallback still reports the original assignment after a zero-trip call.
    panic('def repeat(left: Array<Integer>, mut right: Array<Integer>, rounds: Integer)\n'
          '  mut round := 0\n  while round < rounds\n    mut i := 0\n'
          '    while i < left.size()\n      right[i] = left[i]\n      i += 1\n'
          '    end\n    round += 1\n  end\nend\ndef main()\n'
          '  repeat([10, 20], [0], 0)\n  repeat([10, 20], [0], 1)\nend\n',
          bounds, 6, '  index: 1\n')
    entry.unlink()

    # Binary and unary errors own the actual operator token. The reference
    # currently uses the expression start; do not invent matching columns.
    for expression, column, message in (
            ('s+"aaa"', 2, 'operator + does not support Integer and String'),
            ('s + "aaa"', 3, 'operator + does not support Integer and String'),
            ('\ts + "aaa"', 4, 'operator + does not support Integer and String'),
            ('!s', 1, 'operator ! does not support Integer')):
        entry.write_text('def main()\ns := 123\n' + expression + '\nend\n')
        for command in [('check', entry), ('build', entry, '--stdout')]:
            result = run(binary, root, command)
            assert (result.returncode, result.stdout, result.stderr) == (
                1, '', f'{entry}:3:{column}: error[TRBN4004]: {message}\n'), result
        result = run(binary, root, ('repl',), 's := 123\n' + expression + '\nputs(s + 1)\n:quit\n')
        assert result.stderr == f'(trb):2:{column}: error[TRBN4004]: {message}\n', (expression, result)
        assert result.returncode == 0 and result.stdout.endswith('124\n'), result
    entry.unlink()

    library.write_text('def answer(): Integer\n\t名前 := 1\n\treturn 名前 + "x"\nend\n')
    entry.write_text('import { answer } from helper\ndef main()\nputs(answer())\nend\n')
    imported = run(binary, root, ('check', entry))
    assert imported.stderr == (f'{library}:3:12: error[TRBN4004]: '
                               'operator + does not support Integer and String\n'), imported
    entry.unlink()
    library.unlink()

    cases = [
        ('missing\n', [1]),
        ('1 + true\n', [1]),
        ('s:= "hello"\ns*2\n', [2]),
        ('s := "hello"\ns * 2\n', [2]),
        ('mut x := 1\nmissing\nmissing\n', [2, 2]),
        ('1\nmissing\n', [2]),
        ('def answer(): Integer\n  return true\nend\n', [2]),
        ('def answer(): Integer\n  return 1\nend\nmut x := 2\nmissing\n', [5]),
        ('mut x := 1\n1 / 0\nmissing\n', [2, 2]),
    ]
    for source, lines in cases:
        result = run(binary, root, ('repl',), source + ':quit\n')
        assert result.returncode == 0, result
        actual = [origin(line + '\n') for line in result.stderr.splitlines()]
        assert actual == [('(trb)', str(line), 'error') for line in lines], (source, result)
        if reference:
            baseline = run(reference, root, ('repl',), source + ':quit\n')
            assert actual == [origin(line + '\n') for line in baseline.stderr.splitlines()], baseline
        if '1 / 0' in source:
            assert '(trb):2: error: division by zero\n' in result.stderr, result

    for expression, message in (
            ('2 ** -1', 'negative Integer exponent'),
            ('2 ** 53', 'Integer is outside the portable range')):
        entry.write_text('def main()\n puts(' + expression + ')\nend\n')
        executable = root / 'power-program'
        built = run(binary, root, ('build', '--compile', '--outfile', executable, entry))
        assert built.returncode == 0 and executable.is_file(), built
        failed = run(executable, root, ())
        assert (failed.returncode == 2 and failed.stdout == ''
                and failed.stderr == 'panic: ' + message + '\n  at main.trb:2\n'), failed
        interactive = run(binary, root, ('repl',),
                          'puts(' + expression + ')\nputs(5)\n:quit\n')
        assert (interactive.returncode == 0 and interactive.stdout == '5\n'
                and interactive.stderr == '(trb):1: error: ' + message + '\n'), interactive
        executable.unlink()
    entry.unlink()

    loaded = root / 'session.trb'
    loaded.write_text('mut x := 1\ndef answer(): Integer\n  return true\nend\n')
    result = run(binary, root, ('repl',), f':load {loaded}\nputs(123)\n:quit\n')
    assert origin(result.stderr) == ('(trb)', '3', 'error'), result
    assert result.stdout == '123\n', result
    loaded.write_text('mut x := 1\ndef answer(): Integer\n  return 1\nend\nmissing\n')
    result = run(binary, root, ('repl',), f':load {loaded}\n:quit\n')
    assert origin(result.stderr) == ('(trb)', '5', 'error'), result

    # Rejected input never enters the session; recovery remains usable.
    result = run(binary, root, ('repl',), 'missing\nputs(123)\n:quit\n')
    assert result.stdout == '123\n' and len(result.stderr.splitlines()) == 1, result
print('Native file/project/REPL diagnostic origins and reference presentation passed')
