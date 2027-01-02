#!/bin/sh
# Run the local checks selected for the current working tree. The PR
# workflow never reads or trusts local results. Keep at most two independent
# preflight steps active at a time.
#
# usage: tools/preflight.sh /path/to/pinned/trb [--full]
#
# Build the pinned reference once from a clean checkout at TYPE_RB_REVISION:
#   python3 tools/build-reference.py /path/to/type-rb "$TMPDIR/trb"
# TYPE_RB_CHECKOUT points to a reference Git checkout containing TYPE_RB_REVISION
# for the authoritative official-source comparison (defaults to .type-rb).
# --full runs every local stage, including reference language fixtures
# and all root and compiler units. Set TYPE_RB_CHECKOUT to also verify the
# reference AST and TYPE_RB_NATIVE_QBE for QBE-backed compiler units.
set -eu

reference=${1:?usage: tools/preflight.sh /path/to/pinned/trb [--full]}
full=${2:-}
if [ "$#" -gt 2 ] || { [ -n "$full" ] && [ "$full" != "--full" ]; }; then
	printf 'usage: tools/preflight.sh /path/to/pinned/trb [--full]\n' >&2
	exit 2
fi
case "$reference" in /*) ;; *) reference="$PWD/$reference" ;; esac
test -x "$reference" || { printf 'preflight: %s is not an executable reference compiler\n' "$reference" >&2; exit 2; }
scripts=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
planner="$scripts/preflight.mjs"
root=$(CDPATH= cd -- "$scripts/.." && pwd)
cd "$root"

log=$(mktemp "${TMPDIR:-/tmp}/native-preflight.XXXXXX")
peer_pid=
peer_failure=$log.peer.failed
stamp=
cleanup() {
	if [ -n "$peer_pid" ]; then wait "$peer_pid" || :; fi
	rm -f "$log" "$log.json" "$log.peer" "$log.peer.json" "$peer_failure"
	if [ -n "$stamp" ]; then rm -f "$stamp"; fi
}
trap cleanup 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Each step's output is shown only when it fails; tests may print expected errors.
step() {
	# A failed CLI check can finish between foreground probes. Its exit
	# status is still collected by wait, even if the marker cannot be written.
	if [ -f "$peer_failure" ]; then return 1; fi
	name=$1
	shift
	started=$(date +%s)
	if ! "$@" > "$log" 2>&1; then
		cat "$log" >&2
		printf 'fail  %-40s %ss\n' "$name" "$(( $(date +%s) - started ))" >&2
		printf 'preflight: failed: %s\n' "$name" >&2
		return 1
	fi
	printf 'ok  %-40s %ss\n' "$name" "$(( $(date +%s) - started ))"
}

if base=$(git merge-base HEAD origin/main 2>/dev/null); then
	plan=$(node "$planner" plan "$base" "$full")
	case "$plan" in documentation|planner|source|cli|projects|code) ;; *) exit 2 ;; esac
else
	base=$(git rev-parse HEAD)
	plan=code
fi
printf 'preflight: %s change set against %s\n' "$plan" "$(git rev-parse --short "$base")"

step "whitespace" git diff --check "$base"
step "generated coverage views" sh -c '
	python3 tools/native-language-coverage.py --check-feature-table docs/native-language-feature-inventory.md &&
	python3 tools/native-language-coverage.py --check-pages-data docs/capabilities/ordinary-language.js &&
	python3 tools/dependency-pages.py --check'
if [ "$plan" = planner ] || [ "$plan" = code ]; then
	step "CI planner" node --test tools/ci-plan-test.mjs tools/ci-run-suites-test.mjs tools/recovery-workspace-test.mjs tools/ci-runner-acquisition-test.mjs
fi
if [ "$plan" = planner ] || [ "$plan" = documentation ]; then
	printf 'preflight: %s checks passed\n' "$plan"
	exit 0
fi

step "QBE dependency identity" python3 tools/qbe_toolchain_test.py
step "Float decimal constants" python3 tools/float-decimal-powers.py
step "authored QBE branch widths" python3 tools/native-runtime-branch-test.py --check-source
step "compiler source staging" python3 tools/compiler_sources_test.py
step "bootstrap snapshot input and catalog bounds" python3 tools/bootstrap_snapshot_size_test.py
step "compiler ownership and migration" sh -c 'python3 tools/compiler_layout_test.py && python3 tools/migrate_compiler_layout_test.py && python3 tools/compiler_layout.py'
if [ "$plan" = code ] || [ "$plan" = cli ]; then
	step "Linux prerequisite controls" python3 tools/ci-linux-prerequisites-test.py
fi
step "recovery import boundaries" sh -c '
	python3 tools/recovery_layout_sync_test.py &&
	python3 tools/recovery_layout_sync.py --check'
step "reference identity" sh -c '
	python3 -m unittest tools/compatibility_manifest_test.py &&
	python3 tools/compatibility_manifest.py --reference-trb "$1"' preflight "$reference"
step "pinned package metadata corpus" sh -c '
	git -C "$1" show "$(cat TYPE_RB_REVISION):internal/packages/testdata/metadata/contract.json" |
		cmp - fixtures/projects/package-metadata.json' preflight "${TYPE_RB_CHECKOUT:-$root/.type-rb}"
if [ "$plan" = code ]; then
	step "official source controls" python3 tools/official-sources-test.py
fi
step "pinned official source bytes" python3 tools/official-sources.py \
	--reference-checkout "${TYPE_RB_CHECKOUT:-$root/.type-rb}" --check
step "Unicode data" sh -c 'python3 tools/unicode-identifier-data.py --check && python3 tools/unicode-case-data.py --check && python3 tools/json-diagnostic-data.py --check'
step "formatting" "$reference" fmt --check recovery compiler corpus tools benchmarks
step "recovery types" "$reference" check --config recovery/trbconfig.jsonc
# These invocations have no exact equivalent in quick. Keep them on every
# local code path, including their TLS, process and filesystem behavior.
local_contracts() {
	step "reference formatter observations" python3 tools/native-format-test.py --reference-only --reference "$reference"
	step "reference language server editing" python3 tools/native-lsp-test.py "$reference"
	step "gzip response reference contracts" python3 tools/native-web-compression-test.py "$reference" --reference --receipt "$log.json"
	step "digest and HMAC reference contracts" python3 tools/native-crypto-test.py "$reference" --reference --receipt "$log.json"
	step "OIDC reference contracts" python3 tools/native-oidc-test.py "$reference" --reference --tls --transport --cli-paths --receipt "$log.json"
	step "application time service reference contracts" python3 tools/native-time-service-test.py --reference "$reference" --report "$log.json"
	step "filesystem reference contracts" python3 tools/native-filesystem-test.py "$reference" --reference --report "$log.json"
	step "filesystem reference rejection" python3 tools/native-filesystem-check-test.py "$reference" --reference --report "$log.json"
}

# In the ordinary source lanes quick owns the combined CLI check. Use its
# local slot for the independent reference contracts. Keep a separate log
# and always join both sides, even if the foreground check fails.
key=
if [ "$plan" = code ]; then
	(
		log=$log.peer
		if ! step "CLI and core closure" sh tools/check-native-cli.sh "$reference"; then
			: > "$peer_failure"
			exit 1
		fi
	) &
else
	key=$(node "$planner" key "$reference")
	(
		log=$log.peer
		local_contracts
	) &
fi
peer_pid=$!
failed=0
record=.trb/preflight-core
if [ -n "$key" ] && [ -f "$record" ] && [ "$(cat "$record")" = "$key" ]; then
	printf 'reused  compiler types and bootstrap snapshot v4 closure\n'
else
	step "compiler types" "$reference" check --config compiler/trbconfig.jsonc &&
		step "bootstrap snapshot v4 closure" sh tools/check-bootstrap-snapshot.sh "$reference" || failed=1
fi
# On broad runs the CLI check usually outlasts the type and snapshot checks.
# Reuse the foreground slot for independent probes before joining the CLI.
if [ "$plan" = code ] && [ "$failed" = 0 ]; then
	local_contracts
fi
wait "$peer_pid" || failed=1
peer_pid=
if [ "$failed" != 0 ]; then exit 1; fi
if [ -n "$key" ]; then
	if [ "$key" != "$(node "$planner" key "$reference")" ]; then
		printf 'preflight: compiler inputs changed during validation\n' >&2
		exit 1
	fi
	mkdir -p .trb
	stamp=$(mktemp "$record.XXXXXX")
	printf '%s\n' "$key" > "$stamp"
	mv "$stamp" "$record"
	stamp=
fi
if [ "$plan" = code ]; then
	step "browser client reference contracts" python3 tools/native-web-client-test.py "$reference" --reference --browser-check --browser-runtime "$(command -v node)"
	step "Web request logging reference" python3 tools/native-web-logger-test.py "$reference" --reference "$reference" --reference-only
	step "HTTP server reference contracts" python3 tools/native-web-network-test.py "$reference" --reference
	step "HTTP REPL reference contract" python3 tools/native-web-network-repl-test.py "$reference" --reference
	step "test manifest classification" python3 tools/native-test-runner-harness-test.py
	step "release scenario evidence controls" python3 tools/release-scenarios-test.py
	step "project test reference contracts" python3 tools/native-test-runner-test.py --reference "$reference" --report "$log.json"
	step "test value and origin reference contracts" python3 tools/native-test-values-test.py --reference "$reference" --report "$log.json"
fi
rm -f "$log.json" "$log.peer.json"
if { [ "$plan" = code ] || [ "$plan" = projects ]; } && [ -f tools/project-scenarios.py ]; then
	# Scenarios run with an isolated HOME; share the Go build cache as CI does.
	if [ -z "${GOCACHE:-}" ] && command -v go > /dev/null 2>&1; then
		GOCACHE=$(go env GOCACHE)
		export GOCACHE
	fi
	step "project scenarios against the reference" sh -c '
		python3 tools/project-scenarios-test.py &&
		python3 tools/project-scenarios.py --reference "$1" --current-reference --jobs 4 > /dev/null' preflight "$reference"
fi

if [ "$full" = --full ]; then
	if [ -n "${TYPE_RB_CHECKOUT:-}" ]; then
		step "language fixtures against the reference" sh -c '
			python3 tools/native-language-coverage.py --reference "$1" --reference-ast "$2/internal/ast/ast.go" --jobs 4 > /dev/null' \
			preflight "$reference" "$TYPE_RB_CHECKOUT"
	else
		step "language fixtures against the reference" sh -c '
			python3 tools/native-language-coverage.py --reference "$1" --jobs 4 > /dev/null' preflight "$reference"
	fi
	step "recovery units" env TYPE_RB_NATIVE_ROOT="$root" "$reference" test --config recovery/trbconfig.jsonc
	step "compiler units" env TYPE_RB_NATIVE_ROOT="$root" "$reference" test --config compiler/trbconfig.jsonc
fi
printf 'preflight: passed\n'
