import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { pathToFileURL } from 'node:url';
import { appendFileSync, readFileSync } from 'node:fs';

const staticDocumentationTools = new Set([
  'tools/capability-map-check.mjs',
  'tools/dependency-pages.py',
  'tools/benchmark-pages-data.mjs',
  'tools/benchmark-pages-check.mjs',
  'tools/result_archive.py',
  'tools/result_archive_test.py',
  'tools/evidence_bundle.py',
  'tools/evidence_bundle_test.py',
  '.github/workflows/documentation.yml',
  '.github/workflows/pages.yml',
  'tools/benchmark-pages/check.py',
  'tools/benchmark-pages/publish.py',
  'tools/benchmark-pages/stage.py',
  'tools/benchmark-pages/test_publish.py',
]);
const documentation = path => path === 'llms.txt' || staticDocumentationTools.has(path) || path.endsWith('.md') ||
  ['.agents/', '.github/ISSUE_TEMPLATE/', 'docs/', 'results/'].some(prefix => path.startsWith(prefix));
// These exact files are exercised by the unconditional planning job. They do
// not build or execute the compiler. Execution workflows/controllers are not
// included: changing those still needs the authorities they orchestrate.
const planningTools = new Set(['tools/ci-plan.mjs', 'tools/ci-plan-test.mjs']);
const languageRegistry = 'tools/native-language-cases.json';
const registryInputs = new Set([
  languageRegistry,
  'docs/native-language-feature-inventory.md',
  'docs/capabilities/ordinary-language.js',
]);
// Only these synthetic tests can use tooling-only validation. Their production
// controllers and unknown neighboring paths still require the full code lane.
// Tests with a second Linux authority retain it through planning or quick.
export const quickToolingTests = new Set([
  'tools/compiler-project-test.sh',
  'tools/compiler-cost-test.sh',
]);
export const toolingTests = new Set([
  ...quickToolingTests,
  'tools/ci-run-suites-test.mjs',
  'tools/recovery-workspace-test.mjs',
  'tools/complete_compiler_units_test.py',
  'tools/bootstrap-seed-manifest-test.sh',
  'tools/bootstrap-seed-arguments-test.sh',
  'tools/measure-command-test.py',
  'tools/benchmarksgame-formal/runtime-controller-test.sh',
  'tools/benchmarksgame-build-formal/build-controller-test.sh',
  'tools/runtime-memory-soak/analyze-rss-test.sh',
  'tools/runtime-worker-soak/analyze-gc-trace-test.sh',
  'tools/runtime-worker-soak/analyze-process-series-test.sh',
  'tools/recovery_stage_test.py',
]);
// The tooling job discovers this daily measurement suite. Compiler and CLI
// validation do not execute these controllers, even in the complete lane.
export const dailyMeasurementInputs = new Set([
  'tools/daily-performance/measure.py',
  'tools/daily-performance/state.py',
  'tools/daily-performance/test_daily.py',
  'tools/daily-performance/rss_policy.py',
  'tools/daily-performance/test_rss_policy.py',
]);
// These existing test modules are excluded from ordinary compiler builds.
// Keep complete correctness validation; only unchanged-binary measurements
// are unnecessary. New test paths, configurations and fixtures default to code.
export const compilerTestInputs = new Set([
  'compiler/src/frontend/checking/body/statements_bindings_test.trb',
  'compiler/src/frontend/checking/body/expressions_test.trb',
  'compiler/src/tests/compiler/source_loading_test.trb',
  'compiler/src/support/literals_test.trb',
  'compiler/src/mir/model/module_test.trb',
  'compiler/src/frontend/checking/collections/hashes_test.trb',
  'compiler/src/frontend/syntax/syntax_tokens_test.trb',
  'compiler/src/frontend/syntax/syntax_forms_test.trb',
  'compiler/src/project/config_test.trb',
  'compiler/src/backend/qbe/output_test.trb',
  'compiler/src/frontend/resolution/type_resolution_test.trb',
  'compiler/src/state/state_test.trb',
]);
// These adapters are outside the ordinary compiler source closure. Core edits
// mixed with them restore all core authorities; new paths default to code.
export const cliInputs = new Set([
  'trbn',
  'tools/build-native.sh',
  'tools/check-native-cli.sh',
  'tools/native-cli-test.py',
  'tools/native-enum-test.py',
  'tools/native-callable-test.py',
  'tools/native-repl-flow-test.py',
  'tools/native-process-test.py',
  'tools/native-hash-test.py',
  'tools/native-cli-key-test.py',
  'tools/native-puts-test.py',
  'tools/native-diagnostics-test.py',
  'tools/native-interpolation-test.py',
  'tools/native-bootstrap-test.py',
  'tools/native-repl-editor-test.py',
  'tools/native-language-coverage.py',
  'tools/native-language-coverage-test.py',
  'tools/native-language-cases.json',
  'tools/repl-test-requirements.txt',
  'compiler/cli/diagnostics.trb',
  'compiler/cli/host.trb',
  'compiler/cli/main.trb',
  'compiler/cli/repl/session.trb',
  'compiler/cli/repl/check.trb',
  'compiler/cli/repl/defaults.trb',
  'compiler/cli/repl/project.trb',
  'compiler/cli/repl/editor.trb',
  'compiler/cli/repl/eval.trb',
  'compiler/cli/repl/history.trb',
  'compiler/cli/repl/syntax.trb',
  'compiler/cli/repl/values.trb',
  'compiler/cli/repl/model.trb',
  'compiler/cli/repl/callables.trb',
  'compiler/cli/repl/types.trb',
  'compiler/cli/repl/hash.trb',
]);

// A tiered PR gate integrates ordinary compiler, CLI and conformance edits with
// the pre-merge lanes; main then runs the complete lanes. Cache and bootstrap
// inputs, recovery sources, workflows and unknown paths still need the complete
// lanes before merge because only those lanes execute them.
const completeCliInputs = new Set(['trbn', 'tools/build-native.sh', 'tools/native-bootstrap-test.py']);
// Linux verifies a success record for each of these exact scripts against
// the current compiler and script bytes. The registry itself stays complete.
const regressionGroups = JSON.parse(readFileSync(new URL('./ci-cli-regressions.json', import.meta.url)));
export const regressionInputs = new Set(Object.values(regressionGroups).flat().map(name => 'tools/' + name));
// Quick checks the embedded source bytes. Both database groups run in the
// required Linux CLI job. Keep other adapters, including host code, complete.
const ormCatalog = 'compiler/src/project/official/orm.trb';
const jsonCatalog = 'compiler/src/project/official/json.trb';
export const ormInputs = new Set(['orm_sql', 'orm_sqlite', 'orm_mysql', 'mysql_rows']
  .map(name => 'compiler/packages/internal/' + name + '.trb'));
const pullRequestLane = path =>
  ['compiler/src/', 'compiler/cli/', 'compiler/conformance/'].some(prefix => path.startsWith(prefix)) ||
  ['compiler/trbconfig.jsonc', 'recovery/src/compiler/layout.trb', 'recovery/src/compiler/mutations.trb',
    'tools/check-conformance-sources.py'].includes(path) ||
  (cliInputs.has(path) && !completeCliInputs.has(path)) || toolingTests.has(path);
export const gates = ['complete', 'tiered'];

// The ordinary PR lane must independently cover each path on Linux. Most
// runtime and backend changes need detailed Darwin checks. Only the portable
// data algorithms and compiler tests below are exceptions there.
const portableDataInputs = new Set([
  'compiler/src/backend/qbe/runtime/hash_runtime.trb',
  'compiler/src/backend/qbe/runtime/string_sequences.trb',
  'compiler/src/backend/qbe/emit/constants_test.trb',
  'compiler/src/backend/qbe/emit/numeric.trb',
]);
const hostInput = /(^|[/_-])(abi|arm64|bootstrap|child|darwin|execution|ffi|file|filesystem|fork|gc|host|jobs|linux|network|oidc|path|posix|process|qbe|recovery|runtime|signal|socket|sqlite|terminal|time|worker)([./_-]|$)/;
function portableDarwinInput(path) {
  if (portableDataInputs.has(path)) return true;
  if (hostInput.test(path)) return false;
  return /^compiler\/src\/(frontend|mir|state|support|testing|tests)\/[a-z0-9_/-]+\.trb$/.test(path) ||
    /^compiler\/cli\/format\/[a-z_]+\.trb$/.test(path) ||
    /^compiler\/cli\/(cli_checksum|declaration_adapters|go_exports|script_exports|script_source|script_typescript)\.trb$/.test(path) ||
    /^tools\/native-(diagnostics|enum|hash|hash-range|interpolation|jsx|script-project|string-transforms)-test\.py$/.test(path);
}

// A portable file may acquire a platform branch or change a native call.
// Inspect both sides of edits. Unreadable and oversized patches stay detailed.
function portablePatch(base, head, paths) {
  const inputs = paths.filter(portableDarwinInput);
  const system = /darwin|macos|linux|x86_64|amd64|aarch64|arm64|posix|pthread|sys\.platform|platform\.|os\.(uname|kill|stat|fork|wait)|pty\.fork|signal\.SIG|send_signal|termios\./i;
  // An edit inside a platform branch may leave the condition outside the diff.
  // Inspect the committed files, even when the local checkout has moved on.
  const markers = spawnSync('git', ['grep', '-qiE', system.source, head, '--', ...inputs]);
  if (markers.error || markers.status !== 1) return false;
  const diff = spawnSync('git', [
    'diff', '--no-renames', '--no-ext-diff', '--no-textconv', '--no-color', '-U0',
    base + '...' + head, '--', ...inputs,
  ], { encoding: 'utf8', maxBuffer: 1024 * 1024 });
  if (diff.status !== 0 || diff.error || !diff.stdout.includes('\n@@ ') ||
      /^(Binary files |old mode |new mode )/m.test(diff.stdout) || diff.stdout.includes('\uFFFD')) return false;
  const boundary = /(^|[^a-z0-9])(abi|arch|host|platform|fork|errno|execve|ioctl|mmap|sigaction|socket|termios|tty|waitpid)([^a-z0-9]|$)/i;
  return diff.stdout.split('\n').every(line => !/^[+-]/.test(line) ||
    !(system.test(line) || boundary.test(line) || /call\s+\$(?!trbn_)/.test(line)));
}

// Only an unchanged recovery harness may narrow the expensive per-module
// mutations. Unknown paths and source identities restore the full control set.
export function recoveryModules(paths, moduleNames) {
  const names = new Set();
  for (const path of paths) {
    if (documentation(path)) continue;
    const match = /^compiler\/src\/([a-z][a-z0-9_]*(?:\/[a-z][a-z0-9_]*)*)\.trb$/.exec(path);
    if (!match) return 'all';
    const name = match[1];
    if (moduleNames.has(name)) {
      if (name !== 'compiler') names.add(name);
    } else if (!name.endsWith('_test')) {
      return 'all';
    }
  }
  return names.size ? [...names].sort().join(',') : 'none';
}

function recoveryModuleNames() {
  const layout = readFileSync(new URL('../recovery/src/compiler/layout.trb', import.meta.url), 'utf8');
  const names = [...layout.matchAll(/RecoveryCompilerModule\.new\(name: "([a-z][a-z0-9_]*(?:\/[a-z][a-z0-9_]*)*)"/g)]
    .map(match => match[1]);
  if (!names.includes('compiler') || new Set(names).size !== names.length ||
      names.length !== [...layout.matchAll(/RecoveryCompilerModule\.new\(name:/g)].length) {
    throw new Error('Recovery module inventory is missing or duplicated');
  }
  return new Set(names);
}

export function classify(paths, draft, gate = 'complete', changes = []) {
  if (!gates.includes(gate)) throw new Error('Invalid CI gate');
  const matched = Array.isArray(changes) && changes.length === paths.length && new Set(paths).size === paths.length &&
    paths.every((path, i) => changes[i]?.path === path);
  const modified = new Set(matched ? changes.filter(item => item.status === 'M').map(item => item.path) : []);
  // Only content edits to the existing registry and its exact generated views
  // may omit unrelated PR units. Name-only inventories cannot prove this.
  // With rename detection disabled, a rename includes a deletion/addition.
  const registryOnly = gate === 'tiered' && paths.includes(languageRegistry) &&
    paths.every(path => registryInputs.has(path) && modified.has(path));
  const executable = paths.filter(path => !documentation(path) && !planningTools.has(path));
  const toolingInput = path => toolingTests.has(path) || dailyMeasurementInputs.has(path);
  const codePaths = executable.filter(path => !toolingInput(path) && !cliInputs.has(path));
  const code = codePaths.length > 0;
  const routing = paths.some(path => path.startsWith('.github/workflows/') ||
    path.startsWith('.github/actions/') || path.startsWith('tools/ci-'));
  const compiler = codePaths.some(path => path.startsWith('compiler/')) &&
    !codePaths.every(path => compilerTestInputs.has(path));
  const policy = codePaths.some(path => path.startsWith('tools/native-mir-') ||
    path.startsWith('tools/compiler-project') || path.startsWith('tools/compiler-cost'));
  const memory = code && (routing || compiler || policy || codePaths.some(path => path.startsWith('tools/runtime-worker-soak/')));
  const cli = code || executable.some(path => cliInputs.has(path));
  const preMerge = path => {
    if (regressionInputs.has(path)) return modified.has(path);
    if (ormInputs.has(path)) return modified.has(path) && modified.has(ormCatalog);
    if (path === 'compiler/packages/internal/json.trb') return modified.has(path) && modified.has(jsonCatalog);
    return pullRequestLane(path);
  };
  const complete = cli && (gate === 'complete' || !executable.every(preMerge));
  return {
    code, quick: code || executable.some(path => cliInputs.has(path) || quickToolingTests.has(path)),
    compiler_units: (code || cli) && !registryOnly,
    documentation: registryOnly || routing || paths.some(documentation),
    memory, draft,
    tooling: code || executable.some(toolingInput),
    cli, complete, registry_only: registryOnly,
    focused_darwin: cli && !draft && !complete && !routing &&
      executable.every(path => modified.has(path) && portableDarwinInput(path)),
  };
}

const macFollowups = {
  memory: ['memory_log', 'memory_reset'],
  tooling: [],
  network: ['network_abi', 'network_time', 'network_float', 'network_archive'],
  cache: ['cache_log'],
  compiler_units: ['compiler_log'],
};
const macChecks = Object.keys(macFollowups);

// Each Linux test has one owner. Only toolchain setup repeats across lanes.
// The package job waits for the entire matrix. Darwin never waits for Linux.
export const linuxSteps = {
  language: ['language', 'conformance', 'metadata', 'projects'],
  projects: ['project_tests', 'go', 'scripts', 'cli', 'diagnostics', 'sqlite', 'mysql', 'regressions'],
  services: ['filesystem', 'time_service', 'relocated', 'transport', 'oidc', 'http2', 'deadlines',
    'link', 'branches', 'key_reader', 'process', 'accounting', 'representative'],
  workers: ['children', 'script_jobs', 'submission', 'go_jobs', 'mysql_jobs', 'terminal'],
  package: ['package'],
};
const scripts = ['node', 'bun', 'ruby', 'typescript'];
const linuxOnly = ['scripts', 'script_jobs', 'mysql', 'mysql_jobs', 'accounting', 'regressions'];
const darwinBuild = ['fixed_point', 'build_http', 'build_oidc', 'build_sqlite', 'reuse'];
export const hostSteps = ['fixed_point', 'build_http', 'build_sqlite', 'filesystem', 'time_service',
  'relocated', 'link', 'branches', 'key_reader', 'process', 'children', 'terminal', 'host_cli', 'reuse'];
const allSteps = [...darwinBuild, ...Object.values(linuxSteps).flat(), 'host_cli', 'setup_go', ...scripts];

export function cliPlan({ platform, lane, focused, event, scope }) {
  if (!['true', 'false'].includes(focused) ||
      (focused === 'true' && (event !== 'pull_request' || scope !== 'pull-request'))) {
    throw new Error('Invalid Darwin coverage request');
  }
  if (platform === 'darwin-arm64' && lane === 'darwin') {
    // Full CLI tests already run the interruption cases directly.
    return focused === 'true' ? hostSteps :
      allSteps.filter(id => id !== 'host_cli' && !linuxOnly.includes(id) && !scripts.includes(id));
  }
  if (platform !== 'linux-arm64' || !Object.hasOwn(linuxSteps, lane)) {
    throw new Error('Invalid CLI platform or lane');
  }
  const checks = [...linuxSteps[lane]];
  if (['projects', 'workers', 'services'].includes(lane)) checks.push('setup_go');
  if (['projects', 'workers'].includes(lane)) checks.push(...scripts);
  return checks;
}

// A missing outcome is never proof that a check ran or was deferred.
export function cliCoverage(plan, steps) {
  const required = new Set(cliPlan(plan));
  const errors = [];
  for (const id of allSteps) {
    const expected = required.has(id) ? 'success' : 'skipped';
    const outcome = steps[id]?.outcome ?? 'missing';
    if (outcome !== expected) errors.push(id + ': expected ' + expected + ', got ' + outcome);
  }
  return errors;
}

// Use the original outcome even when a failed check allowed the next one to run.
export function macReport(inputs, steps) {
  const passed = [];
  const errors = [];
  const rows = ['## macOS validation', '', '| Check | Planned | Outcome |', '|---|---|---|'];
  if (inputs.focused_darwin && (!inputs.network || inputs.cache)) {
    errors.push('Focused Darwin requires the host checks without cache invalidation');
  }
  function requireOutcome(id, planned) {
    const actual = steps[id]?.outcome ?? 'missing';
    const expected = planned ? 'success' : 'skipped';
    rows.push(`| ${id} | ${planned} | ${actual} |`);
    if (typeof planned !== 'boolean' || actual !== expected) {
      errors.push(`${id}: expected ${expected}, got ${actual}`);
    }
  }
  for (const check of macChecks) {
    const planned = inputs[check];
    const before = errors.length;
    requireOutcome(check, planned);
    for (const id of macFollowups[check]) {
      // Partial receipts are useful on failure. Never publish incomplete archives.
      const required = planned && (id !== 'network_archive' ||
        (!inputs.focused_darwin && steps.network?.outcome === 'success'));
      requireOutcome(id, required);
    }
    if (planned && errors.length === before) {
      passed.push(check === 'network' && inputs.focused_darwin ? 'platform' : check);
    }
  }
  if (!passed.length && !errors.length) errors.push('No macOS checks planned');
  return { checks: passed.join(','), errors, summary: rows.join('\n') + '\n' };
}

// Reconstruct the required checks from the caller's plan. A successful job
// alone cannot establish that the workflow received all the required inputs.
function macAcceptance(job, plan, main) {
  const network = plan.cli === 'true' && (main || plan.draft === 'false');
  const enabled = {
    memory: plan.memory === 'true' && (main || plan.draft === 'false'),
    tooling: plan.tooling === 'true', network,
    cache: network && (main || plan.complete === 'true'),
    compiler_units: !main && plan.compiler_units === 'true',
  };
  const expected = macChecks.filter(key => enabled[key]).map(key =>
    key === 'network' && !main && plan.focused_darwin === 'true' ? 'platform' : key).join(',');
  const result = expected ? 'success' : 'skipped';
  const checks = job?.outputs?.checks ?? '';
  if (job?.result === result && checks === expected) return [];
  return [`macos: expected ${result} [${expected}], got ${job?.result ?? 'missing'} [${checks}]`];
}

function checkJobs(needs, required, main) {
  const errors = macAcceptance(needs.macos, needs.plan.outputs, main);
  // The comparison runs only after both producers finish. Keep its result
  // separate so a missing runner cannot hide a skipped or failed comparison.
  const compare = required.memory === 'true' && needs.macos?.result === 'success' &&
    needs.memory?.result === 'success';
  for (const [job, enabled] of Object.entries({ ...required, comparison: String(compare) })) {
    const expected = enabled === 'true' ? 'success' : 'skipped';
    const actual = needs[job]?.result ?? 'missing';
    if (actual !== expected) errors.push(`${job}: expected ${expected}, got ${actual}`);
  }
  return errors;
}

export function acceptance(needs) {
  if (needs.plan?.result !== 'success') return ['CI planning did not succeed'];
  const plan = needs.plan.outputs;
  if (!plan || ['code', 'documentation', 'memory', 'draft', 'tooling', 'cli', 'quick', 'compiler_units', 'complete', 'registry_only', 'focused_darwin']
    .some(key => !['true', 'false'].includes(plan[key]))) {
    return ['CI planning outputs are missing or malformed'];
  }
  if ((plan.code === 'true' || plan.cli === 'true') && plan.quick !== 'true') {
    return ['Code and CLI validation require quick feedback'];
  }
  if (plan.registry_only === 'true' && Object.entries({
    code: 'false', quick: 'true', compiler_units: 'false', documentation: 'true',
    memory: 'false', tooling: 'false', cli: 'true', complete: 'false',
  }).some(([key, value]) => plan[key] !== value)) {
    return ['Registry-only validation has inconsistent authorities'];
  }
  if ((plan.code === 'true' || plan.cli === 'true') && plan.registry_only !== 'true' && plan.compiler_units !== 'true') {
    return ['Code and CLI validation require complete compiler units'];
  }
  const draft = plan.draft === 'true';
  if (plan.focused_darwin === 'true' &&
      (draft || plan.cli !== 'true' || plan.complete !== 'false' || plan.compiler_units !== 'true')) {
    return ['Focused Darwin requires a ready tiered CLI change with complete compiler units'];
  }
  const required = {
    quick: plan.quick, documentation: plan.documentation,
    native: draft || plan.complete === 'false' ? 'false' : plan.code, targets: draft ? 'false' : plan.code,
    memory: draft ? 'false' : plan.memory,
    cli: draft ? 'false' : plan.cli,
  };
  return checkJobs(needs, required, false);
}

// Main validation owns the complete lanes after a tiered PR merge. Its planner
// compares against the last fully validated main commit, not the push delta.
export function mainAcceptance(needs) {
  if (needs.plan?.result !== 'success') return ['Main planning did not succeed'];
  const plan = needs.plan.outputs;
  if (!plan || ['code', 'documentation', 'memory', 'tooling', 'cli']
    .some(key => !['true', 'false'].includes(plan[key]))) {
    return ['Main planning outputs are missing or malformed'];
  }
  const required = {
    documentation: plan.documentation, memory: plan.memory,
    native: plan.code, targets: plan.code, cli: plan.cli,
  };
  return checkJobs(needs, required, true);
}

export async function changedFiles(base, head, cwd, direct = false) {
  // Stream the NUL-delimited list: full evidence snapshots can exceed the
  // synchronous child-process buffer, and truncation could hide a code change.
  const child = spawn('git', ['diff', '--no-renames', '--name-status', '-z',
    `${base}${direct ? '..' : '...'}${head}`, '--'], { cwd, stdio: ['ignore', 'pipe', 'inherit'] });
  const completion = once(child, 'close');
  child.stdout.setEncoding('utf8');
  const changes = [];
  const read = async () => {
    let pending = '';
    let status;
    for await (const chunk of child.stdout) {
      const parts = (pending + chunk).split('\0');
      pending = parts.pop();
      for (const part of parts) {
        if (status === undefined) status = part;
        else {
          changes.push({ status, path: part });
          status = undefined;
        }
      }
    }
    if (pending !== '' || status !== undefined) throw new Error('Git change list is incomplete');
  };
  const [, [status, signal]] = await Promise.all([read(), completion]);
  if (status !== 0) throw new Error(`Git path inventory failed: ${signal ?? status}`);
  return changes;
}

export async function changedPaths(base, head, cwd, direct = false) {
  return (await changedFiles(base, head, cwd, direct)).map(change => change.path);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (['plan-cli', 'check-cli'].includes(process.argv[2])) {
    const plan = {
      platform: process.env.CLI_PLATFORM, lane: process.env.CLI_LANE, focused: process.env.CLI_FOCUSED,
      event: process.env.GITHUB_EVENT_NAME, scope: process.env.CLI_SCOPE,
    };
    if (process.argv[2] === 'plan-cli') {
      if (plan.platform === 'linux-arm64' && (!process.env.COMPILER_BUNDLE || !process.env.LIBRARIES_BUNDLE)) {
        throw new Error('Missing Linux producer outputs');
      }
      for (const id of cliPlan(plan)) appendFileSync(process.env.GITHUB_OUTPUT, id + '=true\n');
    } else {
      const errors = cliCoverage(plan, JSON.parse(process.env.CLI_STEPS));
      for (const error of errors) console.error(error);
      process.exitCode = errors.length ? 1 : 0;
    }
  } else if (process.argv[2] === 'report-macos') {
    const report = macReport(JSON.parse(process.env.MACOS_PLAN), JSON.parse(process.env.MACOS_STEPS));
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, report.summary);
    appendFileSync(process.env.GITHUB_OUTPUT, `checks=${report.checks}\n`);
    for (const error of report.errors) console.error(error);
    process.exitCode = report.errors.length ? 1 : 0;
  } else if (process.argv[2] === 'accept' || process.argv[2] === 'accept-main') {
    const needs = JSON.parse(process.env.NEEDS_JSON ?? '{}');
    const errors = process.argv[2] === 'accept' ? acceptance(needs) : mainAcceptance(needs);
    for (const error of errors) console.error(error);
    const outputs = needs.plan?.outputs ?? {};
    const message = errors.length || process.argv[2] !== 'accept' ? '' :
      outputs.draft === 'true' ? 'Draft feedback only: complete validation runs when the PR is marked ready.' :
      outputs.registry_only === 'true' ?
        'Registry-only validation passed: reference and Native language checks retained; unrelated compiler units omitted.' :
      outputs.focused_darwin === 'true' ?
        'Linux CLI and Darwin host checks passed. Main runs full Darwin CLI, Intel archives, recovery, cache and arm64 regression.' :
      outputs.complete === 'false' && outputs.cli === 'true' ?
        'Pre-merge lanes passed: Native recovery, CLI cache and arm64 regression run on main after merge.' : '';
    if (message) {
      console.log(message);
      if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY,
        `### ${message}\n`);
    }
    process.exitCode = errors.length ? 1 : 0;
  } else {
    const [base, head, draft, mode] = process.argv.slice(2);
    if (!/^[a-f0-9]{40}$/.test(base ?? '') ||
        !/^[a-f0-9]{40}$/.test(head ?? '') || !['true', 'false'].includes(draft) || (mode !== undefined && mode !== 'push') || process.argv.length > 6) {
      throw new Error('Usage: ci-plan.mjs BASE_SHA HEAD_SHA true|false [push]');
    }
    // Include both sides of renames, and preserve arbitrary path characters.
    const changes = await changedFiles(base, head, undefined, mode === 'push');
    const paths = changes.map(change => change.path);
    // Main always plans the complete lanes; only PRs may use the tiered gate.
    const gate = mode === 'push' ? 'complete' : process.env.NATIVE_CI_GATE ?? 'complete';
    const plan = classify(paths, draft === 'true', gate, changes);
    if (plan.focused_darwin) plan.focused_darwin = portablePatch(base, head, paths);
    for (const [key, value] of Object.entries(plan)) {
      console.log(`${key}=${value}`);
    }
    if (mode === 'push') console.log(`recovery_modules=${recoveryModules(paths, recoveryModuleNames())}`);
  }
}
