#!/usr/bin/env python3
"""Evaluate the dynamic MySQL candidate without adding a Native application dependency."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from mysql import build, bundle, fixture


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def qualify(root, source, out, tls, license_file, evidence):
    binary = bundle.package(root, source, out, tls, license_file)
    evidence['files'] = bundle.record(binary)
    completed = evidence['passedGroups'] = []

    with fixture.database(root, build.IMAGE) as (sql, options):
        def run(mode):
            env = dict(options, PATH='/usr/bin:/bin', HOME=str(root), LC_ALL='C',
                       OPENSSL_CONF=str(root / 'missing.cnf'), OPENSSL_MODULES=str(root / 'no-modules'))
            env['DYLD_PRINT_LIBRARIES' if bundle.DARWIN else 'LD_DEBUG'] = '1' if bundle.DARWIN else 'libs'
            proc = subprocess.run([binary / 'probe', mode], env=env, cwd=binary,
                                  capture_output=True, text=True, timeout=60)
            if proc.returncode:
                errors = [line for line in proc.stderr.splitlines()
                          if 'probe line' in line or 'connect error' in line]
                raise RuntimeError(f'{mode} exit {proc.returncode}: {errors}')
            evidence['images'] = bundle.verify_loader(binary, proc.stderr)
            print(mode, proc.stdout.strip(), flush=True)
            return proc.stdout.splitlines()

        auth = run('auth')
        require(len(auth) == 2 and all(x.startswith('cipher=') for x in auth), 'missing TLS')
        evidence['tls'] = auth
        completed.append(3)
        run('tls')
        completed.extend([4, 5])
        run('prepared')
        completed.extend([6, 7, 11])
        evidence['cancellation'] = {}
        for group, mode in [(8, 'exec'), (9, 'query'), (10, 'transaction')]:
            evidence['cancellation'][mode] = run(mode)
            completed.append(group)
        run('closed')
        run('disconnect')
        completed.extend([12, 13])
        for _ in range(3):
            fixture.no_sessions(sql)
            require(run('cohort') == ['distinct_sessions=32'], 'missing cohort')
            fixture.no_sessions(sql)
            require(sql('SELECT COUNT(*) FROM sample.isolated') == '0', 'rollback failed')
        completed.append(14)
        run('ping')
        # Substitute the observed client in the relocated bundle, with a new
        # account password to invalidate the server's authentication cache.
        alternate = bundle.trace_library(root, source, tls)
        client = binary / bundle.CLIENT
        original = root / 'original'
        client.rename(original)
        try:
            shutil.copyfile(alternate, client)
            options['PROBE_PASSWORD'] = os.urandom(24).hex()
            sql("ALTER USER 'probe'@'%' IDENTIFIED WITH caching_sha2_password BY '"
                + options['PROBE_PASSWORD'] + "' REQUIRE SSL;")
            marked = [x for x in run('auth') if x.startswith('auth=')]
            require(marked == ['auth=full', 'auth=cached'], 'missing authentication evidence')
            evidence['auth'] = marked
            completed.extend([1, 2])
        finally:
            original.replace(client)
        require(bundle.record(binary) == evidence['files'], 'unexpected bundle changes')
        run('ping')
        fixture.no_sessions(sql)
        completed.append(15)
    completed.sort()
    require(completed == list(range(1, 16)), 'incomplete qualification')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', choices=build.TARGETS, required=True)
    parser.add_argument('--connector-build', type=Path, required=True)
    parser.add_argument('--tls-prefix', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--prepare', action='store_true', help='build pinned sources in new directories')
    args = parser.parse_args()
    require(args.target == build.host(), 'run on the selected host')
    require(args.server_image == build.IMAGE, 'expected the pinned server')
    out, tls = args.connector_build.resolve(), args.tls_prefix.resolve()
    evidence = {'target': args.target, 'server': args.server_image, 'connector': build.CONNECTOR,
                'openssl': build.TLS, 'cmake': build.FLAGS, 'tlsFlags': build.TLS_FLAGS,
                'success': False}
    evidence['toolchain'] = {
        name: fixture.output(*cmd).splitlines()[0]
        for name, cmd in [('cc', ['cc', '--version']), ('cmake', ['cmake', '--version']),
                          ('docker', ['docker', '--version']), ('testCA', ['openssl', 'version'])]
    }
    try:
        if args.prepare:
            build.prepare(out, tls, args.target)
        source = build.settings(out, tls)
        license_file = source.parent / build.TLS['root'] / 'LICENSE.txt'
        with TemporaryDirectory(prefix='mysql-qualification-') as work:
            qualify(Path(work), source, out, tls, license_file, evidence)
        evidence['success'] = True
    finally:
        args.report.write_text(json.dumps(evidence, indent=2) + '\n')


if __name__ == '__main__':
    main()
