# MySQL connector evaluation

[Task 1401](https://github.com/type-rb/type-rb-native/issues/1401) evaluates a
candidate for [M6](decisions/0086-production-web-application-path.md). The
compiler, runtime and application archives do not use this client. The C probe
exercises only the public connector interface. It has no TypeRB entry points.

## Run the 15 groups

Run on Darwin arm64, Linux arm64 or Linux amd64 with Docker, Python 3.12 or
later, a C compiler, Perl, Make, CMake and the OpenSSL CLI. Linux needs
`patchelf`. macOS needs the command line developer tools and an OpenSSL CLI
with `req -addext`. The fixture publishes a random loopback port and uses a
temporary data directory in memory. Run from the repository root with
`TARGET` set to `darwin-arm64`, `linux-arm64` or `linux-amd64`.

```sh
(
  set -eu
  stage=$(mktemp -d)
  trap 'rm -rf "$stage"' EXIT
  python3 -B tools/mysql-connector-spike.py --prepare \
    --target "$TARGET" --connector-build "$stage/build" --tls-prefix "$stage/tls" \
    --server-image mysql@sha256:32e5836cf9530d670b55a27114f647c7d6bca27efacb87b47f83b41e7362c378 \
    --report "$stage/report.json"
  cat "$stage/report.json"
)
```

The [builder](../tools/mysql/build.py) checks both source archives against
SHA-256 pins. It builds Connector/C 3.4.12 as a shared library with the
`caching_sha2_password` plugin compiled into it. The separate shared TLS
profile uses the existing OpenSSL 3.5.9 source pin. A fixed installation
prefix and staged install keep temporary paths out of the relocated libraries.
The probe initializes OpenSSL with `OPENSSL_INIT_NO_LOAD_CONFIG` and selects
an explicit test CA. The static Native CLI profile stays separate.

| Groups | Observation |
| --- | --- |
| 1–3 | The original library establishes two encrypted connections. A separate replacement build marks full and cached authentication branches after a password change. Only the branch names are recorded. |
| 4–5 | Both an untrusted root and a mismatched host must produce a TLS error. |
| 6–7 | Bind 65,535 parameters as nulls, empty strings and distinct integers. Verify integer order, multiple rows and a subsequent command. |
| 8–10 | Interrupt an outstanding insert at 250 ms for the two autocommit controls and 100 ms in a transaction. Both prepared calls use the same connector execution primitive. The query control also checks the absence of result metadata. Return within 500 ms, reject reuse and check effects in a fresh session. |
| 11–13 | Close a statement with unread rows and check the copied value. Check statement invalidation after connection close. Disconnect a live session and require ping and query failure without reconnecting. |
| 14 | Run three cohorts with 32 simultaneous transactions each. Verify distinct sessions, independent reads and rollback, with zero test sessions before and after each cohort. |
| 15 | Move the bundle, verify the loaded images, replace the shared client for the branch observation, restore the original files and ping again. Record binary and license file digests and sizes. |

## Cancellation and ownership

The [manual](https://github.com/mariadb-corporation/mariadb-connector-c/blob/660ebb9518d6aad20d2aa09386909880a3d6ae06/man/mariadb_cancel.3)
describes zero as success. The pinned [socket implementation](https://github.com/mariadb-corporation/mariadb-connector-c/blob/660ebb9518d6aad20d2aa09386909880a3d6ae06/plugins/pvio/pvio_socket.c#L972-L985)
returns -1 after shutdown. A check that required zero failed on Darwin arm64.
The report preserves the return code separately. The probe requires the
outstanding operation to terminate with a lost connection, a failed ping,
and no committed transaction row. The two autocommit controls can each
leave one row after cancellation. Do not retry a write on this signal.

For a future adapter, keep cancellation state with the operation, discard
the interrupted connection and keep rows alive independently of a closed
statement. This probe does not establish the adapter's lifetime semantics.
The [Go driver controls](https://github.com/type-rb/type-rb-native/issues/1401)
retain two stock concurrency failures with a 32-session limit. Their
supplemental cleanup experiment remains separate from group 14.

## Remaining work

A passing report covers the isolated candidate on its named host. Adopting a
provider still requires a decision on the cancellation contract, shared TLS
integration across consumers, normalized connection options, deployment and
redistribution review, and the full MySQL ORM suite. No production database,
credential, test key or distributable archive is required or retained.
