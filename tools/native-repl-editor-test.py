#!/usr/bin/env python3
"""Black-box REPL screen checks. Optional reference runs the shared scenarios.

Install tools/repl-test-requirements.txt into a test environment first.
"""
import argparse
import codecs
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time

import pyte

ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


class Terminal:
    def __init__(self, binary, root, reference=False, color=True, term='xterm-256color', stderr_path=None):
        self.master, slave = os.openpty()
        self.original = termios.tcgetattr(slave)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 90, 0, 0))
        self.screen = pyte.Screen(90, 24)
        self.screen.write_process_input = lambda data: os.write(self.master, data.encode())
        self.stream = pyte.Stream(self.screen)
        self.decoder = codecs.getincrementaldecoder('utf8')('replace')
        self.raw = ''
        self.pid = os.fork()
        if self.pid == 0:
            os.close(self.master)
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            for descriptor in (0, 1, 2):
                os.dup2(slave, descriptor)
            os.close(slave)
            if stderr_path is not None:
                with open(stderr_path, 'wb') as errors:
                    os.dup2(errors.fileno(), 2)
            os.chdir(root)
            env = dict(os.environ, TERM=term, LC_ALL='en_US.UTF-8' if sys.platform == 'darwin' else 'C.UTF-8',
                       HOME=str(root), TRBN_HISTORY=str(root / 'history.json'),
                       XDG_CACHE_HOME=str(root / 'cache'))
            env.pop('NO_COLOR', None)
            if not color:
                env['NO_COLOR'] = '1'
            os.execve(binary, [str(binary), 'repl'], env)
        os.close(slave)
        self.prompt = 'trb:go> ' if reference else 'trbn:trb> '
        try:
            self.wait(lambda: self.prompt in self.display, 'initial prompt')
        except BaseException:
            self.close()
            raise

    @property
    def display(self):
        return '\n'.join(self.screen.display)

    def pump(self, duration=0.1):
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline:
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError as error:
                if error.errno == errno.EIO:
                    return
                raise
            if not chunk:
                return
            text = self.decoder.decode(chunk)
            self.raw += text
            self.stream.feed(text)

    def wait(self, predicate, description, timeout=12):
        deadline = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < deadline, (description, self.display, self.raw[-1500:])
            self.pump()
        self.pump(0.04)

    def send(self, text):
        os.write(self.master, text.encode())
        self.pump()

    def evaluate(self, text, expected):
        offset = len(self.raw)
        self.send(text + '\r')
        self.wait(lambda: expected in ANSI.sub('', self.raw[offset:]), expected)

    def finish(self):
        self.send(':quit\r')
        self.exited(0)

    def exited(self, expected):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = 0
                assert os.waitstatus_to_exitcode(status) == expected
                assert termios.tcgetattr(self.master) == self.original, 'terminal modes not restored'
                return
            self.pump()
        raise AssertionError('REPL did not exit')

    def close(self):
        if self.pid:
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.master)


def shared_scenarios(binary, reference=False):
    with tempfile.TemporaryDirectory(prefix='native-repl-editor-') as directory:
        root = Path(directory)
        terminal = Terminal(binary, root, reference)
        try:
            terminal.send('mut apples := 4')
            terminal.wait(lambda: 'mut apples := 4' in terminal.display, 'live input')
            line = terminal.screen.buffer[terminal.screen.cursor.y]
            start = terminal.screen.cursor.x - len('mut apples := 4')
            assert line[start].fg == 'c678dd', ('keyword color', line[start])
            assert line[start + 14].fg == 'ffb86c', ('number color', line[start + 14])
            terminal.evaluate('', '4 : Integer')
            terminal.evaluate('app\t', '4 : Integer')
            terminal.evaluate('name := "Ada"', '"Ada" : String')
            terminal.evaluate('name.upc\t', '"ADA" : String')
            terminal.evaluate('apples\x1b[D\x1b[D\x1b[D\t', '4 : Integer')
            terminal.evaluate('\x1b[A', '4 : Integer')

            terminal.send('if true\r')
            terminal.wait(lambda: terminal.screen.cursor.x >= 7, 'auto indent')
            terminal.send('apples + 1\r')
            terminal.send('end')
            # Move to the preceding line and edit it before submitting the block.
            terminal.send('\x1b[A\x05\x7f2\x1b[B\x05')
            terminal.evaluate('', '6 : Integer')

            terminal.send('\x1b[200~puts("paste once")\n1 + 2\x1b[201~')
            terminal.pump(0.2)
            # Pasting a newline cannot execute the buffer before Enter.
            assert not re.search(r'^paste once\r?$', ANSI.sub('', terminal.raw), re.M)
            terminal.evaluate('', '3 : Integer')
            assert len(re.findall(r'^paste once\r?$', ANSI.sub('', terminal.raw), re.M)) == 1, repr(terminal.raw[-2400:])

            terminal.send('apples +')
            terminal.send('\x03')
            terminal.evaluate('apples', '4 : Integer')
            terminal.finish()
        finally:
            terminal.close()

        (root / 'src').mkdir()
        config = {'name': 'sample', 'sourceDir': 'src'}
        if reference:
            config.update(mode='go', go={'module': 'example.com/sample'})
        (root / 'trbconfig.jsonc').write_text(json.dumps(config))
        (root / 'src/main.trb').write_text('def answer(): Integer\nreturn 42\nend\ndef main()\nreturn\nend\n')
        terminal = Terminal(binary, root, reference)
        try:
            terminal.send('ans\t')
            terminal.wait(lambda: 'answer()' in terminal.display, 'zero-argument function completion')
            terminal.send('\x03')  # Leave the reference completion menu, if active.
            terminal.send('\x03')  # Cancel the remaining input buffer.
            terminal.finish()
        finally:
            terminal.close()


def indentation_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-indent-') as directory:
        terminal = Terminal(binary, Path(directory), color=False)
        try:
            def line(text, spaces):
                terminal.wait(lambda: terminal.screen.display[terminal.screen.cursor.y].rstrip().endswith(text),
                              "current input: " + text)
                current = terminal.screen.display[terminal.screen.cursor.y].rstrip()
                assert current == "...> " + " " * spaces + text, (current, text, spaces)

            terminal.send('def label(name: String, ready: Boolean): String\rreturn "yes" if ready\r')
            terminal.send('return name.upc\t')
            line('return name.upcase()', 2)
            terminal.send('\rend\r')
            terminal.evaluate('label("Ada", false)', '"ADA" : String')

            terminal.send('def render(name: String, ready: Boolean)\rwhile ready\rbreak if ready\rend\r')
            terminal.send('puts(name.upc\t')
            line('puts(name.upcase()', 2)
            terminal.send(')\rreturn if ready\rnext_line := "a" + # continue\r"b"')
            line('"b"', 4)
            terminal.send('\rputs(next_line)')
            line('puts(next_line)', 2)
            terminal.send('\x03')

            terminal.send('def lookup(names: Array<String>): String\rname := names.try_fetch(0) catch |err|\rerr.message')
            line('err.message', 4)
            terminal.send('\rend\rreturn name.upc\t')
            line('return name.upcase()', 2)
            terminal.send('\rend\r')
            terminal.evaluate('lookup(["Grace"])', '"GRACE" : String')

            terminal.evaluate('mut names := ["Ada"]', '["Ada"] : Array<String>')
            terminal.evaluate('names[\r0\r] = "Grace"', '"Grace" : String')
            terminal.evaluate('(\rnames[\r0\r]\r).upc\t', '"GRACE" : String')
            terminal.evaluate('"Ada"[\r1\r].upc\t', '"D" : String')
            terminal.evaluate('mut row := {(\rlabel\r): "Ada"}', '{"label": "Ada"} : Hash<String, String>')
            terminal.evaluate('row[\r"label"\r] = "Ruby"', '"Ruby" : String')
            terminal.evaluate('row[\r"label"\r]', '"Ruby" : String')

            terminal.send('def format_name(name: String)\rputs("  if  end  "); puts(name) # keep  if\rputs(name)')
            line('puts(name)', 2)
            assert 'puts("  if  end  "); puts(name) # keep  if' in terminal.display
            terminal.send('\x03')
            terminal.finish()
        finally:
            terminal.close()


def member_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-members-') as directory:
        terminal = Terminal(binary, Path(directory))
        try:
            terminal.send('class Profile\r@name: String\r@_suffix: String\r'
                          'def initialize(name: String)\r@na\t = name\r@_su\t = "!"\rend\r'
                          'def _ending(): String\rreturn self._su\t\rend\r'
                          'def display(): String\rreturn "#{@na\t}" + _en\t\r')
            terminal.wait(lambda: 'return "#{@name}" + _ending()' in terminal.display,
                          'field and implicit method in an unfinished class')
            terminal.send('end\rend\r')
            terminal.evaluate('Profile.new("Ada").dis\t', '"Ada!" : String')
            terminal.send('Profile.new("Ada")._\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'hide private members externally')
            terminal.send('\x03')
            terminal.send('def label(value: Integer | String): String\rcase value\r'
                          'when String(text)\rreturn text.upc\t')
            terminal.wait(lambda: 'return text.upcase()' in terminal.display,
                          'member in the first arm of an unfinished union case')
            terminal.send('\rwhen Integer(count)\rreturn count.to_s()\rend\rend\r')
            terminal.evaluate('label("Ada")', '"ADA" : String')
            terminal.evaluate('label(42)', '"42" : String')
            terminal.send('enum Entry<T>\rNamed(id: Integer, *, text: T)\rMissing(reason: String)\rend\r')
            terminal.send('def render(row: Entry<String>): String\rcase row\rwhen Entry::Na\t')
            terminal.wait(lambda: 'when Entry::Named(' in terminal.display, 'specialized variant')
            terminal.send('id, te\t')
            terminal.wait(lambda: 'Named(id, text: ' in terminal.display, 'named pattern label')
            terminal.send('text)\rreturn text.upc\t')
            terminal.wait(lambda: 'return text.upcase()' in terminal.display, 'pattern binding')
            terminal.send(' + id.to_s()\rwhen Entry::Missing(reason)\rreturn reason\rend\rend\r')
            terminal.evaluate('render(Entry<String>::Named(2, text: "Ada"))', '"ADA2" : String')
            terminal.send('def echo<Element>(value: Elem\t')
            terminal.wait(lambda: 'value: Element' in terminal.display, 'local type parameter')
            terminal.send('\x03')
            terminal.evaluate('true.\t', '"true" : String')
            terminal.send('def show(entry: Proc::Output' + '\x1b[D' * 8 + '\t')
            terminal.wait(lambda: 'entry: Process::Output' in terminal.display, 'preserved nested type')
            assert 'Process::Output::' not in terminal.display
            terminal.send('\x03')
            terminal.send('def log_entry(entry: Process::Ou\t')
            terminal.wait(lambda: 'entry: Process::Output' in terminal.display, 'qualified parameter type')
            terminal.send('\x03')
            terminal.send('module Catalog\rrecord Entry\rname: String\rend\rend\r')
            terminal.send('def show(entry: Cata\t')
            terminal.wait(lambda: 'entry: Catalog::Entry' in terminal.display, 'qualified type from module prefix')
            terminal.send('\x03')
            terminal.send('import trb/std/file\r')
            terminal.send('_data := File.op\t')
            terminal.wait(lambda: 'File.open(' in terminal.display, 'scoped file acquisition')
            terminal.send('\x03')
            terminal.evaluate('Mat\t.sq\t9.0)', '3 : Float')
            terminal.evaluate(':type Proc\t.arg\t', 'Array<String>')
            for separator in ('.', '::'):
                terminal.evaluate('Process' + separator + 'Ou\t.ne\tstatus: 0, stdou\t"ok", '
                                  'stderr: "", success: true).stdou\t', '"ok" : String')
            terminal.send(':type IO.pu\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'no unbound IO in a type query')
            terminal.send('\x03')
            terminal.send('import trb/std/io\r')
            terminal.evaluate(':type IO.pu\t"hi")', 'Void')
            terminal.evaluate('name := 42', '42 : Integer')
            terminal.evaluate('names := ["Ada", "Grace"]', 'Array<String>')
            terminal.evaluate('names.ma\t { |name| name.upc\t }', '["ADA", "GRACE"] : Array<String>')
            terminal.evaluate('names.map { |word| wo\t.upc\t }', '["ADA", "GRACE"] : Array<String>')
            terminal.evaluate('"hello #{names[0].upc\t}"', '"hello ADA" : String')
            terminal.evaluate('names.map { |item| "#{item.upc\t}" }', '["ADA", "GRACE"] : Array<String>')
            # Accept a completion on the next statement, then discard
            # the incomplete input without updating the session.
            terminal.send('puts(\rresult := names[0].upc\t')
            terminal.wait(lambda: 'result := names[0].upcase()' in terminal.display, 'declaration after open call')
            terminal.send('\x03')
            terminal.send('value := [\rresult := :name.upc\t')
            terminal.wait(lambda: 'result := :name.upcase()' in terminal.display, 'Symbol after open array')
            terminal.send('\x03')
            terminal.evaluate('name.pos\t', 'true : Boolean')
            terminal.evaluate('names[0].downc\t', '"ada" : String')
            terminal.evaluate('" Ada Lovelace ".strip().upc\t', '"ADA LOVELACE" : String')
            terminal.evaluate('"😀 Ada".replace_a\t"Ada", "Grace")', '"😀 Grace" : String')
            terminal.evaluate('names.map do |word|\rword.upc\t\rend', '["ADA", "GRACE"] : Array<String>')
            terminal.evaluate('names.map.wi\t { |word, i| word.empty?() || i.eve\t }', '[true, false] : Array<Boolean>')
            terminal.evaluate('names.reduce(0) { |sum, word| sum + word.si\t }', '8 : Integer')
            terminal.evaluate('mut items := ["sample"]', 'Array<String>')
            # Requesting and cancelling completion must not evaluate the receiver.
            terminal.send('items.pop().upc\t')
            terminal.wait(lambda: 'items.pop().upcase()' in terminal.display, 'checked call result')
            terminal.send('\x03')
            terminal.evaluate('items.si\t', '1 : Integer')
            terminal.evaluate(':type items.pop().upc\t', 'String')
            terminal.evaluate('items.si\t', '1 : Integer')
            terminal.evaluate(':type names.map { |word| word.upc\t }', 'Array<String>')
            terminal.evaluate('names[0].upc()\x1b[D\x1b[D\t', '"ADA" : String')
            terminal.send('names[0] . upc ()' + '\x1b[D' * 3 + '\t')
            terminal.wait(lambda: 'names[0] . upcase ()' in terminal.display, 'keep spaces and existing arguments')
            terminal.evaluate('', '"ADA" : String')
            terminal.evaluate('names[0].emp?  ()' + '\x1b[D' * 5 + '\t', 'false : Boolean')
            terminal.send('enum State\rReady = "ready"\rDone = "done"\rend\r')
            terminal.evaluate('Sta\t::Re\t.raw_v\t', '"ready" : String')
            terminal.send('module Greeter\rdef self.greet(text: String): String\rreturn text\rend\rend\r')
            terminal.evaluate('Gree\t.gre\t"Ada")', '"Ada" : String')
            terminal.send('record Person\rdisplay_name: String\ryears: Integer\rend\r')
            terminal.evaluate('Per\t.n\tdisplay_n\t"Ada", yea\t2).display_name', '"Ada" : String')
            terminal.send('def greet(text: String, *, prefix: String): String\rreturn prefix + text\rend\r')
            terminal.evaluate('greet("Ada", pref\t"Hi ")', '"Hi Ada" : String')
            terminal.evaluate('salutation := "Hi "', 'String')
            terminal.evaluate('greet("Ada", prefix: salut\t)', '"Hi Ada" : String')
            terminal.evaluate('false ? "" : salut\t', '"Hi " : String')
            # A quoted Symbol stores its contents verbatim. The same
            # colon after a label or a conditional still allows completion.
            terminal.send('tag := :"#{salut\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'quoted Symbol')
            terminal.send('\x03')
            for literal, tail in [('tag := :Str', ''), ('[:salut', ']'), ('{salut', ': 1}'),
                                  ('{((salut', ')): 1}')]:
                terminal.send(literal + tail + '\x1b[D' * len(tail) + '\t')
                terminal.wait(lambda: 'no completions' in terminal.display, 'literal name ' + literal)
                terminal.send('\x03')
            terminal.evaluate('{name: salut\t}', '"Hi "')
            terminal.evaluate('tag := :salutation.upc\t', '"SALUTATION" : String')
            terminal.evaluate('false ? "" : "#{names[0].upc\t}"', '"ADA" : String')
            terminal.evaluate('{key: "#{names[0].upc\t}"}', '"ADA"')
            terminal.send('data: Byt?\x1b[D\t')
            terminal.wait(lambda: 'data: Bytes?' in terminal.display, 'nullable suffix')
            terminal.send('\x03')
            terminal.send('name.upc\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'no stale String methods')
            terminal.send('\x03')
            terminal.send('"name.upc\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'unfinished string')
            terminal.send('\x03')
            terminal.send('"literal \\#{names.first().upc\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'escaped interpolation')
            terminal.send('\x03')
            terminal.send('# names.first().upc\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'comment')
            terminal.send('\x03')
            for text in ('%q{put', '`put', '/put', '<<~SQL\nput'):
                terminal.send('\x1b[200~' + text + '\x1b[201~\t')
                terminal.wait(lambda: 'no completions' in terminal.display, 'literal contents ' + text)
                terminal.send('\x03')
            for text in ('"one\rput\t"', '%q{one\rput\t}', '<<~SQL\rput\t\rSQL', ':type /put/'):
                terminal.evaluate(text, 'error[TRBN')
            terminal.evaluate('name', '42 : Integer')
            terminal.finish()
        finally:
            terminal.close()


def project_import_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-project-imports-') as directory:
        root = Path(directory)
        (root / 'src').mkdir()
        (root / 'trbconfig.jsonc').write_text(json.dumps({'name': 'sample', 'sourceDir': 'src'}))
        (root / 'src/example.trb').write_text(
            'record Process\n\tname: String\nend\n\nrecord Math\n\ttitle: String\nend\n'
            '\ndef _hidden(): String\n\treturn "internal"\nend\n')
        terminal = Terminal(binary, root, color=False)
        try:
            terminal.send('import { Process } from exa\t')
            terminal.wait(lambda: 'from example' in terminal.display, 'project import path')
            terminal.send('\x03')
            terminal.evaluate('Process.ne\tna\t"Ada").na\t', '"Ada" : String')
            terminal.evaluate('Math.ne\tti\t"Numbers").ti\t', '"Numbers" : String')
            terminal.send('\x0c_hidd\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'skip private project functions')
            terminal.send('\x03')
            terminal.finish()
        finally:
            terminal.close()


def import_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-imports-') as directory:
        root = Path(directory)
        terminal = Terminal(binary, root, color=False)
        try:
            terminal.send('import trb/std/pa\t')
            terminal.wait(lambda: 'import trb/std/path' in terminal.display, 'bare import path')
            terminal.send('\x03\x0cimport { Date } from trb/std/ti\t')
            terminal.wait(lambda: 'import { Date } from trb/std/time' in terminal.display, 'named import path')
            terminal.send('\x03\x0cimport { Diges\t')
            terminal.wait(lambda: 'import { Digest' in terminal.display, 'name inside import')
            assert 'import trb/std/digest' not in terminal.display, terminal.display
            terminal.send('\x03\x0cimport { Date as Da\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'leave a local alias to its author')
            terminal.send('\x03')
            terminal.evaluate('mut calls := 1', '1 : Integer')
            terminal.send('calls += 1\r')
            for key in ['\x1b', '\x7f', '\x1b[3~']:
                terminal.send('\x0cDiges\t')
                terminal.wait(lambda: 'trb/std/digest' in terminal.display, 'visible import candidate')
                terminal.send(key)
                terminal.wait(lambda: 'trb/std/digest' not in terminal.display, 'cancel import')
                assert terminal.prompt + 'Diges' in terminal.display, terminal.display
                terminal.send('\x03')
            terminal.send('\x0c  Diges\t')
            terminal.wait(lambda: 'trb/std/digest' in terminal.display, 'whitespace around a selection')
            terminal.send('x')
            terminal.wait(lambda: terminal.prompt + '  Digesx' in terminal.display, 'ordinary text cancels')
            assert 'import trb/std/digest' not in terminal.display, terminal.display
            terminal.send('\x03\x0cfirst := Diges\t.sha256(data) + Diges\t')
            terminal.wait(lambda: ' + Digest' in terminal.display, 'same import twice')
            assert terminal.display.count('import trb/std/digest') == 1, terminal.display
            terminal.send('\x03\x0cDigest.sha25\t')
            terminal.wait(lambda: 'sha256(' in terminal.display, 'unfinished call')
            terminal.send('\x1f')
            terminal.wait(lambda: 'trb/std/digest' not in terminal.display, 'undo word and edit')
            assert terminal.prompt + 'Digest.sha25' in terminal.display
            terminal.send('\x03\x0cexpect_o\t(')
            terminal.wait(lambda: 'expect_ok(' in terminal.display, 'commit function with parenthesis')
            assert 'import { expect_ok } from trb/std/test' in terminal.display, terminal.display
            terminal.evaluate('Result<Integer, String>::Ok(42))', '42 : Integer')
            terminal.send('\x0cDiges\t\r')
            terminal.wait(lambda: terminal.prompt + 'import trb/std/digest' in terminal.display,
                          'confirm without submitting')
            terminal.send('\r')
            terminal.send('\x0cDigest.sha25\t')
            terminal.wait(lambda: 'Digest.sha256(' in terminal.display, 'retained import')
            assert 'import trb/std/digest' not in terminal.display, terminal.display
            for duplicate in ['import trb/std/diges', 'import { Diges']:
                terminal.send('\x03\x0c' + duplicate + '\t')
                terminal.wait(lambda: 'no completions' in terminal.display, 'skip already imported root')
            terminal.send('\x03')
            terminal.send('\x0cPath\t')
            terminal.wait(lambda: 'trb/std/path' in terminal.display, 'candidate path')
            terminal.send('.ne\t')
            terminal.wait(lambda: 'Path.new(' in terminal.display, 'continue an imported expression')
            assert 'import trb/std/path' in terminal.display, terminal.display
            terminal.evaluate('"docs").to_\t', '"docs" : String')
            terminal.send('\x0c:type IO.pu\t')
            terminal.wait(lambda: 'no completions' in terminal.display, 'no imports for type queries')
            terminal.send('\x03')
            terminal.evaluate('zero := 0', '0 : Integer')
            for suffix, error in [(' + "oops"', 'operator +'), (' / zero', 'division by zero')]:
                terminal.evaluate('Date.new(2025, 1, 2).ye\t' + suffix, error)
                terminal.evaluate(':type Date.new(2025, 1, 2)', 'unresolved record Date')
            terminal.send('\x0cstamp := Date.new(2025, 1, 2).ye\t')
            terminal.wait(lambda: 'year()' in terminal.display, 'complete through unimported class')
            assert 'import { Date } from trb/std/time' in terminal.display, terminal.display
            terminal.evaluate('', '2025 : Integer')
            terminal.evaluate('stamp', '2025 : Integer')
            terminal.evaluate('calls', '2 : Integer')
            terminal.evaluate(':reload', 'reloaded')
            terminal.evaluate('calls', '2 : Integer')
            terminal.evaluate('stamp', '2025 : Integer')
            terminal.send('import trb/std/process as Math\r')
            terminal.evaluate(':type Math.arg\t', 'Array<String>')
            terminal.finish()
        finally:
            terminal.close()


def native_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-detail-') as directory:
        root = Path(directory)
        terminal = Terminal(binary, root)
        try:
            terminal.send('\x1b[3~')  # Delete on an empty buffer must not mean EOF.
            terminal.evaluate('mut numbers := [1, 2]', '[1, 2] : Array<Integer>')
            terminal.evaluate('mut count:Int\t := 3', '3 : Integer')
            terminal.evaluate('numbers.size()\x1b[D\x1b[D\t', '2 : Integer')
            terminal.send('numbers.\t')
            terminal.wait(lambda: 'size(): Integer' in terminal.display, 'typed completion detail')
            terminal.send('\r')  # Accept the selected completion without evaluating it.
            terminal.evaluate('', '2 : Integer')
            terminal.send('numbers.\t\t')
            terminal.wait(lambda: 'push(value: Integer)' in terminal.display, 'cycle completion')
            terminal.send('\x03')
            terminal.send('record Point\rx: Integer\rend\r')
            terminal.pump()
            terminal.evaluate('mut point := Point.new(x: 3)', 'Point(x: 3) : Point')
            terminal.evaluate('point.x\t', '3 : Integer')

            terminal.send('\x12numbers')
            terminal.wait(lambda: 'reverse-search: numbers' in terminal.display, 'history search')
            terminal.send('\r')
            terminal.evaluate('', '2 : Integer')
            terminal.send('draft\x12absent\x07')
            terminal.wait(lambda: 'draft' in terminal.display, 'search cancellation restores draft')
            terminal.send('\x03')

            terminal.evaluate('puts("こんにちは😀")', 'こんにちは😀')
            terminal.evaluate('"Aあ😀"[1]', '"あ" : String')
            terminal.send('# 日本e\u0301')
            terminal.wait(lambda: '# 日本é' in terminal.display or '# 日本é' in terminal.display,
                          'Unicode display')
            assert terminal.screen.cursor.x == 17, ('Unicode cells', terminal.screen.cursor.x)
            terminal.send('\x7f')  # Delete base plus combining mark in one edit.
            assert terminal.screen.cursor.x == 16
            terminal.send('\x7f')  # Delete a wide glyph without deleting half of its UTF-8.
            assert terminal.screen.cursor.x == 14
            terminal.send('\x03')
            # Split inside code points across idle polls, including during
            # bracketed paste. A malformed prefix must leave the next key intact.
            for begin, end, text in [('', '', '漢'), ('\x1b[200~', '\x1b[201~', '💻')]:
                terminal.send('"' + begin)
                for byte in text.encode('utf-8'):
                    os.write(terminal.master, bytes([byte]))
                    terminal.pump(0.14)
                terminal.evaluate(end + '"', f'"{text}" : String')
            os.write(terminal.master, b'"\xe3' + '漢'.encode())
            terminal.evaluate('"', '"�漢" : String')
            os.write(terminal.master, b'"a\xe3\x1b[D')
            terminal.evaluate('x\x1b[C"', '"ax�" : String')
            os.write(terminal.master, b'"\xf0\x9f')
            terminal.pump(0.14)
            terminal.send('\x03')
            terminal.evaluate('2 + 3', '5 : Integer')

            # Check the submitted value as well as the screen. A terminal
            # emulator can normalize combining marks or cell widths.
            left, right, delete = '\x1b[D', '\x1b[C', '\x1b[3~'
            for revisit in ['\x1b[A\x1b[B', '\x10\x10\x0e\x0e', '\x12numbers\x07',
                            '\x12not-in-history\x07']:
                terminal.evaluate('"a🇯🇵b"' + left * 2 + revisit + 'x', '"a🇯🇵xb" : String')
            terminal.evaluate('"x👩\u200d💻"' + left + '\x12numbers\x07\x7f', '"x" : String')
            for cluster in ['か\u3099', '👍🏽', '🇯🇵', '👩\u200d💻', '👨\u200d👩\u200d👧',
                            '1\ufe0f\u20e3', 'क्ष', '\u1112\u1161\u11ab']:
                terminal.evaluate('"a' + cluster + '\x7f"', '"a" : String')
                terminal.evaluate('"a' + cluster + '"' + left * 2 + delete, '"a" : String')
                terminal.evaluate('"a' + cluster + '"' + left * 2 + right + '\x7f', '"a" : String')
                terminal.evaluate('"a' + cluster + '\x7f\x1f".size()', f'{1 + len(cluster)} : Integer')
            terminal.evaluate('"👩💻"' + left * 2 + '\u200d\x7f', '"" : String')
            terminal.evaluate('"🇯🇵🇨🇦\x7f".size()', '2 : Integer')
            terminal.evaluate('"a\u200db\x7f".size()', '2 : Integer')
            terminal.evaluate('"\x1b[200~👍🏽👩\u200d💻\x1b[201~\x7f".size()', '2 : Integer')
            terminal.evaluate('"か\u3099".upc\t.size()', '2 : Integer')

            terminal.send('123\x7f\x1f')  # Undo deletion.
            terminal.evaluate('', '123 : Integer')

            terminal.send('# ' + 'x' * 130)
            terminal.wait(lambda: terminal.screen.cursor.y > 0, 'wrapped input')
            fcntl.ioctl(terminal.master, termios.TIOCSWINSZ, struct.pack('HHHH', 18, 48, 0, 0))
            terminal.screen.resize(18, 48)
            os.kill(terminal.pid, signal.SIGWINCH)
            terminal.pump(0.4)
            terminal.send('\x01\x0b7\r')
            terminal.wait(lambda: '7 : Integer' in terminal.display, 'editing after resize')
            terminal.send('apples +')
            os.kill(terminal.pid, signal.SIGINT)
            terminal.pump()
            terminal.evaluate('missing_diagnostic_name', 'error[TRBN4003]: unresolved local missing_diagnostic_name')
            assert ': \x1b[38;2;255;88;116merror\x1b[0m[TRBN4003]:' in terminal.raw
            assert '\x1b[38;2;255;88;116m(trb):' not in terminal.raw
            terminal.evaluate('1 + 2', '3 : Integer')
            terminal.send('mut unfinished := "abc')
            terminal.wait(lambda: terminal.screen.buffer[terminal.screen.cursor.y][terminal.screen.cursor.x - 1].underscore,
                          'unfinished string highlighting')
            terminal.send('\x03')
            terminal.send('\x1b[200~puts("oversized must not execute")\n# ' + 'x' * 65536 + '\x1b[201~')
            terminal.wait(lambda: 'submission discarded' in terminal.display, 'oversized paste rejection', timeout=30)
            assert not re.search(r'^oversized must not execute\r?$', ANSI.sub('', terminal.raw), re.M)
            terminal.evaluate('1 + 2', '3 : Integer')
            terminal.finish()
            history = json.loads((root / 'history.json').read_text())
            assert ':quit' not in history
            assert all('\x1b' not in entry for entry in history)
        finally:
            terminal.close()
        terminal = Terminal(binary, root, color=False)
        try:
            terminal.send('1 + 2')
            terminal.wait(lambda: '1 + 2' in terminal.display, 'uncolored input')
            assert '\x1b[38;' not in terminal.raw and '\x1b[1;38;' not in terminal.raw
            terminal.evaluate('', '3 : Integer')
            terminal.evaluate('missing_diagnostic_name', '(trb):2: error[TRBN4003]:')
            assert '\x1b[38;' not in terminal.raw and '\x1b[1;38;' not in terminal.raw
            terminal.send('import { fail as cli_abort, run as cli_run } from trb/cli\r')
            terminal.send('cli_\t')
            terminal.wait(lambda: 'fail(message: String): Never' in terminal.display, 'terminal CLI operation')
            terminal.send('\t')
            terminal.wait(lambda: 'run<T>(*, name: String' in terminal.display, 'generic CLI parser')
            terminal.send('\x03')
            terminal.finish()
        finally:
            terminal.close()

        terminal = Terminal(binary, root)
        try:
            terminal.send('incomplete input')
            os.kill(terminal.pid, signal.SIGTERM)
            terminal.exited(143)
        finally:
            terminal.close()


def interpolation_scenarios(binary):
    with tempfile.TemporaryDirectory(prefix='native-repl-interpolation-') as directory:
        root = Path(directory)
        for color in (True, False):
            terminal = Terminal(binary, root, color=color)
            try:
                if not color:
                    terminal.send('\x1b[A')
                    terminal.wait(lambda: r'puts("literal \#{missing}")' in terminal.display,
                                  'escaped interpolation history round trip')
                    terminal.send('\x03')
                terminal.evaluate('s := "abc"', '"abc" : String')
                source = 'puts("hello #{s}")'
                terminal.send(source)
                terminal.wait(lambda: source in terminal.display, 'interpolation input')
                line = terminal.screen.buffer[terminal.screen.cursor.y]
                start = terminal.screen.cursor.x - len(source)
                if color:
                    assert line[start + 6].fg == 'c5e478', ('literal text', line[start + 6])
                    assert line[start + 12].fg == 'c678dd', ('interpolation delimiter', line[start + 12])
                    assert line[start + 14].fg != line[start + 6].fg, ('embedded expression', line[start + 14])
                else:
                    assert '\x1b[38;' not in terminal.raw and '\x1b[1;38;' not in terminal.raw
                terminal.evaluate('', 'hello abc')
                terminal.send('puts("hello #{s')
                terminal.send('}")')
                terminal.evaluate('', 'hello abc')
                terminal.evaluate('puts("#{"nested"}")', 'nested')
                source = r'puts("literal \#{missing}")'
                terminal.send(source)
                terminal.wait(lambda: source in terminal.display, 'escaped interpolation input')
                if color:
                    line = terminal.screen.buffer[terminal.screen.cursor.y]
                    start = terminal.screen.cursor.x - len(source)
                    assert line[start + 6].fg == line[start + source.index('#')].fg
                    assert line[start + 6].fg == line[start + source.index('missing')].fg
                terminal.evaluate('', 'literal #{missing}')
                terminal.finish()
            finally:
                terminal.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=lambda path: Path(path).resolve())
    parser.add_argument('--reference', type=lambda path: Path(path).resolve())
    arguments = parser.parse_args()
    subprocess.run([sys.executable, str(Path(__file__).with_name("unicode-grapheme-data.py")),
                    "--check", "--test", str(arguments.binary)], check=True)
    shared_scenarios(arguments.binary)
    indentation_scenarios(arguments.binary)
    member_scenarios(arguments.binary)
    import_scenarios(arguments.binary)
    project_import_scenarios(arguments.binary)
    native_scenarios(arguments.binary)
    interpolation_scenarios(arguments.binary)
    if arguments.reference:
        shared_scenarios(arguments.reference, reference=True)
    print('REPL screen, editing, completion, Unicode and terminal restoration checks passed')
