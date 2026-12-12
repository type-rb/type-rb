"""Build and relocate a probe and three shared objects. Never install the candidate."""
from pathlib import Path
import re
import shutil
from subprocess import check_output

from .build import command, digest, host, connector

DARWIN = host().startswith('darwin')
SUFFIX = '.3.dylib' if DARWIN else '.so.3'
CLIENT, SSL, CRYPTO = [f'lib{name}{SUFFIX}' for name in ('mariadb', 'ssl', 'crypto')]


def relocate(path):
    if not DARWIN:
        command('patchelf', '--set-rpath', '$ORIGIN', path)
        return
    names = check_output(['otool', '-L', path], text=True).splitlines()[1:]
    args = []
    if path.name != 'probe':
        args.extend(['-id', '@loader_path/' + path.name])
        names = names[1:]
    for line in names:
        name = line.strip().split(' (compatibility')[0]
        if Path(name).name in (CLIENT, SSL, CRYPTO):
            args.extend(['-change', name, '@loader_path/' + Path(name).name])
        elif not name.startswith(('/usr/lib/', '/System/Library/')):
            raise ValueError('unexpected dependency ' + name)
    if args:
        command('install_name_tool', *args, path)
        command('codesign', '--force', '-s', '-', path)


def package(root, source, build, tls, license_file):
    stage = root / 'stage'
    stage.mkdir()
    for path in [build / 'libmariadb' / CLIENT, tls / 'lib' / SSL, tls / 'lib' / CRYPTO]:
        shutil.copyfile(path, stage / path.name)
    command('cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', build / 'include',
            '-I', source / 'include', '-I', tls / 'include',
            Path(__file__).with_name('connector_probe.c'), '-o', stage / 'probe',
            stage / CLIENT, stage / SSL, stage / CRYPTO)
    for binary in stage.iterdir():
        relocate(binary)
        for directory in (source, build, tls):
            if str(directory).encode() in binary.read_bytes():
                raise ValueError(f'build path in {binary.name}')
    for src, dest in [(source / 'COPYING.LIB', 'connector-LGPL-2.1'),
                      (source / 'external/zlib/LICENSE', 'zlib-LICENSE'),
                      (license_file, 'openssl-LICENSE')]:
        shutil.copyfile(src, stage / dest)
    moved = root / 'relocated bundle'
    stage.rename(moved)
    return moved


def record(bundle):
    return {p.name: {'bytes': p.stat().st_size, 'sha256': digest(p)} for p in sorted(bundle.iterdir())}


def trace_library(root, source, tls):
    # The separate test build exposes only the two control-flow branches.
    # It never records packet contents, connection strings or account information.
    copy = root / 'auth-source'
    shutil.copytree(source, copy)
    plugin = copy / 'plugins/auth/caching_sha2_pw.c'
    code = plugin.read_text()
    for label, marker in [('CACHED_LOGIN_SUCCEEDED', 'cached'), ('RSA_LOGIN_REQUIRED', 'full')]:
        anchor = 'case ' + label + ':'
        if code.count(anchor) != 1:
            raise ValueError('new plugin control flow requires review')
        code = code.replace(anchor, anchor + f'\n      puts("auth={marker}");')
    plugin.write_text('#include <stdio.h>\n' + code)
    build = root / 'auth-build'
    connector(copy, build, tls)
    binary = build / 'libmariadb' / CLIENT
    relocate(binary)
    return binary


def verify_loader(bundle, log):
    matches = {p: set() for p in (CLIENT, SSL, CRYPTO)}
    for line in log.splitlines():
        # DYLD_PRINT_LIBRARIES reports loaded images. LD_DEBUG also lists
        # unsuccessful search candidates, which are not loader identities.
        if not DARWIN and 'calling init: ' not in line:
            continue
        if re.search(r'/(lib(ssl|crypto|mariadb)[^/]*|caching_sha2_password[^/]*)$', line.strip()):
            if not line.strip().endswith(tuple('/' + name for name in matches)):
                raise ValueError('additional dependency image loaded')
        for name in matches:
            if line.strip().endswith('/' + name):
                start = re.search(r'/.*', line)
                matches[name].add(Path(start.group().strip()).resolve())
    for name, paths in matches.items():
        if paths != {bundle.resolve() / name}:
            raise ValueError(f'unexpected loaded image for {name}: {paths}')
    return sorted(matches)
