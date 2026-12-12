"""Build a temporary shared TLS profile for the Connector/C evaluation."""
from hashlib import file_digest
import json
from pathlib import Path
import platform
import tempfile
import subprocess
import tarfile
import urllib.request

TOOLS = Path(__file__).resolve().parents[1]
TLS = json.loads((TOOLS / 'crypto-dependencies.json').read_text())['openssl']
COMMIT = '660ebb9518d6aad20d2aa09386909880a3d6ae06'
CONNECTOR = {
    'version': '3.4.12', 'commit': COMMIT,
    'url': f'https://codeload.github.com/mariadb-corporation/mariadb-connector-c/tar.gz/{COMMIT}',
    'sha256': '889fde2a7e9bff3814871e37c260b35a9aa15878d554299b4525bff76187309a',
    'root': 'mariadb-connector-c-' + COMMIT,
}
TARGETS = {'darwin-arm64': 'darwin64-arm64-cc', 'linux-arm64': 'linux-aarch64',
           'linux-amd64': 'linux-x86_64'}
IMAGE = 'mysql@sha256:32e5836cf9530d670b55a27114f647c7d6bca27efacb87b47f83b41e7362c378'
# Stage the libraries with DESTDIR so no build-host prefix survives.
PREFIX = '/trbn/mysql'
TLS_FLAGS = ['shared', 'no-tests', 'no-legacy', 'no-engine', '--prefix=' + PREFIX,
             '--openssldir=' + PREFIX + '/no-configuration', '--libdir=lib']
FLAGS = {
    'CMAKE_INSTALL_PREFIX': PREFIX, 'CMAKE_BUILD_TYPE': 'Release', 'WITH_SSL': 'OPENSSL', 'OPENSSL_USE_STATIC_LIBS': 'OFF',
    'DEFAULT_SSL_VERIFY_SERVER_CERT': 'ON', 'CLIENT_PLUGIN_CACHING_SHA2_PASSWORD': 'STATIC',
    'WITH_CURL': 'OFF', 'WITH_UNIT_TESTS': 'OFF', 'WITH_EXTERNAL_ZLIB': 'OFF',
}


def host():
    cpu = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'amd64'}[platform.machine()]
    return platform.system().lower() + '-' + cpu


def digest(path):
    with path.open('rb') as file:
        return file_digest(file, 'sha256').hexdigest()


def extract(parent, pin):
    archive = parent / (pin['root'] + '.tar.gz')
    with urllib.request.urlopen(pin['url'], timeout=90) as response:
        data = response.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise ValueError('oversized source')
    archive.write_bytes(data)
    if digest(archive) != pin['sha256']:
        raise ValueError('source digest mismatch')
    with tarfile.open(archive) as package:
        package.extractall(parent, filter='data')
    return parent / pin['root']


def command(*arguments, cwd=None):
    subprocess.run(arguments, cwd=cwd, check=True, timeout=1200)


def connector(source, build, tls):
    command('cmake', '-S', source, '-B', build, f'-DCMAKE_C_FLAGS=-ffile-prefix-map={source}=.',
            f'-DOPENSSL_ROOT_DIR={tls}', *(f'-D{k}={v}' for k, v in FLAGS.items()))
    command('cmake', '--build', build, '--target', 'libmariadb', '--parallel', '2')


def prepare(build, tls, target):
    if build.exists() or tls.exists():
        raise ValueError('use new build and TLS directories')
    inputs = build.parent / 'sources'
    inputs.mkdir()
    openssl = extract(inputs, TLS)
    source = extract(inputs, CONNECTOR)
    command('./Configure', TARGETS[target], *TLS_FLAGS, cwd=openssl)
    command('make', '-j2', cwd=openssl)
    with tempfile.TemporaryDirectory(dir=tls.parent) as stage:
        command('make', 'install_sw', 'DESTDIR=' + stage, cwd=openssl)
        (Path(stage) / PREFIX.lstrip('/')).rename(tls)
    connector(source, build, tls)


def settings(build, tls):
    cache = {}
    for line in (build / 'CMakeCache.txt').read_text().splitlines():
        if '=' in line and not line.startswith(('#', '//')):
            key, value = line.split('=', 1)
            cache[key.split(':')[0]] = value
    for key, value in dict(FLAGS, OPENSSL_ROOT_DIR=str(tls)).items():
        if cache.get(key) != value:
            raise ValueError(f'unexpected build option {key}')
    for key in ('OPENSSL_CRYPTO_LIBRARY', 'OPENSSL_SSL_LIBRARY'):
        item = Path(cache[key]).resolve()
        if item.parent != tls / 'lib' or item.suffix == '.a':
            raise ValueError(f'wrong shared TLS dependency {item.name}')
    source = Path(cache['CMAKE_HOME_DIRECTORY'])
    version = (build / 'include' / 'mariadb_version.h').read_text().splitlines()
    if source.name != CONNECTOR['root'] or '#define MARIADB_PACKAGE_VERSION "3.4.12"' not in version:
        raise ValueError('unexpected connector source version')
    for pin in (CONNECTOR, TLS):
        if digest(source.parent / (pin['root'] + '.tar.gz')) != pin['sha256']:
            raise ValueError('unexpected source digest')
    return source
