"""Local, disposable MySQL server and explicit test-only roots."""
from contextlib import contextmanager
import os
import re
import secrets
import subprocess
import time


def output(*args, env=None, stdin=None):
    return subprocess.run(args, env=env, input=stdin, check=True, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90).stdout.strip()


def certificates(root):
    public = root / 'server'
    public.mkdir()
    # The parent temporary directory is private. Mount only the server credentials.
    def openssl(*args):
        subprocess.run(['openssl', *args], check=True, stderr=subprocess.PIPE, timeout=30)

    for name in ('ca', 'untrusted'):
        openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-subj', '/CN=' + name, '-addext', 'basicConstraints=critical,CA:TRUE',
                '-keyout', root / (name + '.key'), '-out', root / (name + '.pem'))
    openssl('req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=127.0.0.1',
            '-keyout', public / 'server.key', '-out', root / 'server.csr')
    (root / 'extensions').write_text('subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n')
    openssl('x509', '-req', '-days', '1', '-in', root / 'server.csr', '-CA', root / 'ca.pem',
            '-CAkey', root / 'ca.key', '-set_serial', '2', '-extfile', root / 'extensions',
            '-out', public / 'server.pem')
    (public / 'ca.pem').write_bytes((root / 'ca.pem').read_bytes())
    for item in public.iterdir():
        item.chmod(0o644)
    public.chmod(0o755)
    return public


@contextmanager
def database(root, image):
    public = certificates(root)
    password = secrets.token_hex(24)
    admin = secrets.token_hex(24)
    server = output('docker', 'run', '--rm', '--detach', '--pull=missing', '--tmpfs', '/var/lib/mysql',
                    '-p', '127.0.0.1::3306', '-v', f'{public}:/certs:ro',
                    '-e', 'MYSQL_ROOT_PASSWORD', image, '--max-connections=32',
                    '--require-secure-transport=ON', '--ssl-ca=/certs/ca.pem',
                    '--ssl-key=/certs/server.key', '--ssl-cert=/certs/server.pem',
                    env=dict(os.environ, MYSQL_ROOT_PASSWORD=admin))

    def sql(statement):
        return output('docker', 'exec', '-i', '-e', 'MYSQL_PWD', server,
                      'mysql', '-N', '-B', '-uroot', stdin=statement,
                      env=dict(os.environ, MYSQL_PWD=admin))

    try:
        address = output('docker', 'port', server, '3306/tcp')
        if not re.fullmatch(r'127\.0\.0\.1:\d+', address):
            raise RuntimeError('server port must be local')
        for _ in range(90):
            try:
                if sql('SELECT VERSION(), @@max_connections, @@skip_networking') == '8.4.13\t32\t0':
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('MySQL fixture did not become ready')
        sql('CREATE DATABASE sample; CREATE TABLE sample.effects (n INT) ENGINE=InnoDB;'
            'CREATE TABLE sample.isolated (id INT PRIMARY KEY) ENGINE=InnoDB;')
        create = ("CREATE USER 'probe'@'%' IDENTIFIED WITH caching_sha2_password BY '"
                  + password + "' REQUIRE SSL; GRANT SELECT,INSERT,DELETE ON sample.* TO 'probe'@'%';")
        sql(create)
        yield sql, {'PROBE_PASSWORD': password, 'PROBE_PORT': address.split(':')[1],
                    'PROBE_CA': str(root / 'ca.pem'), 'PROBE_UNTRUSTED_CA': str(root / 'untrusted.pem')}
    finally:
        output('docker', 'stop', '--time', '15', server)
        if output('docker', 'ps', '-aq', '--filter', 'id=' + server):
            raise RuntimeError('fixture cleanup incomplete')


def no_sessions(sql):
    for _ in range(100):
        count = sql("SELECT COUNT(*) FROM performance_schema.threads WHERE PROCESSLIST_USER='probe'")
        if count == '0':
            return
        time.sleep(0.05)
    raise RuntimeError('test sessions remain open')
