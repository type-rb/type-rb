"""Reuse only qualified static libraries in the PR network job."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from network_artifacts import target_name, verify

TOOLS = Path(__file__).resolve().parent
FAMILIES = ('crypto', 'compression', 'oidc', 'sqlite')
INPUTS = [TOOLS / name for name in (
    'network_artifacts.py', 'ci_archive_cache.py', 'source_download.py',
    '../.github/actions/ci-network/action.yml',
    *(f'{family}-dependencies.json' for family in FAMILIES),
    *(f'build-{family}-dependencies.py' for family in FAMILIES),
)]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=10).strip()


def key():
    """Only hosted images with an identifiable toolchain are eligible."""
    try:
        image = [os.environ[k] for k in ('ImageOS', 'ImageVersion', 'RUNNER_ARCH')]
        if not all(image) or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
            return ''
        target = target_name()
        tools = {}
        for name in ('cc', 'c++', 'cmake', 'perl', 'make', 'ar', 'ranlib', 'ld', 'as'):
            path = Path(shutil.which(name)).resolve()
            tools[name] = [str(path), digest(path)]
        versions = [command(tool, '--version') for tool in ('cc', 'c++', 'cmake', 'make', 'perl')]
        if target.startswith('darwin-'):
            versions.extend([command('xcode-select', '-p'), command('xcrun', '--show-sdk-path'),
                             command('xcrun', '--show-sdk-build-version'), command('sw_vers', '-buildVersion')])
            for tool in ('clang', 'ar', 'ld', 'as'):
                tools['sdk-' + tool] = digest(Path(command('xcrun', '--find', tool)))
        else:
            versions.append(command('dpkg-query', '-W', 'libc6-dev', 'linux-libc-dev', 'binutils'))
        if not all(versions):
            return ''
        env = {k: os.environ.get(k) for k in (
            'CC', 'CXX', 'AR', 'AS', 'LD', 'NM', 'RANLIB', 'SDKROOT', 'DEVELOPER_DIR',
            'MACOSX_DEPLOYMENT_TARGET', 'ARCHFLAGS', 'CFLAGS', 'CXXFLAGS', 'CPPFLAGS', 'LDFLAGS',
            'CPATH', 'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH', 'LIBS', 'MAKEFLAGS',
            'CMAKE_GENERATOR', 'CMAKE_PREFIX_PATH', 'CMAKE_TOOLCHAIN_FILE', 'PKG_CONFIG_PATH',
            'OBJC_INCLUDE_PATH', 'DYLD_LIBRARY_PATH', 'LD_LIBRARY_PATH', 'PKG_CONFIG_LIBDIR',
            'COMPILER_PATH', 'GCC_EXEC_PREFIX', 'ZERO_AR_DATE', 'SOURCE_DATE_EPOCH',
        )}
        if any(env[k] for k in ('CC', 'CXX', 'AR', 'AS', 'LD', 'NM', 'RANLIB', 'CMAKE_TOOLCHAIN_FILE')):
            return ''
        inputs = [image, target, platform.machine(), platform.release(), tools, versions, env,
                  [digest(path) for path in INPUTS]]
        return 'native-static-' + target + '-' + hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return ''


def inventory(root):
    records = {}
    for family in FAMILIES:
        directory = root / family
        record = directory / (family + '-build.json')
        if directory.is_symlink() or not record.is_file() or record.is_symlink() or record.stat().st_size > 128 * 1024:
            raise ValueError('unexpected build record')
        receipt = verify(directory, target_name(), family)
        if (receipt['builder_sha256'] != digest(TOOLS / f'build-{family}-dependencies.py') or
                receipt['artifact_tool_sha256'] != digest(TOOLS / 'network_artifacts.py') or
                receipt['cc'] != command('cc', '--version').splitlines()[0]):
            raise ValueError('build inputs changed')
        records[family] = digest(record)
    return records


def validate(root, expected):
    manifest = root / 'inputs.json'
    if root.is_symlink() or not manifest.is_file() or manifest.is_symlink() or manifest.stat().st_size > 4096:
        raise ValueError('invalid cache manifest')
    if not expected or json.loads(manifest.read_bytes()) != {'key': expected, 'records': inventory(root)}:
        raise ValueError('archive cache differs')


def candidate(family, crypto=None):
    """The job sets the key only on an exact restore. Never restore on main."""
    expected = os.environ.get('TRBN_PR_ARCHIVE_KEY')
    if not expected or os.environ.get('GITHUB_EVENT_NAME') != 'pull_request':
        return None
    try:
        root = Path(os.environ['RUNNER_TEMP']) / 'qualified-static'
        if expected != key():
            return None
        validate(root, expected)
        if family == 'oidc':
            config = verify(root / family, target_name(), family)['configuration']
            if (config['crypto_libraries'] != crypto['libraries'] or
                    config['crypto_configuration'] != crypto['configuration']):
                return None
    except (KeyError, TypeError, AttributeError, IndexError, OSError, ValueError, RecursionError, subprocess.SubprocessError):
        print('Ignoring unverified static archives', file=sys.stderr)
        return None
    print('Reusing verified static archives for ' + family, file=sys.stderr)
    return root / family


def finish(temp, expected, event):
    if not expected or key() != expected or os.environ['GITHUB_REF'] != 'refs/heads/main':
        raise ValueError('cache inputs changed during the build')
    root = temp / 'qualified-static'
    if event == 'push':
        root.mkdir()
        for family in FAMILIES:
            shutil.copytree(temp / family, root / family)
        (root / 'inputs.json').write_text(json.dumps({'key': expected, 'records': inventory(root)}))
    elif event == 'schedule':
        validate(root, expected)
        for family in FAMILIES:
            fresh = verify(temp / family, target_name(), family)
            cached = verify(root / family, target_name(), family)
            if fresh['files'] != cached['files']:
                raise ValueError('cold build differs from cached ' + family)
    else:
        raise ValueError('unexpected archive producer')


if __name__ == '__main__':
    if sys.argv[1:] == ['key']:
        print('key=' + key())
    elif sys.argv[1:] == ['finish']:
        finish(Path(os.environ['RUNNER_TEMP']), os.environ['ARCHIVE_KEY'], os.environ['GITHUB_EVENT_NAME'])
    else:
        raise SystemExit('expected key or finish')
