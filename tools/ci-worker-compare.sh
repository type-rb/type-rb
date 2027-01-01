#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
. "$root/tools/compiler-cost.sh"
cd "$1"
revision=$(cat "$root/TYPE_RB_REVISION")
for target in darwin-arm64 linux-arm64; do
  directory="evidence/runtime-worker-$target"
  context="$directory/workflow-evidence/context.txt"
  grep -Fxq "repository_revision=$GITHUB_SHA" "$context"
  grep -Fxq "workflow_run_id=$GITHUB_RUN_ID" "$context"
  grep -Fxq "profile=$target-v0" "$context"
  grep -Fxq "type_rb_revision=$revision" "$context"
  test -s "$directory/build-evidence/compiler-first.ssa"
  test -s "$directory/worker-smoke-evidence/program.ssa"
done
cmp \
  evidence/runtime-worker-darwin-arm64/build-evidence/compiler-first.ssa \
  evidence/runtime-worker-linux-arm64/build-evidence/compiler-first.ssa
cmp \
  evidence/runtime-worker-darwin-arm64/worker-smoke-evidence/program.ssa \
  evidence/runtime-worker-linux-arm64/worker-smoke-evidence/program.ssa
darwin_size=$(cat evidence/runtime-worker-darwin-arm64/worker-smoke-evidence/compiler-size-bytes.txt)
linux_size=$(cat evidence/runtime-worker-linux-arm64/worker-smoke-evidence/compiler-size-bytes.txt)
for size in "$darwin_size" "$linux_size"; do
  case "$size" in
    ''|0*|*[!0-9]*) echo "Invalid compiler size" >&2; exit 1 ;;
  esac
done
combined_size=$((darwin_size + linux_size))
compiler_cost_observe darwin-compiler-bytes "$darwin_size" > evidence/cross-target-costs.txt
compiler_cost_observe linux-compiler-bytes "$linux_size" >> evidence/cross-target-costs.txt
compiler_cost_observe combined-compiler-bytes "$combined_size" >> evidence/cross-target-costs.txt
{
  printf 'darwin_stripped_compiler_bytes=%s\n' "$darwin_size"
  printf 'linux_stripped_compiler_bytes=%s\n' "$linux_size"
  printf 'combined_stripped_compiler_bytes=%s\n' "$combined_size"
} > evidence/cross-target-summary.txt
