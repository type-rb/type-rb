"""Run the same interruption cases in the full CLI suite and on focused hosts."""

import argparse
import errno
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import tempfile
import time


def verify_run_interrupt(binary, root, env):
    hello = root / 'hello world.trb'
    hello.write_text('def main()\nputs("program ready")\nwhile true\nend\nend\n')
    child = subprocess.Popen([str(binary), 'run', str(hello)], cwd=root, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert select.select([child.stdout], [], [], 20)[0], 'program did not start'
        assert child.stdout.readline() == 'program ready\n'
        child.send_signal(signal.SIGINT)
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 130, (child.returncode, stdout, stderr)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()


def verify_terminal(binary, root, env, version):
    # A controlling terminal exercises native editing, tab completion, history and SIGINT.
    pid, descriptor = pty.fork()
    if pid == 0:
        os.chdir(root)
        os.execve(binary, [str(binary)], env)
    pending = b''

    def expect(needle, timeout=15):
        nonlocal pending
        end = time.monotonic() + timeout
        target = needle.encode()
        while target not in pending:
            assert time.monotonic() < end, (needle, pending.decode(errors='replace'))
            if select.select([descriptor], [], [], 0.2)[0]:
                try:
                    part = os.read(descriptor, 65536)
                except OSError as error:
                    if error.errno == errno.EIO:
                        part = b''
                    else:
                        raise
                assert part, ('terminal exited', pending)
                pending += part
        before, pending = pending.split(target, 1)
        return before.decode(errors='replace')

    def send(text):
        os.write(descriptor, text.encode())

    try:
        expect(f'TypeRB Native {version} - development REPL (trb)\r\n')
        expect('trbn:trb> ')
        send('mut apples := 4\n')
        expect('4 : Integer')
        expect('trbn:trb> ')
        send('app\t\n')
        expect('4 : Integer')
        expect('trbn:trb> ')
        send('\x1b[A\n')
        expect('4 : Integer')
        expect('trbn:trb> ')
        send('import { Header } from trb/http\n')
        expect('trbn:trb> ')
        send('header := Header.new(name: "x", value: "kept")\n')
        expect('Header(name: "x", value: "kept") : Header')
        expect('trbn:trb> ')
        send('header.val\t\n')
        expect('"kept" : String')
        expect('trbn:trb> ')
        send('if true\n')
        expect('...> ')
        send('puts("loop started")\nwhile true\nend\nend\n')
        expect('loop started\r\n')
        send('\x03')
        expect('Interrupted')
        expect('trbn:trb> ')
        send('apples\n')
        expect('4 : Integer')
        expect('trbn:trb> ')
        send('apples +')
        expect('apples +')
        send('\x03')
        expect('trbn:trb> ')
        send('apples\n')
        expect('4 : Integer')
        expect('trbn:trb> ')
        send(':quit\n')
        deadline = time.monotonic() + 10
        while True:
            waited, status = os.waitpid(pid, os.WNOHANG)
            if waited:
                assert os.waitstatus_to_exitcode(status) == 0
                pid = 0
                break
            if select.select([descriptor], [], [], 0)[0]:
                try:
                    pending += os.read(descriptor, 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
            assert time.monotonic() < deadline, ('REPL did not exit', pending)
            time.sleep(0.02)
    finally:
        os.close(descriptor)
        if pid:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    history = json.loads((root / 'history.json').read_text())
    assert 'mut apples := 4' in history
    assert 'if true\n  puts("loop started")\n  while true\n  end\nend' in history


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=Path)
    binary = parser.parse_args().binary.resolve(strict=True)
    version = (Path(__file__).resolve().parent.parent / 'NATIVE_VERSION').read_text().strip()
    with tempfile.TemporaryDirectory(prefix='native cli ') as temporary:
        root = Path(temporary)
        env = dict(os.environ, TRBN_HISTORY=str(root / 'history.json'), TERM='xterm', NO_COLOR='1')
        verify_run_interrupt(binary, root, env)
        verify_terminal(binary, root, env, version)
    print('Native run and terminal interruptions passed')
