import { test } from 'node:test';
import { dailyDarwin } from './ci-daily-cli.mjs';
import { profile, coreKey, localPaths } from './preflight.mjs';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, renameSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { acceptance, cliCoverage, cliPlan, hostSteps, linuxSteps, changedFiles, changedPaths, classify, macReport, mainAcceptance, recoveryModules, toolingTests, dailyMeasurementInputs, quickToolingTests, compilerTestInputs, cliInputs, regressionInputs, ormInputs } from './ci-plan.mjs';

// Run these cheap checks in plan, before allocating any target runners.
// Read the pins from the consumers so updates have only one source of truth.
test('the Web deadline fixture matches the digest required by the services suite', () => {
  const suite = readFileSync(new URL('./native-web-deadline-test.py', import.meta.url), 'utf8');
  const pin = suite.match(/^MANIFEST_SHA256 = ['"]([a-f0-9]{64})['"]$/m);
  assert(pin, 'missing Web deadline manifest digest');
  const manifest = readFileSync(new URL('../fixtures/projects/native-web-deadlines.json', import.meta.url));
  assert.equal(createHash('sha256').update(manifest).digest('hex'), pin[1],
    'fixtures/projects/native-web-deadlines.json is immutable');
});

test('the dependency register identifies the site generator checked out by Pages', () => {
  const pages = readFileSync(new URL('../.github/workflows/pages.yml', import.meta.url), 'utf8');
  const steps = pages.split(/^ +- /m).filter(step => /^ +path: \.site-generator$/m.test(step));
  assert.equal(steps.length, 1, 'expected one site generator checkout');
  assert.match(steps[0], /^ +repository: type-rb\/type-rb-go$/m);
  const pin = steps[0].match(/^ +ref: ([a-f0-9]{40})$/m);
  assert(pin, 'expected a pinned site generator revision');
  const register = JSON.parse(readFileSync(new URL('../docs/native-dependencies.json', import.meta.url)));
  const sites = register.dependencies.filter(entry => entry.id === 'site-generator');
  assert.equal(sites.length, 1);
  assert(sites[0].configuration.includes(pin[1]), 'stale site generator revision in configuration');
  assert(sites[0].evidence.includes('https://github.com/type-rb/type-rb-go/tree/' + pin[1] + '/tools/site'),
    'stale site generator evidence URL');
});

test('daily and push Darwin CLI require the same complete checks', () => {
  const plan = event => cliPlan({ platform: 'darwin-arm64', lane: 'darwin', focused: 'false', event, scope: 'complete' });
  assert.deepEqual(plan('schedule'), plan('push'));
  const workflow = name => readFileSync(new URL('../.github/workflows/' + name + '.yml', import.meta.url), 'utf8');
  const main = workflow('push-validation');
  const cli = workflow('native-cli');
  assert.match(main, /id: darwin\n +if: github.event_name == 'schedule'\n +continue-on-error: true\n[^]*?run: node tools\/ci-daily-cli.mjs/);
  assert(main.includes("verified_darwin_sha: ${{ steps.darwin.outcome == 'success' && steps.darwin.outputs.verified_sha || '' }}"));
  assert(main.includes('verified_darwin_sha: ${{ needs.plan.outputs.verified_darwin_sha }}'));
  assert(!workflow('pull-request').includes('verified_darwin_sha'));
  assert.match(cli, /\n  build:\n    if: github.event_name != 'schedule' \|\| github.ref != 'refs\/heads\/main' \|\| inputs.verified_darwin_sha != github.sha\n    runs-on: macos-15/);
  assert.equal(cli.match(/inputs\.verified_darwin_sha/g).length, 1);
});

const dailySha = 'a'.repeat(40);
const dailyRepo = { full_name: 'example/native' };
const dailyEnv = { GITHUB_EVENT_NAME: 'schedule', GITHUB_REF: 'refs/heads/main',
  GITHUB_REPOSITORY: dailyRepo.full_name, GITHUB_SHA: dailySha };
const dailyNow = Date.parse('2027-01-01T12:30:00Z');
const dailyPass = { status: 'completed', conclusion: 'success' };

function dailyFixture() {
  const run = { ...dailyPass, id: 12, path: '.github/workflows/push-validation.yml',
    head_branch: 'main', head_sha: dailySha, event: 'push', repository: dailyRepo, head_repository: dailyRepo,
    updated_at: '2027-01-01T12:00:00Z' };
  const step = { ...dailyPass, name: 'Require the selected CLI coverage' };
  const job = { ...dailyPass, id: 123, run_id: run.id, head_sha: dailySha, head_branch: 'main',
    name: 'cli / build', labels: ['macos-15'], runner_id: 4, steps: [step],
    completed_at: '2027-01-01T11:30:00Z' };
  const runs = { total_count: 1, workflow_runs: [run] };
  const jobs = { total_count: 1, jobs: [job] };
  return { run, job, step, runs, jobs, api: path => path.endsWith('jobs?per_page=100') ? jobs : runs };
}

test('daily Darwin evidence comes from the exact successful main push', () => {
  const f = dailyFixture();
  const paths = [];
  assert.deepEqual(dailyDarwin(dailyEnv, path => { paths.push(path); return f.api(path); }, dailyNow),
    { run: 12, job: 123 });
  assert.deepEqual(paths, [
    'repos/example/native/actions/workflows/push-validation.yml/runs?branch=main&event=push&head_sha=' + dailySha,
    'repos/example/native/actions/runs/12/jobs?per_page=100',
  ]);
  for (const event of ['push', 'pull_request', 'workflow_dispatch']) {
    assert.equal(dailyDarwin({ ...dailyEnv, GITHUB_EVENT_NAME: event }, f.api, dailyNow), undefined);
  }
  assert.equal(dailyDarwin({ ...dailyEnv, GITHUB_REF: 'refs/heads/other' }, f.api, dailyNow), undefined);
});

test('only confirmed daily evidence publishes the exact SHA and source job', t => {
  const root = mkdtempSync(join(tmpdir(), 'daily-cli-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const output = join(root, 'output');
  const summary = join(root, 'summary');
  const f = dailyFixture();
  f.run.updated_at = f.job.completed_at = new Date().toISOString();
  writeFileSync(join(root, 'gh'), `#!/bin/sh
case "$2" in
  */jobs*) echo '${JSON.stringify(f.jobs)}' ;;
  *) echo '${JSON.stringify(f.runs)}' ;;
esac
`, { mode: 0o755 });
  const run = () => execFileSync(process.execPath, [fileURLToPath(new URL('./ci-daily-cli.mjs', import.meta.url))],
    { env: { ...dailyEnv, PATH: root, GITHUB_SERVER_URL: 'https://example.org',
      GITHUB_OUTPUT: output, GITHUB_STEP_SUMMARY: summary }, stdio: 'pipe' });
  run();
  assert.equal(readFileSync(output, 'utf8'), 'verified_sha=' + dailySha + '\n');
  assert(readFileSync(summary, 'utf8').includes('https://example.org/example/native/actions/runs/12/job/123'));
  writeFileSync(output, '');
  writeFileSync(join(root, 'gh'), '#!/bin/sh\nexit 1\n');
  run();
  assert.equal(readFileSync(output, 'utf8'), '');
});

test('missing, stale or ambiguous evidence requires a fresh Darwin job', () => {
  for (const [field, replacements] of Object.entries({
    run: { status: 'in_progress', conclusion: 'failure', event: 'schedule', head_branch: 'other',
      head_sha: 'b'.repeat(40), path: 'another.yml', repository: {}, head_repository: {},
      updated_at: '2027-01-01T12:31:00Z' },
    job: { name: 'cli / linux', run_id: 33, head_sha: 'b'.repeat(40), runner_id: 0,
      labels: ['macos-15-intel'], conclusion: 'skipped', steps: [],
      completed_at: '2026-12-31T12:30:00Z' },
    step: { name: 'Build only', conclusion: 'failure', status: 'in_progress' },
    jobs: { total_count: 2, jobs: [] }, runs: { total_count: 2, workflow_runs: [] },
  })) {
    for (const [key, value] of Object.entries(replacements)) {
      const f = dailyFixture();
      f[field][key] = value;
      assert.equal(dailyDarwin(dailyEnv, f.api, dailyNow), undefined, field + '.' + key);
    }
  }
  const ambiguous = dailyFixture();
  ambiguous.jobs.jobs.push(ambiguous.job);
  ambiguous.jobs.total_count++;
  assert.equal(dailyDarwin(dailyEnv, ambiguous.api, dailyNow), undefined);
  assert.equal(dailyDarwin(dailyEnv, () => { throw Error('offline'); }, dailyNow), undefined);
});

test('main recovery selects only changed compiler modules and fails closed on unknown inputs', () => {
  const modules = new Set(['compiler', 'lexer', 'parser', 'mir']);
  assert.equal(recoveryModules(['compiler/src/lexer.trb', 'compiler/src/mir.trb',
    'compiler/src/tests/compiler/source_loading_test.trb', 'docs/architecture.md'], modules), 'lexer,mir');
  assert.equal(recoveryModules(['compiler/src/compiler.trb', 'compiler/src/parser_test.trb'], modules), 'none');
  for (const paths of [
    ['compiler/src/new_module.trb'], ['recovery/src/tests/compiler/bootstrap_test.trb'],
    ['recovery/src/compiler/mutations.trb'], ['tools/recovery_layout_sync.py'],
    ['.github/workflows/native-validation.yml'], ['TYPE_RB_REVISION'],
    ['compiler/src/lexer.trb', 'fixtures/recovery/changed.trb'],
  ]) assert.equal(recoveryModules(paths, modules), 'all', String(paths));
});

test('nested module identities remain distinct and moves retain complete validation', () => {
  const modules = new Set(['compiler', 'checking/value', 'mir/value']);
  assert.equal(recoveryModules(['compiler/src/checking/value.trb',
    'compiler/src/mir/value.trb', 'compiler/src/checking/value_test.trb'], modules), 'checking/value,mir/value');
  for (const invalid of ['compiler/src/../escape.trb', 'compiler/src/checking//value.trb',
    'compiler/src/checking/missing.trb']) assert.equal(recoveryModules([invalid], modules), 'all');
  const moved = ['compiler/src/value.trb', 'compiler/src/checking/value.trb',
    'recovery/src/compiler/layout.trb', 'tools/compiler-project.sh'];
  const plan = classify(moved, false, 'tiered');
  assert.equal(plan.complete, true);
  assert.equal(plan.compiler_units, true);
  assert.equal(plan.memory, true);
});

// Planner subprocesses must not inherit the workflow's own gate setting.
function plannerEnv(extra = {}) {
  const { NATIVE_CI_GATE, ...env } = process.env;
  return { ...env, ...extra };
}

const action = name => readFileSync(new URL(`../.github/actions/ci-${name}/action.yml`, import.meta.url), 'utf8');
const macWorkflow = readFileSync(new URL('../.github/workflows/ci-macos.yml', import.meta.url), 'utf8');

function results(plan) {
  const cli = plan.cli && !plan.draft;
  const checks = [plan.memory && !plan.draft && 'memory', plan.tooling && 'tooling',
    cli && (plan.focused_darwin ? 'platform' : 'network'), cli && plan.complete && 'cache',
    plan.compiler_units && 'compiler_units'].filter(Boolean).join(',');
  return {
    macos: { result: checks ? 'success' : 'skipped', outputs: { checks } },
    plan: { result: 'success', outputs: Object.fromEntries(
      Object.entries(plan).map(([key, value]) => [key, String(value)])) },
    ...Object.fromEntries(Object.entries({ quick: plan.quick,
      documentation: plan.documentation, native: !plan.draft && plan.code && plan.complete, targets: !plan.draft && plan.code,
      memory: !plan.draft && plan.memory, comparison: !plan.draft && plan.memory,
      cli: !plan.draft && plan.cli,
    }).map(([key, value]) => [key, { result: value ? 'success' : 'skipped' }])),
  };
}

test('compiler and routing changes require every correctness authority', () => {
  for (const paths of [
    ['compiler/src/compiler.trb'],
    ['compiler/src/new-mir-pass.trb', 'docs/architecture.md'],
    ['compiler/conformance/valid/new.trb', 'tools/native-cli-test.py'],
  ]) {
    const plan = classify(paths, false);
    assert.equal(plan.memory, true);
    const needs = results(plan);
    assert.deepEqual(acceptance(needs), []);
    for (const job of ['quick', 'native', 'targets', 'memory', 'cli', 'macos']) {
      for (const result of ['failure', 'cancelled', 'skipped']) {
        assert(acceptance({ ...needs, [job]: { result } }).length > 0);
      }
    }
  }
  for (const path of ['.github/workflows/native-validation.yml', 'tools/ci-run-suites.mjs',
    'tools/compiler-cost.sh', 'tools/compiler-project.sh']) {
    const plan = classify([path], false);
    assert.equal(plan.code, true, path);
    assert.equal(plan.memory, true, path);
  }
});

test('integration explicitly passes migration mode while standalone workflows remain strict', () => {
  for (const name of ['pull-request', 'push-validation']) {
    const workflow = readFileSync(new URL(`../.github/workflows/${name}.yml`, import.meta.url), 'utf8');
    assert.match(workflow, /^env:\n[\s\S]*?  NATIVE_MIR_COST_MODE: mir-migration$/m);
    const calls = [...workflow.matchAll(/    uses: \.\/\.github\/workflows\/(native-validation|linux-amd64-targets|runtime-worker-memory)\.yml\n([^]*?)(?=\n  \w|$)/g)];
    assert.equal(calls.length, 3);
    for (const call of calls) assert.match(call[2], /    with:\n      cost_mode: mir-migration/);
  }
  for (const name of ['native-validation', 'linux-amd64-targets', 'runtime-worker-memory']) {
    const workflow = readFileSync(new URL(`../.github/workflows/${name}.yml`, import.meta.url), 'utf8');
    assert.match(workflow, /workflow_call:\n    inputs:\n      cost_mode:[\s\S]*?default: strict/);
    assert(workflow.includes("NATIVE_MIR_COST_MODE: ${{ inputs.cost_mode || 'strict' }}"));
  }
  // Diagnostic trends must reach measurement even when a new compiler exceeds
  // the historical seed byte ceiling; the measured workload is unchanged.
  for (const name of ['daily-performance', 'weekly-performance']) {
    const workflow = readFileSync(new URL(`../.github/workflows/${name}.yml`, import.meta.url), 'utf8');
    const prepare = workflow.match(/      - name: Close the current[^]*?(?=\n      - name:)/)?.[0];
    assert(prepare?.includes('          NATIVE_MIR_COST_MODE: mir-migration'));
    assert(prepare.includes('/bin/sh tools/daily-performance/prepare-compilers.sh'));
  }
});

test('amd64 migration still verifies binary format and records identities after skipped measurements', () => {
  const source = readFileSync(new URL('linux-amd64-targets.sh', import.meta.url), 'utf8');
  const tail = source.slice(source.lastIndexOf('\nverify_binary_format\n'));
  assert(tail.startsWith('\nverify_binary_format\n'));
  const directory = mkdtempSync(join(tmpdir(), 'native-cost-routing-'));
  try {
    const helper = fileURLToPath(new URL('compiler-cost.sh', import.meta.url));
    for (const shell of ['/bin/sh', '/bin/bash']) {
      for (const mode of ['strict', 'mir-migration']) {
        const script = `set -eu\n. "$HELPER"\nverify_binary_format() { echo binary; }\n` +
          `run_formal_evidence() { echo measured; }\nrecord_target_evidence() { echo identities; }\n${tail}`;
        const options = { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], env: {
          PATH: process.env.PATH, HELPER: helper, evidence: directory, NATIVE_MIR_COST_MODE: mode,
        } };
        assert.equal(execFileSync(shell, ['-c', script], options),
          mode === 'strict' ? 'binary\nmeasured\nidentities\n' : 'binary\nidentities\n');
        if (mode === 'mir-migration') assert.equal(readFileSync(join(directory, 'measurement-policy.txt'), 'utf8'),
          'cost_mode=mir-migration\ncomparative_measurements=not-run\n');
        assert.throws(() => execFileSync(shell, ['-c', script.replace('echo binary;', 'return 91;')], options),
          error => error.status === 91 && !error.stdout.includes('identities'));
      }
    }
    const identities = source.slice(source.indexOf('\nrecord_target_evidence() {'), source.indexOf('\ntest -x /usr/bin/time'));
    assert(identities.includes('candidate_fixed_point_qbe_sha256'));
    assert(identities.includes('require_clean_revision'));
    assert(identities.includes('require_no_intermediates'));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('compatibility checks remain in quick and standalone validation', () => {
  const workflow = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const standalone = readFileSync(new URL('../.github/workflows/native-validation.yml', import.meta.url), 'utf8');
  const quick = workflow.match(/^  quick:\n([\s\S]*?)(?=^  macos:)/m)?.[1];
  assert(quick, 'quick stage must exist');
  const build = quick.indexOf('python3 tools/build-reference.py .type-rb');
  const formatting = quick.indexOf('Check formatting and core types');
  const checkout = quick.indexOf('repository: type-rb/type-rb-go');
  const preflight = quick.indexOf('Validate every reference checkout before toolchain setup');
  assert(preflight >= 0 && preflight < checkout && checkout < build);
  const bundleCheck = 'python3 tools/official-sources.py --reference-checkout .type-rb --check';
  assert(quick.indexOf(bundleCheck) > checkout && quick.indexOf(bundleCheck) < build,
    'official source bytes must be compared before building the reference');
  assert(quick.includes('python3 tools/official-sources-test.py'));
  assert(standalone.includes(bundleCheck), 'Main must retain authoritative bundle comparison');
  for (const path of ['tools/official-sources.py', 'vendor/type-rb/official/provenance.json',
    'vendor/type-rb/official/packages/trb/web/src/index.trb']) {
    const plan = classify([path], false, 'tiered');
    assert.equal(plan.code, true);
    assert.equal(plan.quick, true);
    assert.equal(plan.complete, true);
    const needs = results(plan);
    needs.quick.result = 'failure';
    assert(acceptance(needs).length > 0, 'bundle comparison failures must reject PR acceptance');
  }
  for (const command of ['python3 -m unittest tools/compatibility_manifest_test.py',
    'python3 tools/compatibility_manifest.py\n']) {
    const check = quick.indexOf(command, preflight);
    assert(check > preflight && check < checkout, 'static pin checks precede reference checkout');
  }
  for (const command of [
    'python3 -m unittest tools/compatibility_manifest_test.py',
    'python3 tools/compatibility_manifest.py --reference-trb "$RUNNER_TEMP/trb"',
  ]) {
    const check = quick.indexOf(command, build);
    assert(build >= 0 && check > build && formatting > check,
      `${command} must run after reference build and before later quick checks`);
    assert(standalone.includes(command), 'standalone validation must retain the same check');
  }
  for (const job of ['cli', 'native', 'targets', 'memory']) {
    assert(workflow.includes(`  ${job}:\n    needs: plan\n`),
      `${job} should start alongside quick after planning`);
  }
  assert(workflow.includes('  macos:\n    needs: plan\n'));
  assert(workflow.includes('needs: [plan, quick, macos, documentation, native, targets, memory, cli, comparison]'),
    'acceptance must still require quick and all complete authorities');
});

test('complete compiler units run for code and CLI and fail closed', () => {
  const workflow = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const units = action('compiler-units');
  assert(workflow.includes("compiler_units: ${{ needs.plan.outputs.compiler_units == 'true' }}"));
  assert(macWorkflow.includes('runs-on: macos-15'), 'QBE execution tests assemble arm64_apple code');
  assert(units.includes('ref: fcb959e839e2a98654c9991044ba127e1e29739c'));
  assert(units.includes('test "$(cat TYPE_RB_REVISION)" = "$(git -C .type-rb rev-parse HEAD)"'));
  assert(units.includes('python3 tools/qbe_toolchain.py "$RUNNER_TEMP/qbe-1.3"'));
  const backend = JSON.parse(readFileSync(new URL('./qbe/backend.json', import.meta.url), 'utf8'));
  assert.equal(backend.sourceSHA256, 'd587905d620dc5e1d2bfa7c2cc642b9b837aa89a3188c6e37b53d756cf66e320');
  assert.equal(backend.variant, 'typerb-late-product-v1');
  assert(units.includes('TYPE_RB_NATIVE_QBE: ${{ runner.temp }}/qbe-1.3/qbe'));
  assert(units.includes('"$RUNNER_TEMP/trb" test --config compiler/trbconfig.jsonc'));
  assert(units.includes('--compile'));
  assert(units.includes('--outfile "$RUNNER_TEMP/compiler-units"'));
  assert(units.includes('python3 tools/complete_compiler_units.py'));
  assert(units.includes('--scratch "$RUNNER_TEMP" --jobs 2'));
  assert(!units.includes('TYPE_RB_NATIVE_RECOVERY_'));
  assert(units.includes('compiler-units.log') && units.includes('compile_seconds=')
    && units.includes('execution_seconds=') && units.includes('elapsed_seconds='));
  assert(!units.includes('actions/upload-artifact@v6'));
  assert(macWorkflow.includes('${{ runner.temp }}/compiler-units.log'));
  for (const path of ['compiler/src/mir.trb', 'compiler/src/mir_test.trb', 'compiler/cli/main.trb', 'trbn']) {
    for (const draft of [false, true]) {
      const plan = classify([path], draft, 'tiered');
      assert.equal(plan.compiler_units, true, path);
      const needs = results(plan);
      assert.deepEqual(acceptance(needs), []);
      for (const result of ['failure', 'cancelled', 'skipped', 'pending', undefined]) {
        const changed = { ...needs, macos: result ? { ...needs.macos, result } : undefined };
        assert.notDeepEqual(acceptance(changed), [], `${path}: ${result}`);
      }
      needs.plan.outputs.compiler_units = 'false';
      needs.macos.outputs.checks = needs.macos.outputs.checks.replace(/,?compiler_units$/, '');
      assert.notDeepEqual(acceptance(needs), [], 'planning cannot omit complete units');
    }
  }
  for (const path of ['README.md', 'tools/ci-plan.mjs', 'tools/recovery_stage_test.py']) {
    const plan = classify([path], false, 'tiered');
    assert.equal(plan.compiler_units, false, path);
    const needs = results(plan);
    assert.deepEqual(acceptance(needs), []);
    needs.macos.outputs.checks += 'compiler_units';
    assert.notDeepEqual(acceptance(needs), [], 'an unplanned unit job is inconsistent');
  }
});

test('documentation-only PRs do not run compiler matrices', () => {
  const plan = classify(['README.md', 'docs/index.html', 'results/a.json',
    'tools/native-mir-array-loop-recovery/README.md', '.github/ISSUE_TEMPLATE/task.yml'], false);
  assert.deepEqual(plan, { code: false, quick: false, compiler_units: false, documentation: true,
    memory: false, draft: false, tooling: false, cli: false, complete: false, registry_only: false, focused_darwin: false });
  assert.deepEqual(acceptance(results(plan)), []);
});
test('only the root llms.txt is a static Pages index', () => {
  for (const gate of ['tiered', 'complete']) {
    const plan = classify(['llms.txt'], false, gate);
    assert.deepEqual(plan, classify(['README.md'], false, gate));
    const needs = results(plan);
    assert.deepEqual(acceptance(needs), []);
    needs.documentation.result = 'skipped';
    assert.notDeepEqual(acceptance(needs), []);
    for (const other of ['tools/llms.txt', 'llms.txt.sh', 'other.txt', 'compiler/src/compiler.trb']) {
      const mixed = classify(['llms.txt', other], false, gate);
      assert.equal(mixed.code, true);
      assert.deepEqual(mixed, classify(['README.md', other], false, gate));
    }
  }
});

test('ordinary language cases use a separate reference oracle and Go-free CLI checks', () => {
  const entry = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const cli = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  const docs = readFileSync(new URL('../.github/workflows/documentation.yml', import.meta.url), 'utf8');
  assert(entry.includes('tools/native-language-coverage.py --reference "$RUNNER_TEMP/trb"'));
  assert(cli.includes('tools/native-language-coverage.py --native bin/trbn --jobs "$LANGUAGE_WORKERS"'));
  assert(cli.includes("LANGUAGE_WORKERS: ${{ runner.os == 'macOS' && 3 || 4 }}"));
  assert(!cli.includes('tools/native-language-coverage.py --reference'));
  assert(docs.includes('tools/native-language-coverage.py --check-feature-table docs/native-language-feature-inventory.md'));
  assert(!docs.includes('--check-table'), 'the retired full matrix is not generated or checked');
  for (const path of ['tools/native-language-cases.json', 'tools/native-language-coverage.py',
    'tools/native-language-coverage-test.py']) {
    const plan = classify([path], false);
    assert.equal(plan.quick, true);
    assert.equal(plan.cli, true);
    assert.equal(plan.code, false);
      assert.deepEqual(acceptance(results(plan)), []);
    assert.equal(classify([path, 'compiler/src/compiler.trb'], false).memory, true);
  }
});
test('compiler, conformance and execution workflows retain the full authority', () => {
  for (const path of ['compiler/src/storage.trb', 'compiler/trbconfig.jsonc',
    'compiler/conformance/runtime-invalid/new.trb',
    'tools/compiler-project.sh',
    'compiler/gate4/src/storage.trb',
    'compiler/gate4/conformance/runtime-invalid/new.trb',
    '.github/workflows/pull-request.yml', '.github/workflows/native-validation.yml',
    '.github/workflows/runtime-worker-memory.yml', 'tools/ci-run-suites.mjs',
    'tools/compiler-project.sh']) {
    const plan = classify([path], false);
    assert.equal(plan.code, true);
    assert.equal(plan.memory, true);
    assert.deepEqual(acceptance(results(plan)), []);
  }
});
test('static documentation and evidence tools do not run compiler matrices', () => {
  for (const tool of ['tools/capability-map-check.mjs',
    'tools/benchmark-pages-data.mjs', 'tools/benchmark-pages-check.mjs', 'tools/dependency-pages.py',
    'tools/result_archive.py', 'tools/result_archive_test.py',
    'tools/evidence_bundle.py', 'tools/evidence_bundle_test.py',
    '.github/workflows/documentation.yml']) {
    const plan = classify([tool, 'docs/capabilities/benchmarks/data.js'], false);
    assert.deepEqual(plan, { code: false, quick: false, compiler_units: false, documentation: true,
      memory: false, draft: false, tooling: false, cli: false, complete: false, registry_only: false, focused_darwin: false });
    assert.deepEqual(acceptance(results(plan)), []);
    assert.equal(classify([`${tool}.unknown`], false).code, true);
    assert.equal(classify([tool, 'compiler/gate4/src/compiler.trb'], false).memory, true);
    assert.equal(classify([tool, 'tools/ci-plan.mjs'], false).memory, false);
  }
  assert.equal(classify(['tools/benchmarksgame-formal/run.sh'], false).code, true);
});
test('planning-only maintenance uses its unconditional tests, not compiler matrices', () => {
  const workflow = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const planning = workflow.match(/^  plan:\n([\s\S]*?)(?=^  quick:)/m)?.[1];
  assert(planning);
  assert(!/^\s+if:/m.test(planning), 'planning tests cannot be conditional on their own outputs');
  for (const command of ['node --test tools/ci-plan-test.mjs tools/ci-run-suites-test.mjs tools/recovery-workspace-test.mjs',
    'node tools/ci-plan.mjs "$BASE_SHA" "$HEAD_SHA" "$IS_DRAFT"']) {
    assert(planning.includes(command), 'test and execute the actual router on every PR');
  }
  for (const path of ['tools/ci-plan.mjs', 'tools/ci-plan-test.mjs']) {
    const plan = classify([path, 'docs/evidence-retention.md', 'results/historical/raw.tsv'], false);
    assert.deepEqual(plan, { code: false, quick: false, compiler_units: false, documentation: true,
      memory: false, draft: false, tooling: false, cli: false, complete: false, registry_only: false, focused_darwin: false });
    assert.deepEqual(acceptance(results(plan)), []);
    for (const failure of ['failure', 'cancelled', 'skipped', undefined]) {
      const needs = results(plan);
      needs.plan.result = failure;
      assert.notDeepEqual(acceptance(needs), [], 'no acceptance without successful planning');
    }
    for (const other of ['compiler/src/compiler.trb', 'src/runtime.trb', 'TYPE_RB_REVISION',
      'tools/ci-run-suites.mjs', '.github/workflows/pull-request.yml',
      'tools/compiler-project.sh', `${path}.unknown`, 'unknown/file']) {
      const mixed = classify([path, other], false);
      assert.equal(mixed.code, true, other);
    }
  }
});
test('other executable changes retain complete correctness and target checks', () => {
  const plan = classify(['src/decoder.trb'], false);
  assert.equal(plan.code, true);
  assert.deepEqual(acceptance(results(plan)), []);
});

test('deletions, renames, mixed changes and unknown paths fail toward more checking', () => {
  assert.equal(classify(['README.md', 'compiler/gate4/src/old.trb'], false).memory, true);
  assert.equal(classify(['new-directory/file'], false).code, true);
  assert.equal(classify(['compiler/gate4/src/with\na newline.trb'], false).code, true);
});
test('draft feedback succeeds only for its selected authorities', () => {
  const documentation = results(classify(['README.md'], true));
  assert.deepEqual(acceptance(documentation), []);
  const code = results(classify(['compiler/src/compiler.trb'], true));
  assert.deepEqual(acceptance(code), []);
  for (const job of ['quick', 'documentation', 'macos']) {
    if (code[job].result === 'success') {
      code[job].result = 'failure';
      assert.notDeepEqual(acceptance(code), [], `${job} failure must reject draft feedback`);
      code[job].result = 'success';
    }
  }
  code.native.result = 'success';
  assert.notDeepEqual(acceptance(code), [], 'draft cannot silently run a complete authority');
});
test('draft acceptance explicitly records partial feedback', () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-draft-summary-'));
  try {
    const summary = join(directory, 'summary.md');
    const plan = results(classify(['compiler/src/compiler.trb'], true));
    const output = execFileSync(process.execPath, [fileURLToPath(new URL('ci-plan.mjs', import.meta.url)), 'accept'], {
      encoding: 'utf8', env: { ...process.env, NEEDS_JSON: JSON.stringify(plan), GITHUB_STEP_SUMMARY: summary },
    });
    assert.match(output, /Draft feedback only/);
    assert.match(readFileSync(summary, 'utf8'), /complete validation runs when the PR is marked ready/);
    plan.quick.result = 'failure';
    assert.throws(() => execFileSync(process.execPath,
      [fileURLToPath(new URL('ci-plan.mjs', import.meta.url)), 'accept'], {
        encoding: 'utf8', stdio: 'pipe',
        env: { ...process.env, NEEDS_JSON: JSON.stringify(plan), GITHUB_STEP_SUMMARY: summary },
      }));
    assert.equal(readFileSync(summary, 'utf8').match(/Draft feedback only/g)?.length, 1);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
test('draft development defers expensive authorities without relaxing ready acceptance', () => {
  const workflow = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  for (const job of ['cli', 'native', 'targets', 'memory']) {
    const block = workflow.match(new RegExp(`^  ${job}:\\n([\\s\\S]*?)(?=^  [a-z]+:)`, 'm'))?.[1];
    assert(block?.includes('needs: plan'), `${job} must wait for planning`);
    assert(block.includes("needs.plan.outputs.draft == 'false'"), `${job} must wait for ready integration`);
  }
  for (const file of ['compiler/cli/main.trb', 'compiler/src/compiler.trb']) {
    const draft = results(classify([file], true));
    assert.deepEqual(acceptance(draft), []);
    const ready = results(classify([file], false));
    assert.deepEqual(acceptance(ready), []);
    ready.cli.result = 'skipped';
    assert.notDeepEqual(acceptance(ready), [], 'ready CLI validation cannot be skipped');
  }
});
test('failed, cancelled, skipped, missing and pending required jobs reject acceptance', () => {
  for (const job of ['quick', 'documentation', 'native', 'targets', 'memory', 'macos', 'cli', 'comparison']) {
    for (const state of ['failure', 'cancelled', 'skipped', 'pending', undefined]) {
      const needs = results(classify(['compiler/gate4/src/compiler.trb', 'README.md'], false));
      needs[job] = state ? { result: state } : undefined;
      assert.notDeepEqual(acceptance(needs), [], `${job}: ${state}`);
    }
  }
});
test('missing or malformed planning never authorizes skipped validation', () => {
  assert.notDeepEqual(acceptance({}), []);
  for (const key of Object.keys(classify(['README.md'], false))) {
    for (const value of ['', undefined, true]) {
      const needs = results(classify(['README.md'], false));
      needs.plan.outputs[key] = value;
      assert.notDeepEqual(acceptance(needs), [], `${key}: ${value}`);
    }
  }
  const needs = results(classify(['README.md'], false));
  needs.plan.result = 'failure';
  assert.notDeepEqual(acceptance(needs), []);
});

test('CLI classifies real historical-to-documentation and current-project renames', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-ci-plan-test-'));
  const git = (...args) => execFileSync('git', [
    '-c', 'user.name=CI Test', '-c', 'user.email=ci-test@example.invalid',
    '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', ...args,
  ], { cwd: directory, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim();
  try {
    git('init');
    mkdirSync(join(directory, 'compiler/gate4/src'), { recursive: true });
    const source = join(directory, 'compiler/gate4/src/old\nname.trb');
    writeFileSync(source, 'def main()\n\treturn\nend\n');
    git('add', '.');
    git('commit', '-m', 'Initial synthetic fixture');
    const base = git('rev-parse', 'HEAD');
    mkdirSync(join(directory, 'docs'));
    renameSync(source, join(directory, 'docs/example.md'));
    git('add', '-A');
    git('commit', '-m', 'Move synthetic fixture');
    const head = git('rev-parse', 'HEAD');
    const args = [fileURLToPath(new URL('./ci-plan.mjs', import.meta.url)), base, head, 'false'];
    const output = execFileSync(process.execPath, args, { cwd: directory, encoding: 'utf8', env: plannerEnv() });
    assert.deepEqual(Object.fromEntries(output.trim().split('\n').map(row => row.split('='))),
      { code: 'true', quick: 'true', compiler_units: 'true', documentation: 'true', memory: 'true',
        draft: 'false', tooling: 'true', cli: 'true', complete: 'true', registry_only: 'false', focused_darwin: 'false' });
    mkdirSync(join(directory, 'compiler/src'), { recursive: true });
    renameSync(join(directory, 'docs/example.md'), join(directory, 'compiler/src/current.trb'));
    git('add', '-A');
    git('commit', '-m', 'Move synthetic fixture to current project');
    const movedPaths = await changedPaths(base, git('rev-parse', 'HEAD'), directory);
    assert.deepEqual(movedPaths.sort(), ['compiler/gate4/src/old\nname.trb', 'compiler/src/current.trb']);
    const movedPlan = classify(movedPaths, false);
    assert.equal(movedPlan.memory, true);
    assert.deepEqual(acceptance(results(movedPlan)), []);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('large evidence inventories retain every path and a final code change', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-ci-plan-large-test-'));
  const git = (args, input) => execFileSync('git', [
    '-c', 'user.name=CI Test', '-c', 'user.email=ci-test@example.invalid',
    '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', ...args,
  ], { cwd: directory, encoding: 'utf8', input, stdio: ['pipe', 'pipe', 'pipe'] }).trim();
  try {
    git(['init']);
    const emptyTree = git(['mktree'], '');
    const base = git(['commit-tree', emptyTree], 'Empty synthetic baseline\n');
    const blob = git(['hash-object', '-w', '--stdin'], 'Synthetic observation\n');
    const names = Array.from({ length: 7000 }, (_, i) =>
      `${String(i).padStart(5, '0')}-${'観測-'.repeat(25)}.txt`);
    const evidenceTree = git(['mktree'],
      names.map(name => `100644 blob ${blob}\t${name}\n`).join(''));
    const docsTree = git(['mktree'], `040000 tree ${evidenceTree}\tresults\n`);
    const docsHead = git(['commit-tree', docsTree, '-p', base], 'Synthetic evidence\n');
    const paths = await changedPaths(base, docsHead, directory);
    assert.equal(paths.length, names.length);
    assert(Buffer.byteLength(paths.join('\0')) > 1024 * 1024);
    assert.deepEqual(paths, names.map(name => `results/${name}`));
    assert.equal(classify(paths, false).code, false);

    // This path sorts after the entire >1 MiB evidence list.
    const codeTree = git(['mktree'],
      `040000 tree ${evidenceTree}\tresults\n100644 blob ${blob}\tzz-final-code.trb\n`);
    const codeHead = git(['commit-tree', codeTree, '-p', base], 'Final synthetic code change\n');
    const complete = await changedPaths(base, codeHead, directory);
    assert.equal(complete.length, names.length + 1);
    assert.equal(complete.at(-1), 'zz-final-code.trb');
    assert.equal(classify(complete, false).code, true);
    await assert.rejects(changedPaths(base, '0'.repeat(40), directory), /Git path inventory failed/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('exact CLI inputs run quick and CLI authorities without core measurements', () => {
  for (const file of cliInputs) {
    const plan = classify([file], false);
    assert.equal(plan.code, false, file);
    assert.equal(plan.cli, true, file);
    assert.equal(plan.memory, false, file);
    assert.deepEqual(acceptance(results(plan)), []);
    for (const state of ['skipped', 'failure', 'cancelled', undefined]) {
      const needs = results(plan);
      needs.cli = { result: state };
      assert.notDeepEqual(acceptance(needs), [], file);
    }
    assert.equal(classify([file + '.unknown'], false).code, true);
    assert.equal(classify([file, 'compiler/src/compiler.trb'], false).memory, true);
  }
  const workflow = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  for (const name of ['check.trb', 'defaults.trb', 'callables.trb', 'types.trb']) {
    assert(cliInputs.has(`compiler/cli/repl/${name}`));
  }
  assert(workflow.includes('  workflow_call:'));
  assert(!workflow.includes('  pull_request:'), 'one shared PR planner, no separate path-filtered run');
  const cliJobs = workflow.split('\n  cache:\n');
  assert.equal(cliJobs.length, 2, 'CLI smoke and cache invalidation must be separate required jobs');
  assert(cliJobs[0].includes('  build:\n') && cliJobs[0].includes('tools/native-cli-test.py bin/trbn'));
  assert(!cliJobs[0].includes('tools/native-bootstrap-test.py'));
  assert(cliJobs[1].includes('uses: ./.github/actions/ci-cache'));
  const cache = action('cache');
  const network = action('network');
  assert(cache.includes('tools/native-bootstrap-test.py'));
  assert(cache.includes('native-cli-cache-${{ inputs.platform }}'));
  assert(cache.includes('if: always()') && cache.includes('if-no-files-found: error'));
  assert.equal((workflow.match(/runs-on: macos-15\r?$/gm) || []).length, 1, 'the Darwin arm64 smoke job stays independent');
  assert.equal((workflow.match(/runs-on: ubuntu-24.04-arm/g) || []).length, 5, 'crypto, compiler, libraries, checks and package use Linux arm64');
  assert.doesNotMatch(workflow, /macos-\d+-intel|darwin-amd64|intel-archives/);
  assert.match(workflow, /  network-artifacts:\n    runs-on: ubuntu-24\.04\n[^]*?platform: linux-amd64/);
  assert(workflow.includes('platform: linux-arm64'));
  const release = readFileSync(new URL('../.github/workflows/release-native-alpha.yml', import.meta.url), 'utf8');
  assert.deepEqual([...release.matchAll(/"trbg_" \+ \$version \+ "_([a-z0-9_]+)\.tar\.gz"/g)]
    .map(match => match[1]).sort(), ['darwin_arm64', 'linux_amd64', 'linux_arm64']);
  assert(network.includes('python3 tools/network_artifact_smoke.py'));
  assert(workflow.includes('python3 tools/native-network-distribution-test.py'));
  assert(network.includes('python3 tools/compression_artifact_smoke.py'));
  assert(workflow.includes('python3 tools/native-web-compression-test.py'));
  assert(network.includes('python3 tools/crypto_artifact_smoke.py'));
  assert(workflow.includes('python3 tools/native-crypto-test.py'));
  assert.equal((workflow.match(/timeout-minutes: 90/g) || []).length, 2);
  assert.equal(classify(['compiler/conformance/README.md'], false).cli, false);
});

test('synthetic tooling tests have an executable authority without compiler rebuilds', () => {
  const workflow = action('tooling');
  for (const file of toolingTests) {
    assert(workflow.includes(file), `the tooling authority must execute ${file}`);
    const plan = classify([file], false);
    assert.equal(plan.code, false, file);
    assert.equal(plan.cli, false, file);
    assert.equal(plan.tooling, true, file);
    assert.deepEqual(acceptance(results(plan)), []);
    const needs = results(plan);
    needs.macos.outputs.checks = '';
    assert.notDeepEqual(acceptance(needs), []);
    assert.equal(classify([file + '.unknown'], false).code, true);
    assert.equal(classify([file, 'compiler/src/compiler.trb'], false).memory, true);
  }
  for (const file of ['tools/benchmarksgame-build-formal/build-controller.sh',
    'tools/recovery-stage.py', 'tools/ci-run-suites.mjs', '.github/workflows/ci-macos.yml', '.github/actions/ci-tooling/action.yml']) {
    assert.equal(classify([file], false).code, true, file);
  }
  const native = readFileSync(new URL('../.github/workflows/native-validation.yml', import.meta.url), 'utf8');
  assert(!native.includes('Verify bootstrap seed tooling'));
  const entry = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  assert(!entry.includes('  performance:'), 'strict comparative measurement is retired');
  assert(entry.includes('needs: [plan, quick, macos, documentation, native, targets, memory, cli, comparison]'));
});

test('daily measurement controllers use their dedicated tooling suite', () => {
  const workflow = action('tooling');
  assert(workflow.includes("python3 -m unittest discover -s tools/daily-performance -p 'test_*.py'"));
  for (const file of dailyMeasurementInputs) {
    assert(file.startsWith('tools/daily-performance/'));
    const plan = classify([file], false, 'tiered');
    assert.equal(plan.code, false, file);
    assert.equal(plan.cli, false, file);
    assert.equal(plan.tooling, true, file);
    assert.deepEqual(acceptance(results(plan)), []);
    assert.equal(classify([file + '.unknown'], false, 'tiered').code, true);
  }
  const mixed = classify(['compiler/src/compiler.trb', 'tools/daily-performance/measure.py'], false, 'tiered');
  assert.equal(mixed.code, true);
  assert.equal(mixed.complete, true);
});

test('main uses the same complete path classifier and Pages PR checks are not duplicated', () => {
  const main = readFileSync(new URL('../.github/workflows/push-validation.yml', import.meta.url), 'utf8');
  assert(main.includes('node tools/ci-plan.mjs "$BASE_SHA" "$HEAD_SHA" false push'));
  assert(main.includes('BASE_SHA: ${{ steps.base.outputs.sha }}'));
  assert(!main.includes('github.event.before'), 'main compares against its last fully validated commit');
  for (const job of ['native', 'targets', 'cli', 'memory', 'macos', 'documentation', 'comparison']) assert(main.includes(`  ${job}:`));
  for (const name of ['native-validation', 'runtime-worker-memory', 'documentation']) {
    const source = readFileSync(new URL(`../.github/workflows/${name}.yml`, import.meta.url), 'utf8');
    assert(!source.includes('  push:'), `${name} must not independently rerun the same main validation`);
    assert(source.includes('  workflow_call:'));
  }
  const pages = readFileSync(new URL('../.github/workflows/pages.yml', import.meta.url), 'utf8');
  assert(pages.includes('  pull_request:') && pages.includes('  workflow_run:'));
  assert(pages.includes("github.event.workflow_run.head_repository.full_name == github.repository"));
  assert(pages.includes('  push:') && pages.includes('  workflow_dispatch:'));
  assert.equal(classify(['.github/workflows/pages.yml'], false).code, false);
  const doc = readFileSync(new URL('../.github/workflows/documentation.yml', import.meta.url), 'utf8');
  for (const command of ['node tools/capability-map-check.mjs', 'node tools/benchmark-pages-data.mjs --check', 'node tools/benchmark-pages-check.mjs']) assert(doc.includes(command));
});

test('canonical report publication follows the scheduled daily and weekly measurements', () => {
  const pages = readFileSync(new URL('../.github/workflows/pages.yml', import.meta.url), 'utf8');
  for (const [tier, cron] of [['daily', '23 21 * * *'], ['weekly', '23 20 * * 6']]) {
    const workflow = readFileSync(new URL(`../.github/workflows/${tier}-performance.yml`, import.meta.url), 'utf8');
    const name = workflow.match(/^name: (.+)$/m)[1];
    assert(workflow.includes(`- cron: '${cron}'`) && pages.includes(name));
    assert(workflow.includes("github.ref == 'refs/heads/main'"));
    assert(!workflow.includes('ref: main'), 'a delayed run must measure its event commit');
  }
});

test('mixed lightweight surfaces require the union and never skip a failed authority', () => {
  const plan = classify(['compiler/cli/main.trb', 'tools/recovery_stage_test.py', 'README.md'], false);
  assert.equal(plan.code, false);
  assert.equal(plan.cli, true);
  assert.equal(plan.tooling, true);
  assert.equal(plan.documentation, true);
  assert.deepEqual(acceptance(results(plan)), []);
  for (const job of ['quick', 'cli', 'macos', 'documentation']) {
    for (const result of ['failure', 'cancelled', 'skipped', undefined]) {
      const needs = results(plan);
      needs[job] = { result };
      assert.notDeepEqual(acceptance(needs), []);
    }
  }
  for (const key of ['cli', 'tooling']) {
    const needs = results(plan);
    delete needs.plan.outputs[key];
    assert.notDeepEqual(acceptance(needs), []);
  }
});

test('push comparison includes changes against the actual before revision, not its merge base', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-ci-push-test-'));
  const git = (args, input) => execFileSync('git', [
    '-c', 'user.name=CI Test', '-c', 'user.email=ci-test@example.invalid',
    '-c', 'commit.gpgsign=false', ...args,
  ], { cwd: directory, encoding: 'utf8', input }).trim();
  try {
    git(['init']);
    const empty = git(['mktree'], '');
    const base = git(['commit-tree', empty], 'Base\n');
    const blob = git(['hash-object', '-w', '--stdin'], 'Synthetic\n');
    const codeTree = git(['mktree'], `100644 blob ${blob}\tcore.trb\n`);
    const before = git(['commit-tree', codeTree, '-p', base], 'Earlier code\n');
    const docsTree = git(['mktree'], `100644 blob ${blob}\tREADME.md\n`);
    const head = git(['commit-tree', docsTree, '-p', base], 'Documentation on another lineage\n');
    assert.deepEqual(await changedPaths(before, head, directory), ['README.md']);
    assert.deepEqual(await changedPaths(before, head, directory, true), ['README.md', 'core.trb']);
    const output = execFileSync(process.execPath, [fileURLToPath(new URL('./ci-plan.mjs', import.meta.url)),
      before, head, 'false', 'push'], { cwd: directory, encoding: 'utf8' });
    assert.match(output, /^code=true$/m);
    assert.throws(() => execFileSync(process.execPath, [fileURLToPath(new URL('./ci-plan.mjs', import.meta.url)),
      before, head, 'false', 'unknown'], { cwd: directory, stdio: 'pipe' }));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('known compiler test modules retain correctness without unchanged-binary measurements', () => {
  assert.equal(compilerTestInputs.size, 12);
  for (const file of compilerTestInputs) {
    const plan = classify([file], false);
    assert.deepEqual(plan, { code: true, quick: true, compiler_units: true, documentation: false,
      memory: false, draft: false, tooling: true, cli: true, complete: true, registry_only: false, focused_darwin: false });
    assert.deepEqual(acceptance(results(plan)), []);
    for (const job of ['quick', 'native', 'targets', 'macos', 'cli']) {
      for (const state of ['failure', 'cancelled', 'skipped', undefined]) {
        const needs = results(plan);
        needs[job] = { result: state };
        assert.notDeepEqual(acceptance(needs), [], `${file}: ${job}: ${state}`);
      }
    }
    for (const other of ['compiler/src/compiler.trb', 'compiler/conformance/new.source',
      'compiler/trbconfig.jsonc', 'compiler/src/new_test.trb', 'src/decoder.trb',
      'TYPE_RB_REVISION', 'tools/compiler-project.sh',
      '.github/workflows/pull-request.yml', 'tools/ci-plan.mjs', 'unknown/file']) {
      assert.equal(classify([file, other], false).memory, true, other);
    }
    assert.equal(classify([file + '.unknown'], false).memory, true);
    assert.equal(classify([file, 'README.md'], false).memory, false);
  }
});

test('synthetic project and policy tests retain Linux without building the reference compiler', () => {
  const entry = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const quick = entry.match(/^  quick:\n([\s\S]*?)(?=^  macos:)/m)?.[1];
  assert(quick.includes("if: needs.plan.outputs.quick == 'true'"));
  assert(entry.includes('quick: ${{ steps.plan.outputs.quick }}'));
  const steps = quick.split('      - ').slice(1);
  const compilerCondition = "needs.plan.outputs.code == 'true' || needs.plan.outputs.cli == 'true'";
  const recoveryImports = steps.find(step => step.startsWith('name: Check generated recovery import boundaries'));
  assert(recoveryImports?.includes('python3 tools/recovery_layout_sync.py --check'));
  assert(recoveryImports.includes("if: needs.plan.outputs.registry_only != 'true'"),
    'Recovery imports keep their Linux authority except for unrelated registry edits');
  const ownership = steps.find(step => step.startsWith('name: Check compiler responsibility boundaries'));
  assert(ownership?.includes('python3 tools/compiler_layout.py'));
  assert(ownership.includes("if: needs.plan.outputs.registry_only != 'true'"),
    'Compiler ownership needs only Python, including for synthetic tool edits');
  for (const step of steps) {
    if (step.includes('repository: type-rb/type-rb-go') || step.includes('actions/setup-go') ||
      step.startsWith('name: Build the pinned') ||
      (step.startsWith('name: Check ') && step !== recoveryImports && step !== ownership) ||
      step.startsWith('name: Run root')) assert(step.includes(compilerCondition), step);
  }
  const toolingStep = steps.find(step => step.startsWith('name: Verify project'));
  assert(toolingStep?.includes("if: needs.plan.outputs.registry_only != 'true'"),
    'Linux controls remain enabled for synthetic tool edits without compiler setup');
  for (const file of quickToolingTests) {
    assert(toolingStep.includes(`sh ${file}`));
    const plan = classify([file], false);
    assert.deepEqual(plan, { code: false, quick: true, compiler_units: false, documentation: false,
      memory: false, draft: false, tooling: true, cli: false, complete: false, registry_only: false, focused_darwin: false });
    assert.deepEqual(acceptance(results(plan)), []);
    for (const job of ['quick', 'macos']) {
      for (const state of ['failure', 'cancelled', 'skipped', undefined]) {
        const needs = results(plan);
        needs[job] = { result: state };
        assert.notDeepEqual(acceptance(needs), []);
      }
    }
  }
  const invalid = results(classify(['compiler/src/compiler.trb'], false));
  invalid.plan.outputs.quick = 'false';
  invalid.quick.result = 'skipped';
  assert.notDeepEqual(acceptance(invalid), [], 'code cannot bypass quick through inconsistent outputs');
});

test('controller-only test edits keep both Linux and macOS execution', () => {
  const pr = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../.github/workflows/push-validation.yml', import.meta.url), 'utf8');
  const tooling = action('tooling');
  const native = readFileSync(new URL('../.github/workflows/native-validation.yml', import.meta.url), 'utf8');
  for (const file of ['tools/ci-run-suites-test.mjs', 'tools/recovery-workspace-test.mjs']) {
    assert(pr.split('\n  quick:\n')[0].includes(file));
    assert(main.split('  native:')[0].includes(file));
    assert(tooling.includes(file));
    assert(!native.includes(file), 'the old macOS execution moved without duplication');
    const plan = classify([file], false);
    assert.equal(plan.code, false);
    assert.equal(plan.quick, false);
    assert.equal(plan.tooling, true);
    assert.deepEqual(acceptance(results(plan)), []);
  }
});

test('the required Linux CLI job runs and verifies every registered regression group', () => {
  const groups = JSON.parse(readFileSync(new URL('./ci-cli-regressions.json', import.meta.url)));
  const names = Object.values(groups).flat();
  assert.equal(new Set(names).size, names.length);
  for (const name of ['native-enum-test.py', 'native-repl-flow-test.py', 'native-callable-test.py',
    'native-integer-parsing-test.py', 'native-hash-range-test.py']) assert(groups.language.includes(name));
  assert.deepEqual(groups.selection, ['native-test-discovery-test.py', 'native-test-paths-test.py']);
  const cli = readFileSync(new URL('./native-cli-test.py', import.meta.url), 'utf8');
  assert(cli.includes('\nrun_group("language", binary, args.regression_receipts)\n'));
  const workflow = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  const build = workflow.split('\n  build:\n')[1].split('\n  cache:\n')[0];
  assert(build.includes('CLI_PLATFORM: linux-arm64'));
  const verify = 'python3 tools/cli_regressions.py verify bin/trbn "$RUNNER_TEMP/cli-regressions"';
  const steps = build.split('\n      - name: ');
  const check = steps.find(step => step.includes(verify));
  assert(check?.endsWith("        if: steps.suite.outputs.regressions == 'true'\n        run: " + verify));
  const selected = cliPlan({ platform: 'linux-arm64', lane: 'projects', focused: 'false',
    event: 'pull_request', scope: 'pull-request' });
  assert(selected.includes('regressions'));
  for (const group of Object.keys(groups)) {
    const prefix = group === 'language' ? 'native-cli-test.py bin/trbn --regression-receipts' :
      `cli_regressions.py ${group} bin/trbn`;
    const command = `python3 tools/${prefix} "$RUNNER_TEMP/cli-regressions"`;
    assert(build.indexOf(command) >= 0 && build.indexOf(command) < build.indexOf(verify), group);
    const step = steps.find(s => s.includes(command));
    const id = step.match(/^        id: (\w+)$/m)?.[1];
    assert(selected.includes(id), group + ' must run with the receipt check');
  }
  execFileSync('python3', ['-B', fileURLToPath(new URL('./cli_regressions_test.py', import.meta.url))],
    { stdio: 'pipe' });
});

test('only known, modified regression scripts with a required Linux execution route use tiered CI', () => {
  const plan = (paths, status = 'M', gate = 'tiered') =>
    classify(paths, false, gate, paths.map(path => ({ path, status })));
  for (const path of regressionInputs) {
    const paths = [path, 'compiler/src/compiler.trb'];
    const ordinary = plan(paths);
    assert.deepEqual(ordinary, { ...plan(paths, 'M', 'complete'), complete: false }, path);
    assert.equal(plan([path]).complete, false, path);
    for (const key of ['cli', 'quick', 'compiler_units', 'code', 'memory']) assert(ordinary[key], path);
    for (const state of ['skipped', 'failure', 'cancelled', undefined]) {
      assert.notDeepEqual(acceptance({ ...results(ordinary), cli: { result: state } }), []);
    }
    for (const state of ['A', 'D', 'T', 'R100', '?']) assert(plan([path], state).complete, path);
    assert(classify([path], false, 'tiered').complete);
    assert(classify([path], false, 'tiered', [{ path: 'wrong', status: 'M' }]).complete);
    assert(classify([path, path], false, 'tiered', [{ path, status: 'D' }, { path, status: 'M' }]).complete);
  }
  for (const path of ['tools/native-new-test.py', 'tools/ci-cli-regressions.json', 'tools/cli_regressions.py',
    'tools/native-bootstrap-test.py', 'tools/fixtures/file.trb', 'compiler/packages/internal/time_host.trb',
    '.github/workflows/native-cli.yml', 'tools/native-failure-recovery-test.py']) {
    assert(plan([path, 'tools/native-hash-range-test.py']).complete, path);
  }
});

test('diagnostic regression groups retain the core and CLI probes in order', () => {
  const groups = JSON.parse(readFileSync(new URL('./ci-cli-regressions.json', import.meta.url)));
  assert.deepEqual(groups.strings, ['native-string-index-test.py', 'native-string-allocation-test.py']);
  assert.deepEqual(groups.storage, ['native-root-buffer-test.py', 'native-managed-storage-test.py']);
  assert.deepEqual(groups.mark, ['native-gc-mark-test.py']);
  assert.deepEqual(groups.text, ['native-json-test.py', 'native-utf8-test.py']);
  const workflow = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  const step = workflow.split('\n        id: diagnostics\n')[1].split('\n      - name:')[0];
  assert.deepEqual([...step.matchAll(/python3 tools\/cli_regressions\.py (\w+) /g)].map(m => m[1]),
    ['strings', 'storage', 'mark', 'text']);
});

test('only the existing JSON adapter with its updated embedded source can defer recovery', () => {
  const adapter = 'compiler/packages/internal/json.trb';
  const catalog = 'compiler/src/project/official/json.trb';
  const paths = [adapter, catalog];
  const edits = paths.map(path => ({ path, status: 'M' }));
  const tiered = classify(paths, false, 'tiered', edits);
  assert.deepEqual(tiered, { ...classify(paths, false, 'complete', edits), complete: false });
  assert(tiered.compiler_units && tiered.cli && tiered.memory && tiered.quick && !tiered.focused_darwin);
  assert(classify([adapter], false, 'tiered', edits.slice(0, 1)).complete);
  for (const status of ['A', 'D', 'T', 'R100', '?']) {
    for (const path of paths) {
      const changes = edits.map(edit => edit.path === path ? { path, status } : edit);
      assert(classify(paths, false, 'tiered', changes).complete);
    }
  }
  const source = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
  const literal = JSON.stringify(source(adapter)).replaceAll('#{', '\\#{');
  assert(source(catalog).includes('def native_json_source(): String\n\treturn ' + literal + '\n'));
  assert(source('compiler/src/project/standard_library.trb').includes('return native_json_source() +'));
  assert(source('compiler/src/project/official/standard.trb').includes('import trb/internal/json as native_json'));
  assert(source('tools/native-json-test.py').includes('import trb/std/json\n'));
  assert(regressionInputs.has('tools/native-json-test.py'));
});

test('verified ORM adapters require a matching catalog edit and both database test groups', () => {
  const catalog = 'compiler/src/project/official/orm.trb';
  const groups = JSON.parse(readFileSync(new URL('./ci-cli-regressions.json', import.meta.url)));
  assert.deepEqual(groups.mysql, ['native-mysql-orm-test.py']);
  assert.deepEqual(groups.sqlite, ['native-orm-schema-test.py']);
  const quick = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  assert(quick.includes('python3 tools/official-sources.py --reference-checkout .type-rb --check'));
  const source = readFileSync(new URL('../compiler/src/project/standard_library.trb', import.meta.url), 'utf8');
  for (const path of ormInputs) {
    const name = path.split('/').at(-1).split('.')[0];
    const bytes = readFileSync(new URL('../' + path, import.meta.url), 'utf8');
    const literal = JSON.stringify(bytes).replaceAll('#{', '\\#{');
    const embedded = readFileSync(new URL('../' + catalog, import.meta.url), 'utf8');
    assert(embedded.includes(`def native_${name}_source(): String\n\treturn ${literal}\n`), name);
    assert(source.includes(`native_${name}_source()`), name);
    const paths = [path, catalog, 'tools/native-mysql-orm-test.py'];
    const changes = paths.map(path => ({ path, status: 'M' }));
    const tiered = classify(paths, false, 'tiered', changes);
    assert.deepEqual(tiered, { ...classify(paths, false, 'complete', changes), complete: false });
    assert(tiered.quick && tiered.compiler_units && tiered.memory && tiered.cli && tiered.code);
    assert(classify([path], false, 'tiered', changes.slice(0, 1)).complete);
    for (const change of changes) {
      change.status = 'A';
      assert(classify(paths, false, 'tiered', changes).complete);
      change.status = 'M';
    }
    assert.equal(recoveryModules(paths, new Set()), 'all');
  }
});

test('the tiered PR gate defers complete lanes only for ordinary compiler, CLI and conformance edits', () => {
  for (const paths of [
    ['compiler/src/compiler.trb'],
    ['compiler/src/new_mir_pass.trb', 'recovery/src/compiler/layout.trb', 'recovery/src/compiler/mutations.trb'],
    ['compiler/conformance/valid/new.trb', 'compiler/cli/repl/session.trb', 'tools/native-cli-test.py'],
    ['compiler/cli/main.trb', 'tools/recovery_stage_test.py', 'docs/architecture.md'],
  ]) {
    const tiered = classify(paths, false, 'tiered');
    assert.deepEqual(tiered, { ...classify(paths, false), complete: false }, paths.join());
    const needs = results(tiered);
    assert.equal(needs.native.result, 'skipped');
    assert.deepEqual(acceptance(needs), []);
    for (const job of ['quick', 'targets', 'cli']) {
      if (needs[job].result !== 'success') continue;
      for (const result of ['failure', 'cancelled', 'skipped', undefined]) {
        assert.notDeepEqual(acceptance({ ...needs, [job]: { result } }), [], `${paths}: ${job}: ${result}`);
      }
    }
    assert.notDeepEqual(acceptance({ ...needs, native: { result: 'success' } }), [],
      'a deferred authority cannot silently run');
  }
  for (const other of ['recovery/src/managed/mir.trb', 'recovery/src/tests/compiler/bootstrap_test.trb',
    'fixtures/recovery/programs/x.trb', 'corpus/recovery-scalar/a/main.trb', 'benchmarks/benchmarksgame/a.trb',
    'TYPE_RB_REVISION', 'compatibility/current.json', 'trbn', 'tools/build-native.sh',
    'tools/native-bootstrap-test.py', 'tools/check-bootstrap-snapshot.sh', 'tools/recovery-bootstrap.sh',
    '.github/workflows/native-validation.yml', '.github/workflows/pull-request.yml',
    'tools/ci-run-suites.mjs', 'tools/linux-amd64-targets.sh', 'unknown/file']) {
    const plan = classify(['compiler/src/compiler.trb', other], false, 'tiered');
    assert.equal(plan.complete, true, other);
    assert.deepEqual(plan, classify(['compiler/src/compiler.trb', other], false), other);
    const needs = results(plan);
    assert.equal(needs.native.result, 'success');
    assert.notDeepEqual(acceptance({ ...needs, native: { result: 'skipped' } }), [], other);
  }
  assert.equal(classify(['README.md'], false, 'tiered').complete, false);
  for (const gate of ['', 'TIERED', 'post-merge', null]) {
    assert.throws(() => classify(['compiler/src/compiler.trb'], false, gate), /Invalid CI gate/);
  }
});

test('PR workflows pass the tiered scope while main runs every complete lane', () => {
  const entry = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  const main = readFileSync(new URL('../.github/workflows/push-validation.yml', import.meta.url), 'utf8');
  const cli = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  const targets = readFileSync(new URL('../.github/workflows/linux-amd64-targets.yml', import.meta.url), 'utf8');
  assert.match(entry, /^env:\n[\s\S]*?  NATIVE_CI_GATE: tiered$/m);
  assert(!main.includes('NATIVE_CI_GATE'), 'main always plans the complete lanes');
  assert(entry.includes('complete: ${{ steps.plan.outputs.complete }}'));
  const scope = "scope: ${{ needs.plan.outputs.complete == 'true' && 'complete' || 'pull-request' }}";
  for (const job of ['cli', 'targets']) {
    const block = entry.match(new RegExp(`^  ${job}:\\n([\\s\\S]*?)(?=^  [a-z]+:)`, 'm'))?.[1];
    assert(block?.includes(scope), `${job} must follow the planned scope`);
  }
  const native = entry.match(/^  native:\n([\s\S]*?)(?=^  [a-z]+:)/m)?.[1];
  assert(native?.includes("needs.plan.outputs.complete == 'true'"));
  const quick = entry.match(/^  quick:\n([\s\S]*?)(?=^  documentation:)/m)?.[1];
  assert(quick.includes('tools/check-bootstrap-snapshot.sh "$RUNNER_TEMP/trb"'),
    'the snapshot-v4 subset check must run before merge');
  const [build, cache] = cli.split('\n  cache:\n');
  assert(build.includes('python3 tools/check-conformance-sources.py .trb/bootstrap/core/compiler'));
  assert.match(cache, /^(?:    #.*\n)*    if: inputs.scope != 'pull-request'\n/);
  assert.match(cli, /workflow_call:\n    inputs:\n      scope:[\s\S]*?default: complete/);
  assert.match(targets, /      scope:\n[^]*?default: complete\n  workflow_dispatch:/);
  for (const job of ['regress-linux-arm64', 'compare-target-neutral-evidence']) {
    const block = targets.match(new RegExp(`^  ${job}:\\n([\\s\\S]*?)(?=^    runs-on:|^    needs:)`, 'm'))?.[1];
    assert(block?.includes("if: inputs.scope != 'pull-request'"), job);
  }
  assert(!targets.match(/^  verify-linux-amd64:\n([\s\S]*?)(?=^    runs-on:)/m)[1].includes('if:'),
    'x64 target verification stays in the PR gate');
  for (const call of ['uses: ./.github/workflows/native-validation.yml', 'uses: ./.github/workflows/native-cli.yml',
    'uses: ./.github/workflows/linux-amd64-targets.yml']) assert(main.includes(call));
  assert(!/native-cli\.yml\n    with:\n      scope/.test(main), 'main CLI keeps the complete default');
  assert.match(main, /concurrency:\n  group: native-main-validation-\$\{\{ github.event_name \}\}\n  cancel-in-progress: false/);
  assert(main.includes("- cron: '17 18 * * *'"), 'daily full recovery is retained');
  assert(main.includes('if test "$GITHUB_EVENT_NAME" = schedule; then'));
  assert(main.includes('recovery_modules: ${{ steps.plan.outputs.recovery_modules }}'));
  assert(main.includes('recovery_modules: ${{ needs.plan.outputs.recovery_modules }}'));
  const nativeValidation = readFileSync(new URL('../.github/workflows/native-validation.yml', import.meta.url), 'utf8');
  assert(nativeValidation.includes("TYPE_RB_NATIVE_RECOVERY_MODULES: ${{ inputs.recovery_modules || 'all' }}"));
  assert(main.includes('--workflow push-validation.yml') && main.includes('--status success'));
  assert(main.includes('git merge-base --is-ancestor "$sha" "$GITHUB_SHA"'));
  assert(main.includes('git hash-object -t tree /dev/null'), 'no validated ancestor plans everything');
  assert(main.includes('needs: [plan, native, targets, cli, macos, memory, documentation, comparison]'));
  assert(main.includes('node tools/ci-plan.mjs accept-main'));
  assert(main.includes('gh issue create') && main.includes('gh issue close'));
});

test('main acceptance requires every lane planned for changes since the last validated commit', () => {
  const lanes = { code: true, documentation: true, memory: true, tooling: true, cli: true };
  const needs = {
    plan: { result: 'success', outputs: Object.fromEntries(Object.entries(lanes).map(([k, v]) => [k, String(v)])) },
    macos: { result: 'success', outputs: { checks: 'memory,tooling,network,cache' } },
    ...Object.fromEntries(['native', 'targets', 'cli', 'memory', 'documentation', 'comparison']
      .map(job => [job, { result: 'success' }])),
  };
  assert.deepEqual(mainAcceptance(needs), []);
  for (const job of ['native', 'targets', 'cli', 'memory', 'macos', 'documentation', 'comparison']) {
    for (const result of ['failure', 'cancelled', 'skipped', undefined]) {
      assert.notDeepEqual(mainAcceptance({ ...needs, [job]: { result } }), [], `${job}: ${result}`);
    }
  }
  const documentation = structuredClone(needs);
  for (const key of ['code', 'memory', 'tooling', 'cli']) documentation.plan.outputs[key] = 'false';
  for (const job of ['native', 'targets', 'cli', 'memory', 'macos', 'comparison']) documentation[job].result = 'skipped';
  documentation.macos.outputs.checks = '';
  assert.deepEqual(mainAcceptance(documentation), []);
  documentation.native.result = 'success';
  assert.notDeepEqual(mainAcceptance(documentation), [], 'planned and executed lanes must agree');
  const malformed = structuredClone(needs);
  delete malformed.plan.outputs.cli;
  assert.notDeepEqual(mainAcceptance(malformed), []);
  assert.notDeepEqual(mainAcceptance({ ...needs, plan: { result: 'failure' } }), []);
  assert.notDeepEqual(mainAcceptance({}), []);
});

test('the planner CLI reads the PR gate, ignores it on main and reports deferred lanes', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-ci-gate-test-'));
  const git = (args, input) => execFileSync('git', [
    '-c', 'user.name=CI Test', '-c', 'user.email=ci-test@example.invalid',
    '-c', 'commit.gpgsign=false', ...args,
  ], { cwd: directory, encoding: 'utf8', input }).trim();
  const planner = fileURLToPath(new URL('./ci-plan.mjs', import.meta.url));
  try {
    git(['init']);
    const emptyTree = git(['mktree'], '');
    const base = git(['commit-tree', emptyTree], 'Base\n');
    const blob = git(['hash-object', '-w', '--stdin'], 'Synthetic\n');
    const src = git(['mktree'], `100644 blob ${blob}\tcompiler.trb\n`);
    const compiler = git(['mktree'], `040000 tree ${src}\tsrc\n`);
    const head = git(['commit-tree', git(['mktree'], `040000 tree ${compiler}\tcompiler\n`), '-p', base], 'Code\n');
    const plan = (args, gate) => Object.fromEntries(execFileSync(process.execPath, [planner, ...args], {
      cwd: directory, encoding: 'utf8',
      env: plannerEnv({ NATIVE_MIR_COST_MODE: 'mir-migration', ...(gate ? { NATIVE_CI_GATE: gate } : {}) }),
    }).trim().split('\n').map(row => row.split('=')));
    assert.equal(plan([base, head, 'false']).complete, 'true', 'an unset gate stays complete');
    assert.equal(plan([base, head, 'false'], 'tiered').complete, 'false');
    assert.equal(plan([base, head, 'false', 'push'], 'tiered').complete, 'true');
    assert.equal(plan([emptyTree, head, 'false', 'push']).code, 'true', 'the empty tree plans every path');
    assert.throws(() => plan([base, head, 'false'], 'invalid'));

    const portable = 'compiler/src/frontend/parse.trb';
    mkdirSync(join(directory, 'compiler/src/frontend'), { recursive: true });
    const change = content => {
      writeFileSync(join(directory, portable), content);
      git(['add', portable]);
      git(['commit', '-m', 'Update synthetic parser']);
      return git(['rev-parse', 'HEAD']);
    };
    const before = change('parse\n');
    const normal = change('parse_expression\n');
    const focused = (from, to) => plan([from, to, 'false'], 'tiered').focused_darwin;
    assert.equal(focused(before, normal), 'true');
    for (const source of ['if darwin_arm64\n', 'call $pow(d %left, d %right)\n', 'raw\0data\n',
      'child.send_signal(signal.SIGINT)\n', 'os.fork()\n', 'termios.tcgetattr(fd)\n',
      'x'.repeat(1024 * 1024)]) {
      const sensitive = change(source);
      assert.equal(focused(normal, sensitive), 'false');
      assert.equal(focused(sensitive, change('parse_expression\n')), 'false');
    }
    const branch = change('if darwin_arm64\n  parse_expression\nend\n');
    const constant = change('if darwin_arm64\n  parse_atom\nend\n');
    change('parse_atom\n');
    assert.equal(focused(branch, constant), 'false', 'an unchanged platform branch still selects detailed coverage');

    const summary = join(directory, 'summary.md');
    const needs = results(classify(['compiler/src/compiler.trb'], false, 'tiered'));
    const output = execFileSync(process.execPath, [planner, 'accept'], {
      encoding: 'utf8', env: { ...process.env, NEEDS_JSON: JSON.stringify(needs), GITHUB_STEP_SUMMARY: summary },
    });
    assert.match(output, /Pre-merge lanes passed/);
    assert.match(readFileSync(summary, 'utf8'), /run on main after merge/);
    const complete = results(classify(['compiler/src/compiler.trb'], false));
    assert.doesNotMatch(execFileSync(process.execPath, [planner, 'accept'], {
      encoding: 'utf8', env: { ...process.env, NEEDS_JSON: JSON.stringify(complete), GITHUB_STEP_SUMMARY: '' },
    }), /Pre-merge lanes passed/);
    assert.throws(() => execFileSync(process.execPath, [planner, 'accept-main'], {
      encoding: 'utf8', stdio: 'pipe', env: { ...process.env, NEEDS_JSON: '{}' },
    }));
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

const registry = 'tools/native-language-cases.json';
const registryViews = ['docs/native-language-feature-inventory.md', 'docs/capabilities/ordinary-language.js'];
const modified = paths => paths.map(path => ({ path, status: 'M' }));

test('only known portable edits may focus Darwin with no other change to the PR plan', () => {
  const plan = (paths, draft = false, gate = 'tiered') => classify(paths, draft, gate, modified(paths));
  const source = 'compiler/src/mir/analysis/forwarding.trb';
  for (const path of [source, 'compiler/src/frontend/syntax/syntax_forms_test.trb',
    'compiler/cli/format/printer.trb', 'compiler/cli/script_source.trb', 'tools/native-enum-test.py',
    'compiler/src/backend/qbe/runtime/hash_runtime.trb', 'compiler/src/backend/qbe/runtime/string_sequences.trb',
    'compiler/src/backend/qbe/emit/constants_test.trb', 'compiler/src/backend/qbe/emit/numeric.trb']) {
    const paths = [path, 'README.md'];
    const focused = plan(paths);
    assert.equal(focused.focused_darwin, true, path);
    assert.deepEqual({ ...focused, focused_darwin: false },
      { ...classify(paths, false, 'tiered'), complete: false });
    const needs = results(focused);
    assert.deepEqual(acceptance(needs), []);
    assert.match(needs.macos.outputs.checks, /platform,compiler_units$/);
    for (const checks of ['', 'platform', 'network,compiler_units']) {
      assert(acceptance({ ...needs, macos: { result: 'success', outputs: { checks } } }).length);
    }
    for (const [key, value] of Object.entries({
      draft: 'true', complete: 'true', compiler_units: 'false', focused_darwin: undefined,
    })) {
      const broken = results(focused);
      broken.plan.outputs[key] = value;
      assert(acceptance(broken).length);
    }
    assert.equal(plan(paths, true).focused_darwin, false);
    assert.equal(plan(paths, false, 'complete').focused_darwin, false);
    for (const status of ['A', 'D', 'R', 'T', '?']) {
      assert.equal(classify([path], false, 'tiered', [{ path, status }]).focused_darwin, false);
    }
  }
  for (const path of ['compiler/cli/host.trb', 'compiler/cli/jobs_worker_runtime.trb',
    'compiler/src/backend/qbe/runtime/stack_overflow.trb', 'compiler/src/unknown.trb',
    'compiler/src/testing/qbe_runner.trb', 'compiler/src/support/path.trb',
    'compiler/src/tests/compiler/execution_test.trb', 'compiler/src/frontend/providers/path_source.trb',
    'compiler/src/backend/qbe/runtime/number_parsing.trb', 'compiler/src/backend/qbe/runtime/hash_runtime_test.trb',
    'compiler/src/frontend/resolution/process_intrinsics.trb', 'compiler/src/mir/model/filesystem_contract.trb',
    'compiler/src/mir/lowering/darwin_arm64.trb', 'compiler/src/frontend/providers/jobs_dialect.trb',
    'compiler/src/testing/unknown.py', 'compiler/cli/repl/editor.trb', 'trbn', 'tools/native-cli-key-test.py',
    'tools/native-process-test.py', 'tools/native-worker-lifecycle-test.py', 'tools/build-native.sh',
    'tools/native-callable-test.py', 'tools/native_cli_interrupts.py',
    'tools/ci-plan.mjs', '.github/workflows/native-cli.yml', 'recovery/src/compiler/layout.trb',
    'tools/native-language-cases.json', 'TYPE_RB_REVISION', 'unknown']) {
    assert.equal(plan([source, path]).focused_darwin, false, path);
  }
});

test('a focused macOS job must exercise host ABI checks without publishing archives', () => {
  const inputs = { memory: true, tooling: true, network: true, cache: false, compiler_units: true, focused_darwin: true };
  const steps = macSteps(inputs);
  assert(macReport(inputs, steps).errors.length);
  steps.network_archive.outcome = 'skipped';
  const report = macReport(inputs, steps);
  assert.deepEqual(report.errors, []);
  assert.equal(report.checks, 'memory,tooling,platform,compiler_units');
  for (const id of ['network_abi', 'network_time', 'network_float', 'network', 'compiler_units']) {
    assert(macReport(inputs, { ...steps, [id]: undefined }).errors.length);
  }
  assert(macReport({ ...inputs, focused_darwin: false }, steps).errors.length);
  assert(macReport({ ...inputs, cache: true }, steps).errors.length);
  const pr = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  assert.equal(pr.split("focused_darwin: ${{ needs.plan.outputs.focused_darwin == 'true' }}").length, 3);
  assert(!readFileSync(new URL('../.github/workflows/push-validation.yml', import.meta.url), 'utf8')
    .includes('focused_darwin'));
  assert(macWorkflow.includes('platform_only: ${{ inputs.focused_darwin }}'));
  const network = action('network').split('\n    - name: ');
  for (const tool of ['native-filesystem-abi-test.py', 'native-float-decimal-test.py', 'native-time-host-test.py']) {
    const block = network.find(step => step.includes(tool));
    assert(block && !block.includes('platform_only'), tool);
  }
  assert(network.find(step => step.includes('build-oidc-dependencies.py')).includes("if: inputs.platform_only != 'true'"));
});

test('four Linux lanes retain the full suite and Darwin is independent of their producers', () => {
  const workflow = readFileSync(new URL('../.github/workflows/native-cli.yml', import.meta.url), 'utf8');
  const [build, linux] = workflow.split('\n  build:\n')[1].split('\n  linux:\n');
  assert(!build.includes('needs:'));
  assert(build.includes('    steps: &cli-checks'));
  assert.match(linux, /needs: \[linux-compiler, linux-libraries\]/);
  assert.match(linux, /lane: \[language, projects, services, workers\]/);
  assert.match(linux, /linux-package:\n    needs: \[linux, linux-compiler, linux-libraries\]/);
  assert.equal(linux.split('steps: *cli-checks').length, 3);
  for (const name of ['compiler', 'libraries']) {
    assert(workflow.includes('python3 tools/ci_cli_inputs.py ' + name + ' "$RUNNER_TEMP/cli-bundle"'));
    assert.equal(linux.split('needs.linux-' + name + '.outputs.digest').length, 3);
  }
  const restore = build.indexOf('tools/ci_cli_inputs.py restore');
  assert(restore >= 0 && restore < build.indexOf('id: project_tests'));
  assert.match(build, /Require the selected CLI coverage\n        if: always\(\)[^]*?node tools\/ci-plan.mjs check-cli/);
  const blocks = build.split('\n      - name: ');
  const ids = [...build.matchAll(/^\s+id: (\w+)$/gm)].map(m => m[1]).filter(id => id !== 'suite');
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ids) {
    const block = blocks.find(step => step.includes('\n        id: ' + id + '\n'));
    assert(block.includes("if: steps.suite.outputs." + id + " == 'true'"), id);
  }
  const plan = (lane, focused = 'false') => ({
    platform: lane === 'darwin' ? 'darwin-arm64' : 'linux-arm64',
    lane, focused, event: 'pull_request', scope: 'pull-request',
  });
  const darwin = cliPlan(plan('darwin'));
  const tasks = Object.keys(linuxSteps).flatMap(lane => cliPlan(plan(lane)));
  const setup = ['node', 'bun', 'ruby', 'typescript', 'setup_go'];
  const tsc = blocks.find(step => step.includes('id: typescript\n'));
  assert(tsc.includes('npm install --global "typescript@$(cat .typescript-version)"'));
  for (const [lane, id] of [['projects', 'scripts'], ['workers', 'script_jobs']]) {
    const selected = cliPlan(plan(lane));
    assert(selected.includes(id));
    for (const tool of setup) assert(selected.includes(tool), lane + ' needs ' + tool);
    assert(workflow.indexOf(tsc) < workflow.indexOf('id: ' + id + '\n'));
  }
  // A clean worker runner does not inherit downloads from the projects job.
  for (const lane of ['darwin', 'workers']) {
    const order = ids.filter(id => cliPlan(plan(lane)).includes(id));
    const sequence = order.filter(id => ['setup_go', 'submission', 'go_jobs'].includes(id));
    assert.deepEqual(sequence, ['setup_go', 'submission', 'go_jobs'], lane);
  }
  assert.match(blocks.find(step => step.includes('id: submission\n')), /native-orm-schema-test\.py --native bin\/trbn --go-submission/);
  assert.match(blocks.find(step => step.includes('id: go_jobs\n')), /native-worker-lifecycle-test\.py --native bin\/trbn --go /);
  const linuxTests = tasks.filter(id => !setup.includes(id));
  assert.equal(new Set(linuxTests).size, linuxTests.length);
  const built = ['fixed_point', 'build_http', 'build_sqlite', 'build_oidc', 'reuse'];
  for (const id of darwin) assert(tasks.includes(id) || built.includes(id), id);
  assert(!tasks.includes('host_cli') && !darwin.includes('host_cli'));
  assert(cliPlan(plan('darwin', 'true')).includes('host_cli'));
  assert.deepEqual(new Set([...darwin, ...tasks, ...hostSteps]), new Set(ids));
  for (const id of ['scripts', 'script_jobs', 'mysql', 'mysql_jobs', 'accounting', 'regressions']) {
    assert(tasks.includes(id) && !darwin.includes(id));
  }
  assert.deepEqual(linuxSteps.package, ['package']);
  const host = blocks.filter(step => hostSteps.some(id => step.includes('\n        id: ' + id + '\n'))).join('\n');
  assert.equal(workflow.split('needs: linux-crypto').length, 3);
  assert.equal(workflow.split('needs.linux-crypto.outputs.digest').length, 3);
  assert.equal(workflow.split('./trbn --version').length, 4, 'both fixed points and the shared reuse check');
  assert(action('network').includes('--sha256 "$CRYPTO_DIGEST" --target "$PLATFORM"'));
  const subset = blocks.find(step => step.includes('\n        id: host_cli\n'));
  assert(subset.includes("if: steps.suite.outputs.host_cli == 'true'"));
  for (const test of ['native_cli_interrupts.py', 'native-repl-flow-test.py', 'native-callable-test.py',
    'native-git-package-test.py', 'native-time-test.py']) {
    assert(subset.includes('python3 tools/' + test + ' bin/trbn'), test);
  }
  const full = readFileSync(new URL('./native-cli-test.py', import.meta.url), 'utf8');
  assert(full.includes('verify_run_interrupt(binary, root, env)'));
  assert(full.includes('verify_terminal(binary, root, env, version)'));
  assert(host.includes('python3 tools/native-web-network-test.py bin/trbn --libraries bin/network\n'));
  for (const probe of ['./trbn --version', 'native-network-distribution-test.py', 'native-crypto-test.py',
    'native-process-test.py', 'native-cli-key-test.py', 'native-repl-editor-test.py', 'native-repl-usability-test.py',
    'native-time-service-test.py', 'native-filesystem-test.py', 'native-filesystem-check-test.py',
    'native-worker-lifecycle-test.py --native bin/trbn --report']) assert(host.includes(probe), probe);
  assert(!host.includes('--quick'));
  for (const lane of ['darwin', ...Object.keys(linuxSteps)]) {
    for (const flag of ['true', 'false']) {
      const request = plan(lane, flag);
      const selected = cliPlan(request);
      if (lane !== 'darwin') assert.deepEqual(selected, cliPlan(plan(lane)));
      const steps = Object.fromEntries(ids.map(id =>
        [id, { outcome: selected.includes(id) ? 'success' : 'skipped' }]));
      assert.deepEqual(cliCoverage(request, steps), []);
      for (const id of ids) {
        for (const outcome of [undefined, 'failure', 'cancelled', 'success', 'skipped']) {
          if (steps[id].outcome === outcome) continue;
          assert(cliCoverage(request, { ...steps, [id]: { outcome } }).length, id);
        }
      }
      for (const event of ['push', 'schedule', 'workflow_dispatch']) {
        const other = { ...request, event, scope: 'complete' };
        if (flag === 'true') assert.throws(() => cliPlan(other));
        else assert.deepEqual(cliPlan(other), selected);
      }
    }
  }
  assert.throws(() => cliPlan(plan('unknown')));
  assert.throws(() => cliPlan({ ...plan('darwin'), platform: 'linux-arm64' }));
  execFileSync('python3', ['-B', fileURLToPath(new URL('./ci_cli_inputs_test.py', import.meta.url))],
    { stdio: 'pipe' });
});

test('only modified registry and exact generated views select the tiered PR exception', () => {
  for (const paths of [[registry], [registry, registryViews[0]], [registry, registryViews[1]],
    [registry, ...registryViews]]) {
    for (const draft of [false, true]) {
      const plan = classify(paths, draft, 'tiered', modified(paths));
      assert.deepEqual(plan, { code: false, quick: true, compiler_units: false, documentation: true,
        memory: false, draft, tooling: false, cli: true, complete: false, registry_only: true, focused_darwin: false });
      assert.deepEqual(acceptance(results(plan)), []);
      assert.equal(classify(paths, draft, 'complete', modified(paths)).registry_only, false);
      assert.equal(classify(paths, draft, 'complete', modified(paths)).compiler_units, true);
      for (const changes of [undefined, null, [], new Array(paths.length), modified(paths).slice(1),
        [...modified(paths), { path: 'unknown', status: 'M' }]]) {
        assert.equal(classify(paths, draft, 'tiered', changes).registry_only, false);
      }
      for (let index = 0; index < paths.length; index++) {
        for (const status of ['A', 'D', 'T', 'R100', 'C100', 'U', 'X', '', undefined]) {
          const changes = modified(paths);
          changes[index].status = status;
          const fallback = classify(paths, draft, 'tiered', changes);
          assert.equal(fallback.registry_only, false, `${paths[index]}: ${status}`);
          assert.equal(fallback.compiler_units, true);
        }
      }
    }
  }
  for (const other of ['compiler/src/mir.trb', 'compiler/cli/main.trb',
    'tools/native-language-coverage.py', 'tools/native-language-coverage-test.py',
    'tools/project-scenarios.py', 'tools/ci-plan.mjs', 'tools/recovery_stage_test.py',
    '.github/workflows/pull-request.yml', 'docs/other.md', 'README.md',
    'docs/capabilities/new.js', registry + '.unknown', 'unknown/file']) {
    const paths = [registry, other];
    assert.deepEqual(classify(paths, false, 'tiered', modified(paths)), classify(paths, false, 'tiered'), other);
    assert.equal(classify(paths, false, 'tiered', modified(paths)).compiler_units, true, other);
  }
  assert.equal(classify(registryViews, false, 'tiered', modified(registryViews)).registry_only, false);
  assert.equal(classify([registry], false, 'tiered', [{ path: registryViews[0], status: 'M' }]).registry_only, false);
});

test('registry acceptance requires language jobs and rejects inconsistent exception outputs', () => {
  const plan = classify([registry], false, 'tiered', modified([registry]));
  const output = execFileSync(process.execPath, [fileURLToPath(new URL('ci-plan.mjs', import.meta.url)), 'accept'], {
    encoding: 'utf8', env: { ...process.env, NEEDS_JSON: JSON.stringify(results(plan)), GITHUB_STEP_SUMMARY: '' },
  });
  assert.match(output, /Registry-only validation passed/);
  assert.doesNotMatch(output, /Native recovery.*run on main/);
  for (const job of ['quick', 'documentation', 'cli']) {
    for (const state of ['failure', 'cancelled', 'skipped', 'pending', undefined]) {
      const needs = results(plan);
      needs[job] = state ? { result: state } : undefined;
      assert.notDeepEqual(acceptance(needs), [], `${job}: ${state}`);
    }
  }
  for (const key of Object.keys(plan)) {
    const needs = results(plan);
    delete needs.plan.outputs[key];
    assert.notDeepEqual(acceptance(needs), [], `missing ${key}`);
    needs.plan.outputs[key] = 'unknown';
    assert.notDeepEqual(acceptance(needs), [], `malformed ${key}`);
    if (key === 'draft') continue;
    const inconsistent = results({ ...plan, [key]: !plan[key] });
    assert.notDeepEqual(acceptance(inconsistent), [], `inconsistent ${key}`);
  }
  const extra = results(plan);
  extra.macos.outputs.checks += ',compiler_units,tooling';
  assert.notDeepEqual(acceptance(extra), []);
  for (const job of ['native', 'targets', 'memory']) {
    const needs = results(plan);
    needs[job].result = 'success';
    assert.notDeepEqual(acceptance(needs), [], `unexpected ${job}`);
  }
});

test('registry quick retains the reference oracle and views while skipping unrelated steps', () => {
  const entry = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  assert(entry.includes('registry_only: ${{ steps.plan.outputs.registry_only }}'));
  const quick = entry.match(/^  quick:\n([\s\S]*?)(?=^  macos:)/m)?.[1];
  const steps = quick.split('      - ').slice(1);
  for (const name of ['Check generated recovery import boundaries',
    'Check formatting and core types',
    'Check the Native compiler closure against snapshot v4', 'Verify project and cost tooling on Linux',
    'Verify project scenarios against the exact reference compiler', 'Run root units and focused MIR correctness tests']) {
    const step = steps.find(step => step.startsWith(`name: ${name}\n`));
    assert(step?.includes("needs.plan.outputs.registry_only != 'true'"), name);
  }
  for (const step of steps.filter(step => step.includes('repository: type-rb/type-rb-go') ||
    step.includes('actions/setup-go') || step.startsWith('name: Build the pinned') ||
    step.startsWith('name: Check canonical compatibility') || step.startsWith('name: Verify language fixtures') ||
    step.startsWith('name: Retain reference language') ||
    step.startsWith('name: Check that the coverage views'))) {
    assert(!step.includes('registry_only'), 'Registry edits retain reference setup, all observations and views');
    assert(step.includes("needs.plan.outputs.cli == 'true'"));
  }
});

test('real Git change statuses enable registry edits but exclude additions, deletions, renames and type changes', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'native-ci-registry-test-'));
  const git = (...args) => execFileSync('git', ['-c', 'user.name=CI Test',
    '-c', 'user.email=ci-test@example.invalid', '-c', 'commit.gpgsign=false',
    '-c', 'core.hooksPath=/dev/null', ...args], { cwd: directory, encoding: 'utf8', stdio: 'pipe' }).trim();
  const planner = fileURLToPath(new URL('ci-plan.mjs', import.meta.url));
  const write = (path, contents) => {
    mkdirSync(join(directory, path, '..'), { recursive: true });
    writeFileSync(join(directory, path), contents);
  };
  try {
    git('init');
    for (const path of [registry, ...registryViews]) write(path, 'Original\n');
    git('add', '.');
    git('commit', '-m', 'Synthetic existing registry and views');
    const base = git('rev-parse', 'HEAD');
    const check = async (expected, statuses) => {
      git('add', '-A');
      git('commit', '-m', 'Synthetic registry delta');
      const head = git('rev-parse', 'HEAD');
      const changes = await changedFiles(base, head, directory);
      assert.deepEqual(changes.map(change => change.status).sort(), statuses.sort());
      const run = mode => Object.fromEntries(execFileSync(process.execPath,
        [planner, base, head, 'false', ...(mode ? [mode] : [])], {
          cwd: directory, encoding: 'utf8', env: plannerEnv({ NATIVE_CI_GATE: 'tiered' }),
        }).trim().split('\n').map(row => row.split('=')));
      assert.equal(run().registry_only, String(expected));
      assert.equal(run().compiler_units, String(!expected));
      assert.equal(run('push').registry_only, 'false', 'Main never uses the PR exception');
      git('reset', '--hard', base);
    };
    write(registry, 'Modified\n');
    await check(true, ['M']);
    for (const path of [registry, ...registryViews]) write(path, 'Modified\n');
    await check(true, ['M', 'M', 'M']);
    rmSync(join(directory, registry));
    await check(false, ['D']);
    write(registry, 'Modified\n');
    rmSync(join(directory, registryViews[0]));
    await check(false, ['D', 'M']);
    renameSync(join(directory, registry), join(directory, 'tools/renamed.json'));
    await check(false, ['A', 'D']);
    write(registry, 'Modified\n');
    renameSync(join(directory, registryViews[0]), join(directory, registryViews[1]));
    await check(false, ['D', 'M']);
    rmSync(join(directory, registry));
    symlinkSync('../docs/native-language-feature-inventory.md', join(directory, registry));
    await check(false, ['T']);
    write(registry, 'Modified\n');
    write('unknown\npath', 'Added\n');
    await check(false, ['A', 'M']);
    // Reversing a deletion is an addition, even when the path is allowlisted.
    git('rm', registry);
    git('commit', '-m', 'Synthetic absent registry');
    const absent = git('rev-parse', 'HEAD');
    write(registry, 'Restored\n');
    git('add', '.');
    git('commit', '-m', 'Synthetic added registry');
    const changes = await changedFiles(absent, git('rev-parse', 'HEAD'), directory);
    assert.deepEqual(changes, [{ status: 'A', path: registry }]);
    assert.equal(classify([registry], false, 'tiered', changes).registry_only, false);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('macOS validation preserves independent deadlines, evidence and standalone CLI coverage', () => {
  const source = key => readFileSync(new URL(`../.github/workflows/${key}.yml`, import.meta.url), 'utf8');
  const cli = source('native-cli');
  const pr = source('pull-request');
  const main = source('push-validation');
  for (const workflow of [pr, main]) {
    assert.match(workflow, /uses: \.\/\.github\/workflows\/native-cli.yml\n    with:\n      grouped_macos: true/);
    assert.match(workflow, /uses: \.\/\.github\/workflows\/ci-macos.yml/);
    assert(workflow.includes("tooling: ${{ needs.plan.outputs.tooling == 'true' }}"));
  }
  const ready = "needs.plan.outputs.cli == 'true' && needs.plan.outputs.draft == 'false'";
  assert(pr.includes("network: ${{ " + ready + " }}"));
  assert(pr.includes("cache: ${{ " + ready + " && needs.plan.outputs.complete == 'true' }}"));
  for (const key of ['network', 'cache']) assert(main.includes(key + ": ${{ needs.plan.outputs.cli == 'true' }}"));
  assert(!main.includes('compiler_units:'));
  assert(cli.includes("if: github.event_name == 'workflow_dispatch' || !inputs.grouped_macos"));
  assert(cli.includes("cache: ${{ inputs.scope != 'pull-request' }}"));
  assert(cli.includes('uses: ./.github/actions/ci-network'));
  const deadlines = { memory: 120, tooling: 10, network: 25, cache: 90, compiler_units: 60 };
  const steps = macWorkflow.split('\n      - name: ').slice(1);
  const blocks = steps.filter(block => !block.includes('uses: actions/upload-artifact') && !block.includes('id: memory_reset'));
  const ids = steps.map(block => block.match(/\n        id: (\w+)/)[1]);
  assert.deepEqual(ids, ['memory', 'memory_log', 'memory_reset', 'tooling', 'network', 'network_abi', 'network_time', 'network_float',
    'network_archive', 'cache', 'cache_log', 'compiler_units', 'compiler_log', 'report']);
  for (const [index, [name, limit]] of Object.entries(deadlines).entries()) {
    const block = blocks[index];
    assert(block.includes('!cancelled() && inputs.' + name + ' }}'));
    assert(block.includes('continue-on-error: true'));
    assert(block.includes(`timeout-minutes: ${limit}\n`));
    assert(block.includes('uses: ./.github/actions/ci-' + (name === 'memory' ? 'worker-memory' : name.replace('_', '-'))));
    if (name === 'network' || name === 'cache') assert(block.includes('platform: darwin-arm64'));
  }
  assert(Number(macWorkflow.match(/^    timeout-minutes: (\d+)$/m)[1]) >=
    steps.reduce((total, block) => total + Number(block.match(/timeout-minutes: (\d+)/)?.[1] ?? 0), 10));
  assert(blocks.at(-1).includes('if: always()'));
  assert(blocks.at(-1).includes('node tools/ci-plan.mjs report-macos'));
  assert(macWorkflow.includes('checks: ${{ steps.report.outputs.checks }}'));
  assert(macWorkflow.includes('value: ${{ jobs.verify.outputs.checks }}'));
  // Receipts must start with a fresh deadline even when the composite timed out.
  const uploads = steps.filter(block => block.includes('uses: actions/upload-artifact@v6'));
  const evidence = [
    ['memory', 'runtime-worker-darwin-arm64', 30],
    ['network', 'filesystem-abi-darwin-arm64', 14],
    ['network', 'time-host-darwin-arm64', 14],
    ['network', 'float-decimal-darwin-arm64', 30],
    ['network', 'network-darwin-arm64', 30],
    ['cache', 'native-cli-cache-darwin-arm64', 30],
    ['compiler_units', 'compiler-units-${{ github.run_id }}-${{ github.run_attempt }}', 30],
  ];
  assert.equal(uploads.length, evidence.length);
  for (const [index, [input, name, days]] of evidence.entries()) {
    const block = uploads[index];
    const archive = name === 'network-darwin-arm64';
    const guard = archive ? " && !inputs.focused_darwin && steps.network.outcome == 'success'" : '';
    assert(block.includes(`if: always() && inputs.${input}${guard}\n`));
    assert(block.includes('continue-on-error: true'));
    assert(block.includes(`timeout-minutes: ${archive ? 10 : 5}\n`));
    const options = block.split('        with:\n')[1].trim();
    assert(options.startsWith('name: ' + name + '\n') && options.endsWith('retention-days: ' + days));
    if (input === 'memory') {
      for (const path of ['qbe-1.3/build-info.json', 'build-evidence', 'release/selection.txt',
        'worker-smoke-evidence', 'workflow-evidence']) {
        assert(options.includes('${{ runner.temp }}/worker-memory/' + path + '\n'));
      }
      continue;
    }
    if (input === 'compiler_units') {
      for (const path of ['qbe-1.3/build-info.json', 'compiler-units.log', 'compiler-units.status']) {
        assert(options.includes('${{ runner.temp }}/' + path + '\n'));
      }
      continue;
    }
    // Matrix jobs retain the same artifact contracts and must not double-upload on Darwin arm64.
    const matrix = action(input).split('\n    - ').find(step =>
      step.includes('name: ' + name.replace('darwin-arm64', '${{ inputs.platform }}') + '\n'));
    const condition = archive ? 'if: ' : 'if: always() && ';
    assert(matrix.includes(condition + "inputs.platform != 'darwin-arm64'\n"));
    const matrixOptions = matrix.split('      with:\n')[1].replace('${{ inputs.platform }}', 'darwin-arm64');
    assert.deepEqual(matrixOptions.trim().split('\n').map(x => x.trim()), options.split('\n').map(x => x.trim()));
  }
  assert.match(action('cache'), /name: linux-prerequisites-cache\n[^]*?retention-days: 14/);
});

test('worker memory uses one Darwin allocation and preserves manual oracles and both evidence sets', () => {
  const workflow = name => readFileSync(new URL('../.github/workflows/' + name + '.yml', import.meta.url), 'utf8');
  for (const name of ['pull-request', 'push-validation']) {
    const source = workflow(name);
    const selected = "needs.plan.outputs.memory == 'true'" +
      (name === 'pull-request' ? " && needs.plan.outputs.draft == 'false'" : '');
    assert(source.includes('memory: ${{ ' + selected + ' }}\n      cost_mode: mir-migration'));
    assert(source.includes('  memory:\n    needs: plan\n    if: ' + selected +
      '\n    uses: ./.github/workflows/runtime-worker-memory.yml\n    with:\n      cost_mode: mir-migration\n      grouped_macos: true'));
    const comparison = source.split('\n  comparison:\n')[1].split('\n  acceptance:\n')[0];
    assert(comparison.includes('needs: [macos, memory]'));
    assert(comparison.includes("if: needs.macos.result == 'success' && needs.memory.result == 'success'"));
    assert(comparison.includes('runs-on: ubuntu-24.04'));
    assert(comparison.includes('uses: ./.github/actions/ci-worker-compare'));
    assert(!comparison.includes('continue-on-error'));
  }
  assert.equal(macWorkflow.match(/runs-on: macos-15/g).length, 1);
  assert(macWorkflow.includes('NATIVE_MIR_COST_MODE: ${{ inputs.cost_mode }}'));
  assert(macWorkflow.includes('target: darwin-arm64'));
  assert.match(macWorkflow, /id: memory_reset[^]*?uses: actions\/checkout@v5[^]*?id: tooling/);
  assert(Number(macWorkflow.match(/^    timeout-minutes: (\d+)$/m)[1]) <= 360);
  const standalone = workflow('runtime-worker-memory');
  assert(standalone.includes(`fromJSON(inputs.grouped_macos && '["linux-arm64"]' || '["darwin-arm64","linux-arm64"]')`));
  assert(standalone.includes("matrix.target == 'linux-arm64' && 'ubuntu-24.04-arm' || 'macos-15'"));
  assert(standalone.includes('target: ${{ matrix.target }}\n          release_tag: ${{ inputs.release_tag }}'));
  assert(standalone.includes('if: inputs.grouped_macos != true\n    needs: verify-target'));
  for (const target of ['memory', 'compare']) {
    assert(standalone.includes('uses: ./.github/actions/ci-worker-' + target));
  }
  const memory = action('worker-memory');
  assert(memory.includes('tools/bootstrap-seed-download.sh'));
  assert(memory.includes('tools/runtime-worker-soak/verify-build-trace.sh'));
  const modes = memory.split('\n    - name: ').filter(step => step.includes('runtime-worker-soak.sh'));
  assert.equal(modes.length, 4);
  for (const mode of ['smoke', 'asan', 'valgrind', 'formal']) {
    const step = modes.find(block => block.includes('\n          ' + mode + ' '));
    assert(step, mode);
    if (mode === 'smoke') assert(!step.includes('if:'));
    else assert(step.includes("if: github.event_name == 'workflow_dispatch' && inputs.target == 'linux-arm64'"));
    assert(standalone.includes('/worker-memory/worker-' + mode + '-evidence'));
  }
  assert(action('worker-compare').includes('/bin/sh tools/ci-worker-compare.sh "$RUNNER_TEMP/worker-comparison"'));
});

test('both gates reject missing or unsuccessful cross-target comparison even after both hosts pass', () => {
  const script = fileURLToPath(new URL('ci-plan.mjs', import.meta.url));
  const plan = classify(['compiler/src/compiler.trb'], false);
  for (const command of ['accept', 'accept-main']) {
    const needs = results(plan);
    if (command === 'accept-main') needs.macos.outputs.checks = 'memory,tooling,network,cache';
    const run = result => {
      const jobs = { ...needs, comparison: result === undefined ? undefined : { result } };
      return execFileSync(process.execPath, [script, command], {
        stdio: 'pipe', env: { ...process.env, NEEDS_JSON: JSON.stringify(jobs) },
      });
    };
    run('success');
    for (const missing of ['failure', 'skipped', 'cancelled', '', undefined]) {
      assert.throws(() => run(missing), error => /comparison: expected success/.test(error.stderr));
    }
    // The runner exception uses exactly the same main acceptance check.
    if (command === 'accept-main') {
      const jobs = { ...needs, native: { result: 'abandoned' } };
      const shortage = mainAcceptance(jobs);
      assert.deepEqual(shortage, ['native: expected success, got abandoned']);
      for (const comparison of [undefined, { result: 'skipped' }, { result: 'failure' }]) {
        const errors = mainAcceptance({ ...jobs, comparison });
        assert(errors.some(error => error.startsWith('comparison: expected success')));
      }
      const lost = mainAcceptance({ ...needs, memory: { result: 'abandoned' }, comparison: { result: 'skipped' } });
      assert.deepEqual(lost, ['memory: expected success, got abandoned']);
    }
    needs.macos.outputs.checks = needs.macos.outputs.checks.replace('memory,', '');
    assert.throws(() => run('success'), error => /macos: expected success/.test(error.stderr));
  }
});

test('portable worker comparison rejects wrong or incomplete evidence on either target', t => {
  const root = mkdtempSync(join(tmpdir(), 'worker-evidence-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const compare = fileURLToPath(new URL('ci-worker-compare.sh', import.meta.url));
  const revision = readFileSync(new URL('../TYPE_RB_REVISION', import.meta.url), 'utf8').trim();
  const run = () => execFileSync('/bin/sh', [compare, root], {
    stdio: 'pipe', env: { ...process.env, GITHUB_SHA: 'candidate', GITHUB_RUN_ID: '12' },
  });
  const paths = [];
  for (const target of ['linux-arm64', 'darwin-arm64']) {
    const base = join(root, 'evidence', 'runtime-worker-' + target);
    for (const dir of ['workflow-evidence', 'build-evidence', 'worker-smoke-evidence']) {
      mkdirSync(join(base, dir), { recursive: true });
    }
    for (const [path, content] of [
      ['workflow-evidence/context.txt', 'repository_revision=candidate\nworkflow_run_id=12\nprofile=' + target +
        '-v0\ntype_rb_revision=' + revision + '\n'],
      ['build-evidence/compiler-first.ssa', 'compiler'],
      ['worker-smoke-evidence/program.ssa', 'program'],
      ['worker-smoke-evidence/compiler-size-bytes.txt', target === 'linux-arm64' ? '17' : '19'],
    ]) {
      const file = join(base, path);
      writeFileSync(file, content);
      paths.push([file, content]);
    }
  }
  run();
  assert.match(readFileSync(join(root, 'evidence/cross-target-summary.txt'), 'utf8'), /combined_stripped_compiler_bytes=36\n/);
  for (const [file, content] of paths) {
    rmSync(file);
    assert.throws(run, undefined, file);
    const variants = file.endsWith('context.txt') ?
      ['candidate', '12', 'arm64', revision].map(value => content.replace(value, 'wrong')) :
      file.endsWith('bytes.txt') ? ['0', '012', '17+1', '', 'invalid'] : ['different', ''];
    for (const value of variants) {
      writeFileSync(file, value);
      assert.throws(run, undefined, file);
    }
    writeFileSync(file, content);
  }
  run();
  for (const [file] of paths) {
    if (file.endsWith('/program.ssa')) writeFileSync(file, '');
  }
  assert.throws(run);
});

function macSteps(inputs) {
  const steps = {};
  for (const [name, ids] of Object.entries({
    memory: ['memory_log', 'memory_reset'],
    tooling: [], network: ['network_abi', 'network_time', 'network_float', 'network_archive'],
    cache: ['cache_log'], compiler_units: ['compiler_log'],
  })) {
    for (const id of [name, ...ids]) steps[id] = { outcome: inputs[name] ? 'success' : 'skipped' };
  }
  return steps;
}

test('a timeout keeps partial evidence and later results but cannot pass or publish incomplete archives', () => {
  const inputs = { memory: true, tooling: true, network: true, cache: true, compiler_units: true };
  const steps = macSteps(inputs);
  steps.network = { outcome: 'failure', conclusion: 'success' };
  steps.network_archive.outcome = 'skipped';
  const report = macReport(inputs, steps);
  assert.deepEqual(report.errors, ['network: expected success, got failure']);
  assert.equal(report.checks, 'memory,tooling,cache,compiler_units');
  assert(report.summary.includes('| network_float | true | success |'));
  assert(report.summary.includes('| compiler_log | true | success |'));
  steps.network_archive.outcome = 'success';
  assert(macReport(inputs, steps).errors.some(error => error.startsWith('network_archive:')));
  for (const key of ['memory_log', 'memory_reset', 'network_abi', 'network_time', 'network_float', 'network_archive', 'cache_log', 'compiler_log']) {
    for (const outcome of ['failure', 'skipped', 'cancelled', undefined]) {
      const changed = macSteps(inputs);
      changed[key] = outcome && { outcome, conclusion: 'success' };
      const failed = macReport(inputs, changed);
      assert(failed.errors.some(error => error.startsWith(key + ':')));
      const check = key === 'compiler_log' ? 'compiler_units' : key.split('_')[0];
      assert(!failed.checks.split(',').includes(check));
    }
  }
});

test('macOS results must match the original PR or main plan even when the group succeeded', () => {
  const code = ['compiler/src/compiler.trb'];
  const phases = ['memory', 'tooling', 'network', 'cache', 'compiler_units'];
  for (const [plan, main, expected] of [
    [classify(code, false), false, phases],
    [classify(code, true), false, ['tooling', 'compiler_units']],
    [classify(code, false, 'tiered'), false, ['memory', 'tooling', 'network', 'compiler_units']],
    [classify(['tools/recovery_stage_test.py'], false), false, ['tooling']],
    [classify(['tools/recovery_stage_test.py'], false), true, ['tooling']],
    [classify([registry], false, 'tiered', modified([registry])), false, ['network']],
    [classify([registry], true, 'tiered', modified([registry])), false, []],
    [classify(['tools/native-cli-test.py'], true), false, ['compiler_units']],
    [classify(code, false), true, ['memory', 'tooling', 'network', 'cache']],
    [classify(['tools/native-cli-test.py'], false), true, ['network', 'cache']],
    [classify(['README.md'], false), true, []],
  ]) {
    const needs = results(plan);
    const accept = main ? mainAcceptance : acceptance;
    const check = (checks, result = 'success') =>
      accept({ ...needs, macos: { result, outputs: { checks } } });
    const inputs = Object.fromEntries(phases.map(key => [key, expected.includes(key)]));
    const steps = macSteps(inputs);
    if (!expected.length) {
      assert.deepEqual(check('', 'skipped'), []);
      assert.notDeepEqual(check(''), []);
      continue;
    }
    const report = macReport(inputs, steps);
    assert.deepEqual(report.errors, []);
    assert.equal(report.checks, expected.join(','));
    assert.deepEqual(check(report.checks), []);
    for (const result of ['failure', 'cancelled', 'skipped']) assert.notDeepEqual(check(report.checks, result), []);
    for (const key of phases) {
      const changed = inputs[key] ? expected.filter(name => name !== key) : [...expected, key];
      assert.notDeepEqual(check(changed.join(',')), [], key);
      const bad = inputs[key] ? ['failure', 'cancelled', 'skipped', undefined] : ['success'];
      for (const outcome of bad) {
        const actual = { ...steps, [key]: outcome ? { outcome, conclusion: 'success' } : undefined };
        assert(macReport(inputs, actual).errors.some(error => error.startsWith(key + ':')), key);
      }
    }
  }
});

test('the macOS summary names every failure and still records later successes', () => {
  const directory = mkdtempSync(join(tmpdir(), 'ci-macos-'));
  try {
    const summary = join(directory, 'summary');
    const output = join(directory, 'output');
    const env = { ...process.env, GITHUB_STEP_SUMMARY: summary, GITHUB_OUTPUT: output,
      MACOS_PLAN: JSON.stringify({ memory: false, tooling: true, network: true, cache: true, compiler_units: true }),
      MACOS_STEPS: JSON.stringify({ ...macSteps({ network: true, compiler_units: true, cache: true }),
        tooling: { outcome: 'failure', conclusion: 'success' }, cache: undefined }) };
    const script = fileURLToPath(new URL('./ci-plan.mjs', import.meta.url));
    assert.throws(() => execFileSync(process.execPath, [script, 'report-macos'],
      { env, stdio: 'pipe' }), error => error.status === 1 && /tooling:.*failure\ncache:.*missing/.test(error.stderr));
    const table = readFileSync(summary, 'utf8');
    assert(table.includes('| tooling | true | failure |'));
    assert(table.includes('| cache | true | missing |'));
    assert.equal(readFileSync(output, 'utf8'), 'checks=network,compiler_units\n');
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test('scoped preflight requires the hosted checks for every deferred command', () => {
  const core = 'compiler/src/compiler.trb';
  const registry = 'tools/native-language-cases.json';
  const cli = 'compiler/cli/main.trb';
  assert.equal(profile(['docs/status.md']), 'documentation');
  assert.equal(profile(['tools/ci-plan.mjs']), 'planner');
  assert.equal(profile([cli]), 'cli');
  const layout = 'recovery/src/compiler/layout.trb';
  assert.equal(profile([layout]), 'code');
  assert.equal(profile([core, layout]), 'source');
  assert.equal(profile([core, 'fixtures/projects/example/main.trb']), 'projects');
  assert.equal(profile([core, cli, registry, 'docs/status.md']), 'source');
  assert.equal(profile([core], true), 'code');
  assert.equal(profile([registry, 'docs/capabilities/ordinary-language.js']), 'code');
  for (const path of ['.github/workflows/pull-request.yml', 'tools/preflight.sh',
    'tools/native-web-client-test.py', 'tools/native-test-values-test.py',
    'recovery/src/managed/snapshot.trb', 'TYPE_RB_REVISION', 'unknown']) {
    assert.equal(profile([core, path]), 'code', path);
  }
  const pr = readFileSync(new URL('../.github/workflows/pull-request.yml', import.meta.url), 'utf8');
  assert.match(pr.split('\n  quick:')[0], /node --test tools\/ci-plan-test\.mjs .*tools\/ci-runner-acquisition-test\.mjs/);
  const quick = pr.split('\n  quick:')[1].split('\n  macos:')[0].replace(/ *\\\n\s+/g, ' ');
  const guard = "needs.plan.outputs.code == 'true' || needs.plan.outputs.cli == 'true'";
  const steps = quick.split('\n      - name: ');
  for (const command of [
    'python3 tools/official-sources-test.py', 'tools/check-native-cli.sh "$RUNNER_TEMP/trb"',
    'python3 tools/native-web-client-test.py "$RUNNER_TEMP/trb" --reference --browser-check --browser-runtime',
    'python3 tools/native-web-network-test.py "$RUNNER_TEMP/trb" --reference',
    'python3 tools/native-web-network-repl-test.py "$RUNNER_TEMP/trb" --reference',
    'python3 tools/native-web-logger-test.py "$RUNNER_TEMP/trb" --reference "$RUNNER_TEMP/trb" --reference-only',
    'python3 tools/native-test-runner-harness-test.py', 'python3 tools/release-scenarios-test.py',
    'python3 tools/native-test-runner-test.py --reference "$RUNNER_TEMP/trb"',
    'python3 tools/native-test-values-test.py --reference "$RUNNER_TEMP/trb"',
    'python3 tools/project-scenarios-test.py',
    'python3 tools/project-scenarios.py --current-reference --reference "$RUNNER_TEMP/trb"',
  ]) {
    const step = steps.find(s => s.includes(command));
    assert(step, command);
    const condition = step.split('\n').find(line => line.trim().startsWith('if:')).trim();
    assert.equal(condition, 'if: ' + (command.includes('official-sources') ?
      guard : '(' + guard + ") && needs.plan.outputs.registry_only != 'true'"), command);
  }
  assert(action('tooling').includes('python3 tools/ci-linux-prerequisites-test.py'));
});

test('local selection sees both sides of moves and untracked inputs', t => {
  const root = mkdtempSync(join(tmpdir(), 'local-inputs-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const git = (...args) => execFileSync('git', args, { cwd: root, stdio: 'pipe' });
  git('init', '-q');
  writeFileSync(join(root, 'controller'), 'unchanged\n');
  git('add', 'controller');
  const base = git('write-tree').toString().trim();
  renameSync(join(root, 'controller'), join(root, 'guide.md'));
  git('add', '-A');
  writeFileSync(join(root, 'extra\nfile'), 'new\n');
  const paths = localPaths(base, root);
  assert.deepEqual(paths.sort(), ['controller', 'extra\nfile', 'guide.md']);
  assert.equal(profile(paths), 'code');
});

test('preflight identity covers working files, snapshot limits, scripts and pinned executable', t => {
  const root = mkdtempSync(join(tmpdir(), 'core-inputs-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const ref = join(root, 'reference');
  for (const dir of ['compiler/src', 'recovery/src/managed', 'tools']) mkdirSync(join(root, dir), { recursive: true });
  const inputs = ['reference', 'TYPE_RB_REVISION', 'compiler/trbconfig.jsonc', 'compiler/go.mod', 'compiler/src/unit.trb',
    'recovery/src/managed/snapshot.trb', 'tools/compiler_sources.py',
    'tools/check-bootstrap-snapshot.sh', 'tools/bootstrap_snapshot_size.py'];
  for (const path of inputs) writeFileSync(join(root, path), 'one');
  const saved = coreKey(ref, root);
  for (const path of inputs) {
    writeFileSync(join(root, path), 'two');
    assert.notEqual(coreKey(ref, root), saved, path);
    writeFileSync(join(root, path), 'one');
  }
  assert.equal(coreKey(ref, root), saved);
  writeFileSync(join(root, 'compiler/src/new_test.trb'), 'new');
  assert.notEqual(coreKey(ref, root), saved);
  symlinkSync(ref, join(root, 'compiler/src/link.trb'));
  assert.throws(() => coreKey(ref, root));
});

test('compiler preflight joins both paths and stops on either failure', t => {
  const root = mkdtempSync(join(tmpdir(), 'preflight-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, 'tools'));
  writeFileSync(join(root, 'tools/preflight.sh'),
    readFileSync(new URL('./preflight.sh', import.meta.url)));
  mkdirSync(join(root, 'fixtures/projects'), { recursive: true });
  writeFileSync(join(root, 'TYPE_RB_REVISION'), 'synthetic\n');
  writeFileSync(join(root, 'fixtures/projects/package-metadata.json'), '{}\n');
  const stub = (name, body) => writeFileSync(join(root, name), '#!/bin/sh\n' + body + '\n', { mode: 0o755 });
  stub('git', `case "$3:$4" in
    show:synthetic:internal/packages/testdata/metadata/contract.json)
      if [ "$FAIL" = metadata ]; then echo '[]'; else echo '{}'; fi ;;
    *) echo synthetic ;;
  esac`);
  stub('node', `case "$2" in
    plan) echo "\${LANE:-code}" ;;
    key) if [ "$FAIL" = changed ] && [ -f checked ]; then echo changed; else echo original; fi ;;
  esac`);
  stub('python3', `if [ "$1" = tools/native-web-compression-test.py ]; then
    touch compression-started
    echo gzip
    test "$FAIL" != gzip
  fi`);
  stub('reference', 'if [ "$3" = compiler/trbconfig.jsonc ]; then echo types; test "$FAIL" != types; fi');
  // Require progress on the foreground path before allowing the CLI to finish.
  stub('tools/check-native-cli.sh', `if [ -z "$FAIL" ] || [ "$FAIL" = cli ]; then
    i=0
    while [ ! -f compression-started ]; do
      i=$((i+1))
      if [ "$i" -gt 200 ]; then echo "CLI ran serially"; exit 2; fi
      sleep 0.02
    done
  fi
  echo cli
  test "$FAIL" != cli`);
  stub('tools/check-bootstrap-snapshot.sh', 'echo snapshot; if [ "$FAIL" = changed ]; then touch checked; fi; test "$FAIL" != snapshot');
  for (const failure of ['', 'metadata', 'types', 'cli', 'snapshot', 'gzip']) {
    rmSync(join(root, 'compression-started'), { force: true });
    const env = { ...process.env, PATH: root + ':' + process.env.PATH, FAIL: failure };
    const run = () => execFileSync('sh', ['tools/preflight.sh', './reference'],
      { cwd: root, env, stdio: 'pipe', encoding: 'utf8', timeout: 10000 });
    if (!failure) {
      const output = run();
      for (const name of ['compiler types', 'bootstrap snapshot v4 closure']) {
        assert(output.includes(name));
        assert(output.indexOf(name) < output.indexOf('reference formatter observations'));
      }
      assert(output.includes('gzip response reference contracts'));
      assert(output.includes('CLI and core closure'));
      assert(output.indexOf('CLI and core closure') < output.indexOf('browser client reference contracts'));
      assert.match(output, /preflight: passed/);
    } else {
      assert.throws(run, error => {
        assert.equal(error.status, 1);
        if (failure === 'metadata') {
          assert.match(error.stderr, /preflight: failed: pinned package metadata corpus/);
          assert.doesNotMatch(error.stdout, /compiler types|CLI and core closure/);
        } else {
          assert.match(error.stderr, new RegExp('^' + failure + '$', 'm'));
        }
        if (['metadata', 'types', 'snapshot'].includes(failure)) {
          assert.doesNotMatch(error.stdout, /reference formatter observations/);
        }
        if (failure === 'gzip') assert.doesNotMatch(error.stdout, /OIDC reference contracts/);
        assert.doesNotMatch(error.stdout, /browser client reference contracts|preflight: passed/);
        return true;
      });
    }
  }
  const scoped = (failure, lane = 'source') => execFileSync('sh', ['tools/preflight.sh', './reference'],
    { cwd: root, env: { ...process.env, PATH: root + ':' + process.env.PATH, FAIL: failure, LANE: lane },
      stdio: 'pipe', encoding: 'utf8', timeout: 10000 });
  stub('tools/project-scenarios.py', 'exit 0');
  const receipt = join(root, '.trb/preflight-core');
  for (const failure of ['types', 'snapshot', 'gzip', 'changed']) {
    assert.throws(() => scoped(failure), error => {
      assert.equal(error.status, 1);
      assert.match(error.stderr, failure === 'changed' ? /inputs changed/ : new RegExp('^' + failure + '$', 'm'));
      assert.doesNotMatch(error.stdout, /preflight: passed|reused/);
      if (failure === 'gzip') {
        assert.match(error.stderr, /^fail  gzip response reference contracts +[0-9]+s$/m);
        assert.doesNotMatch(error.stdout, /OIDC reference contracts/);
      }
      return true;
    });
    assert.throws(() => readFileSync(receipt), { code: 'ENOENT' });
  }
  const ordinary = scoped('');
  assert.match(ordinary, /ok  compiler types/);
  assert.match(ordinary, /ok  bootstrap snapshot v4 closure/);
  assert.doesNotMatch(ordinary, /Linux prerequisite controls|CI planner|official source controls|CLI and core closure|browser client reference|project test reference/);
  assert.match(ordinary, /preflight: passed/);
  assert.doesNotMatch(ordinary, /project scenarios against the reference/);
  assert.match(scoped('', 'projects'), /project scenarios against the reference/);
  const reused = scoped('types', 'cli');
  assert.match(reused, /Linux prerequisite controls/);
  assert.match(reused, /reused  compiler types/);
  assert.doesNotMatch(reused, /ok  compiler types|ok  bootstrap snapshot v4/);
  for (const name of ['formatter', 'language server', 'gzip response', 'digest and HMAC', 'OIDC',
    'application time', 'filesystem reference contracts', 'filesystem reference rejection']) {
    assert(ordinary.includes(name) && reused.includes(name), name);
  }
  assert.throws(() => scoped('gzip'), error => error.status === 1 && /failed: gzip/.test(error.stderr));
});
