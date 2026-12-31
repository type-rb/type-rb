import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { attemptLimit, client, describe, inspect, refusal, rerun, runnerNote } from './ci-runner-acquisition.mjs';
import { checkAttempt, checkWindow, readNeeds } from './ci-main-window.mjs';

const lost = 'The job was not acquired by Runner of type hosted even after multiple attempts';
const capacity = 'Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.';
const superseded = 'Canceling since a higher priority waiting request for native-pr-1 exists';
const job = (id, name, conclusion, extra = {}) => ({
  id, name, conclusion, status: 'completed', runner_id: 7, steps: [{ name: 'Set up job' }], ...extra,
});
const waiting = (id, name) => job(id, name, 'cancelled', { runner_id: 0, steps: [] });
const messages = table => async id => table[id] ?? [];
const workflow = name => readFileSync(new URL(`../.github/workflows/${name}.yml`, import.meta.url), 'utf8');

test('only jobs that never started and carry the acquisition annotation are unacquired', async () => {
  const result = await inspect([
    job(1, 'quick', 'success'), job(2, 'documentation', 'skipped', { runner_id: null, steps: [] }),
    waiting(3, 'native / verify'), job(4, 'Native CI acceptance', 'failure'),
    job(5, 'Main validation acceptance', null, { status: 'in_progress' }),
  ], messages({ 3: [capacity, lost] }));
  assert.deepEqual(result, { unacquired: ['native / verify'], failed: [] });

  for (const [other, table] of [
    [job(9, 'other', 'failure'), {}],
    [job(9, 'other', 'timed_out'), {}],
    [job(9, 'other', 'cancelled'), { 9: [lost] }],
    [waiting(9, 'other'), { 9: [superseded] }],
    [waiting(9, 'other'), { 9: [capacity] }],
    [waiting(9, 'other'), {}],
    [{ ...waiting(9, 'other'), runner_id: 3 }, { 9: [lost] }],
    [{ ...waiting(9, 'other'), steps: undefined }, { 9: [lost] }],
    [{ ...waiting(9, 'other'), conclusion: 'failure' }, { 9: [lost] }],
  ]) {
    assert.deepEqual(await inspect([other], messages(table)), { unacquired: [], failed: ['other'] });
  }
});

test('an unrelated runner shortage cannot hide a failed worker comparison', async () => {
  const jobs = [waiting(1, 'native / verify'), job(2, 'comparison', 'failure')];
  const result = await inspect(jobs, messages({ 1: [lost] }));
  assert.deepEqual(result, { unacquired: ['native / verify'], failed: ['comparison'] });
  assert.equal(runnerNote(result, 1), '');
});

test('a rerun requires the newest failed attempt with no other failure', () => {
  const run = { id: 20, run_attempt: 2, event: 'pull_request', head_sha: 'head' };
  const accepted = { run, attempt: 2, newest: 20, openHeads: ['other', 'head'], unacquired: ['native / verify'], failed: [] };
  assert.equal(refusal(accepted), '');
  assert.equal(refusal({ ...accepted, run: { ...run, event: 'push' }, openHeads: [] }), '');
  assert.equal(refusal({ ...accepted, run: { ...run, event: 'schedule' }, openHeads: [] }), '');
  for (const [change, reason] of [
    [{ failed: ['quick'] }, /other jobs did not pass: quick/],
    [{ unacquired: [] }, /every job received a runner/],
    [{ attempt: 1 }, /later attempt/],
    [{ newest: 21 }, /newer run/],
    [{ newest: -Infinity }, /newer run/],
    [{ openHeads: ['other'] }, /no open pull request/],
    [{ attempt: attemptLimit, run: { ...run, run_attempt: attemptLimit } }, /reached the limit/],
  ]) assert.match(refusal({ ...accepted, ...change }), reason);
});

// Serve recorded response shapes and collect every request.
function fake(routes, requests = []) {
  return { requests, request: async (url, { method, headers }) => {
    assert.equal(headers.authorization, 'Bearer token');
    const { pathname, searchParams } = new URL(url);
    const path = pathname.replace('/repos/owner/project/', '');
    requests.push(`${method} ${path}`);
    const route = routes[`${method} ${path}`];
    const body = typeof route === 'function' ? route(searchParams) : route;
    if (body === undefined || typeof body === 'number') return { ok: false, status: body ?? 404 };
    return { ok: true, status: 200, json: async () => body };
  } };
}

const scenario = (jobs, table, { event = 'pull_request', runs = [{ id: 20 }], heads = ['head'] } = {}) => ({
  'GET actions/runs/20': { id: 20, run_attempt: 1, event, head_sha: 'head', head_branch: 'topic', workflow_id: 5,
    head_repository: { full_name: 'fork/project' } },
  'GET actions/runs/20/attempts/1/jobs': { jobs },
  'GET actions/workflows/5/runs': query => {
    assert.equal(query.get('event'), event);
    assert.equal(query.get('branch'), 'topic');
    return { workflow_runs: runs.map(run => ({ head_repository: { full_name: 'fork/project' }, ...run })) };
  },
  'GET pulls': heads.map(sha => ({ head: { sha } })),
  ...Object.fromEntries(Object.entries(table).map(([id, list]) =>
    [`GET check-runs/${id}/annotations`, list.map(message => ({ message }))])),
  'POST actions/runs/20/rerun-failed-jobs': {},
});
const post = 'POST actions/runs/20/rerun-failed-jobs';

test('the controller reruns unacquired jobs once and leaves every other run alone', async () => {
  const jobs = [job(1, 'quick', 'success'), waiting(2, 'tooling / verify'), job(3, 'Native CI acceptance', 'failure')];
  const run = async routes => {
    const api = fake(routes);
    const result = await rerun(client('owner/project', 'token', api.request, 0), 20, 1);
    return { ...result, posts: api.requests.filter(request => request.startsWith('POST')) };
  };
  const accepted = await run(scenario(jobs, { 2: [lost] }));
  assert.deepEqual(accepted, { unacquired: ['tooling / verify'], failed: [], reason: '', posts: [post] });
  for (const [event, gate] of [['pull_request', 'Native CI acceptance'], ['push', 'Main validation acceptance']]) {
    const grouped = [waiting(2, 'macos / verify'), job(3, gate, 'failure')];
    assert.deepEqual(await run(scenario(grouped, { 2: [lost] }, { event })),
      { unacquired: ['macos / verify'], failed: [], reason: '', posts: [post] });
    grouped[0] = job(2, 'macos / verify', 'failure');
    assert.deepEqual((await run(scenario(grouped, {}, { event }))).posts, []);
  }
  // Another repository's branch of the same name is unrelated work.
  const unrelated = { runs: [{ id: 30, head_repository: { full_name: 'owner/project' } }, { id: 20 }] };
  assert.deepEqual((await run(scenario(jobs, { 2: [lost] }, unrelated))).posts, [post]);
  for (const routes of [
    scenario([...jobs, job(4, 'native / verify', 'failure')], { 2: [lost] }),
    scenario(jobs, { 2: [superseded] }),
    scenario(jobs, { 2: [lost] }, { runs: [{ id: 21 }, { id: 20 }] }),
    scenario(jobs, { 2: [lost] }, { runs: [] }),
    scenario(jobs, { 2: [lost] }, { heads: ['new head'] }),
  ]) {
    const refused = await run(routes);
    assert.notEqual(refused.reason, '');
    assert.deepEqual(refused.posts, []);
  }
});

test('API reads paginate and survive a transient error, while failures stop the rerun', async () => {
  const jobs = Array.from({ length: 100 }, (_, index) => job(index + 1, `job ${index}`, 'success'));
  let failures = 1;
  const routes = { ...scenario([], { 200: [lost] }),
    'GET actions/runs/20/attempts/1/jobs': query =>
      failures-- > 0 ? 502 : { jobs: query.get('page') === '1' ? jobs : [waiting(200, 'cli / build')] } };
  const api = fake(routes);
  const result = await rerun(client('owner/project', 'token', api.request, 0), 20, 1);
  assert.deepEqual(result.unacquired, ['cli / build']);
  assert.equal(api.requests.filter(request => request === post).length, 1);

  for (const [path, value] of [
    ['GET actions/runs/20/attempts/1/jobs', 500], ['GET actions/runs/20/attempts/1/jobs', {}],
    ['GET check-runs/200/annotations', 403], [post, 502],
  ]) {
    const broken = fake({ ...scenario([waiting(200, 'cli / build')], { 200: [lost] }), [path]: value });
    await assert.rejects(rerun(client('owner/project', 'token', broken.request, 0), 20, 1));
    assert(broken.requests.filter(request => request === post).length <= 1);
    if (path !== post) assert(!broken.requests.includes(post));
  }
});

test('the summary separates missing runners from failures and states the next step', () => {
  const only = { unacquired: ['native / verify'], failed: [] };
  const mixed = { unacquired: ['native / verify'], failed: ['quick'] };
  assert.equal(describe({ unacquired: [], failed: ['quick'] }, 1), '');
  assert.match(describe(only, 1), /validated nothing:\n\n- native \/ verify\n\nNo other job failed.*rerun automatically until attempt 10, unless a newer run replaces this one\.\n$/);
  assert.match(describe(only, attemptLimit), /Automatic reruns stopped at attempt 10. Rerun the failed jobs manually/);
  assert.match(describe(mixed, 1), /need review:\n\n- quick\n$/);
  assert.doesNotMatch(describe(mixed, 1), /automatically/);
  assert.equal(runnerNote(mixed, 1), '');
  assert.equal(runnerNote({ unacquired: [], failed: [] }, 1), '');
  const script = fileURLToPath(new URL('ci-runner-acquisition.mjs', import.meta.url));
  for (const args of [[], ['report', '1'], ['rerun', '1', '0'], ['rerun', '1;x', '1'], ['other', '1', '1']]) {
    assert.throws(() => execFileSync(process.execPath, [script, ...args], {
      stdio: 'pipe', env: { ...process.env, GH_TOKEN: 'token', GITHUB_REPOSITORY: 'owner/project' },
    }), error => String(error.stderr).includes('Usage:'));
  }
});

test('the rerun workflow holds a write token but never executes the validated ref', () => {
  const source = workflow('rerun-unacquired-jobs');
  assert.match(source, /^on:\n  workflow_run:\n    workflows: \[([^\]]+)\]\n    types: \[completed\]\n\n/m);
  const watched = source.match(/workflows: \[([^\]]+)\]/)[1].split(', ');
  assert.deepEqual(watched, ['pull-request', 'push-validation'].map(name => workflow(name).match(/^name: (.+)$/m)[1]));
  assert(source.includes("if: github.event.workflow_run.conclusion == 'failure'"));
  assert.match(source, /^permissions: \{\}$/m);
  assert(source.includes('group: rerun-unacquired-${{ github.event.workflow_run.id }}'));
  assert(source.includes('persist-credentials: false'));
  assert(!/^\s+(?:ref|repository):/m.test(source), 'checkout stays on the default branch');
  assert.equal(source.match(/^\s+run: /gm).length, 1);
  assert(source.includes('run: node tools/ci-runner-acquisition.mjs rerun "$RUN_ID" "$RUN_ATTEMPT"'));
});

test('acceptance decides before and independently of the runner report', async () => {
  for (const [name, accept] of [['pull-request', 'accept'], ['push-validation', 'accept-main']]) {
    const source = workflow(name);
    const block = source.slice(source.indexOf('\n  acceptance:\n'));
    const [decision, report] = block.split('      - name: Name the jobs that never received a runner\n');
    assert(decision.endsWith(`        run: node tools/ci-plan.mjs ${accept}\n`));
    // A renamed acceptance job would count as a failure and stop every rerun.
    const title = decision.match(/^    name: (.+)$/m)[1];
    assert.deepEqual(await inspect([job(1, title, 'failure')], messages({})), { unacquired: [], failed: [] });
    assert(!decision.includes('continue-on-error'));
    assert(report.startsWith('        id: runners\n        if: failure()\n        continue-on-error: true\n'));
    assert(report.includes('node tools/ci-runner-acquisition.mjs report "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"'));
    assert(block.includes('      actions: read\n      checks: read\n      contents: read\n'));
    assert(source.includes('tools/recovery-workspace-test.mjs tools/ci-runner-acquisition-test.mjs'));
  }
});

function windowFixture(count = 1) {
  const time = 1700000000;
  const history = Array.from({ length: count + 1 }, (_, i) =>
    ({ sha: String(i).padStart(40, '0'), time: time + (count - i - 1) * 20 }));
  const runs = history.map(({ sha, time }, i) => ({
    id: 300 - i, event: 'push', head_sha: sha, status: 'completed', run_attempt: 1,
    updated_at: new Date(time * 1000).toISOString(), conclusion: i === count ? 'success' : 'failure',
  }));
  const pr = { state: 'open', draft: false, head: { sha: 'f'.repeat(40) }, base: { ref: 'main' } };
  const jobs = [job(1, 'plan', 'success'), waiting(2, 'native / verify'),
    job(3, 'targets / Verify', 'success'), job(4, 'Main validation acceptance', 'failure', {
      steps: [{ name: 'Require every planned main authority', conclusion: 'failure' },
        { name: 'Name the jobs that never received a runner', conclusion: 'success' }],
    })];
  const needs = {
    plan: { result: 'success', outputs: {
      code: 'true', cli: 'false', memory: 'false', documentation: 'false', tooling: 'false',
    } },
    native: { result: 'abandoned' }, targets: { result: 'success' },
    macos: { result: 'skipped' }, cli: { result: 'skipped' },
    memory: { result: 'skipped' }, documentation: { result: 'skipped' }, comparison: { result: 'skipped' },
  };
  const checks = [{ name: 'Native CI acceptance', state: 'SUCCESS', workflow: 'Pull request validation' }];
  const github = {
    pr: () => pr, main: () => history[0].sha, history: () => history,
    runs: () => runs, jobs: () => jobs, checks: () => checks, annotations: messages({ 2: [capacity, lost] }),
    log: () => '2026-01-01T00:00:00Z   NEEDS_JSON: ' + JSON.stringify(needs, null, 2) + '\n',
  };
  return { github, jobs, needs, runs, checks, pr, time };
}

test('runner-only window counts the proposed merge and never restarts the clock', async () => {
  const { github, time, runs } = windowFixture(4);
  const allowed = await checkWindow(github, '7', () => time + 7199);
  assert.equal(allowed.unvalidated, 4);
  assert.equal(allowed.afterMerge, 5);
  assert.deepEqual(allowed.unacquired, ['native / verify']);
  runs[0].run_attempt = 3;
  await assert.rejects(checkWindow(github, '7', () => time + 7200), /120-minute/);
  await assert.rejects(checkWindow(windowFixture(5).github, '7', () => time + 60), /five-commit/);
  await assert.rejects(checkWindow(windowFixture(0).github, '7', () => time + 60), /No unvalidated/);
  let timeRead = 0;
  await assert.rejects(checkWindow(github, '7', () => time + 7199 + timeRead++), /120-minute/);
});

test('incomplete, unrelated or changing results cannot authorize a merge', async () => {
  for (const change of [
    f => { f.checks.length = 0; },
    f => { f.checks.push({ state: 'PENDING' }); },
    f => { f.pr.draft = true; },
    f => { f.runs.pop(); },
    f => { delete f.runs[0].updated_at; },
    f => { f.runs[0].conclusion = 'cancelled'; },
    f => { f.runs[0].event = 'schedule'; },
    f => { f.github.annotations = messages({ 2: [superseded, capacity] }); },
    f => { f.jobs[1].runner_id = 7; },
    f => { delete f.jobs[1].runner_id; },
    f => { f.jobs[2].status = 'queued'; },
    f => { f.jobs[1].steps = [{ name: 'Set up job' }]; },
    f => { f.jobs[2].conclusion = 'failure'; },
    f => { f.jobs[3].steps[0].name = 'Checkout'; },
    f => { f.jobs.pop(); },
    f => { f.jobs.shift(); },
    f => { delete f.needs.memory; },
    f => { f.needs.targets.result = 'skipped'; },
    f => { f.needs.native.result = 'failure'; },
    f => { f.github.log = () => ''; },
    f => { f.github.log = () => { throw new Error('log unavailable'); }; },
    f => { f.github.checks = () => { f.pr.head.sha = 'a'.repeat(40); return f.checks; }; },
    f => { f.github.checks = () => { f.github.main = () => 'new'; return f.checks; }; },
    f => { f.github.checks = () => { f.github.runs = () => [{ ...f.runs[0], run_attempt: 2 }, f.runs[1]]; return f.checks; }; },
  ]) {
    const fixture = windowFixture();
    change(fixture);
    await assert.rejects(checkWindow(fixture.github, '7', () => fixture.time + 60), Error, String(change));
  }
  const { github, jobs } = windowFixture();
  const log = github.log();
  assert.throws(() => readNeeds(log + log), /ambiguous/);
  assert.deepEqual(await checkAttempt([], false, github), []);
  await assert.rejects(checkAttempt([], true, github), /Missing/);
  await assert.rejects(checkAttempt([...jobs, job(9, 'other', 'failure')], false, github), /failure/);
});

test('a queued retry cannot hide a real failure in a prior attempt or another main run', async () => {
  const { github, jobs, runs, time } = windowFixture();
  runs[0] = { ...runs[0], run_attempt: 2, status: 'queued', conclusion: null };
  github.jobs = (id, attempt) => attempt === 1 ? jobs : [job(10, 'native / verify', null, { status: 'queued' })];
  assert.equal((await checkWindow(github, '7', () => time + 60)).afterMerge, 2);
  runs.push({ ...runs[0], id: 400, head_sha: runs[1].head_sha, event: 'schedule' });
  github.jobs = (id, attempt) => id === 400 ? [job(15, 'cli / build', 'failure')] : jobs;
  await assert.rejects(checkWindow(github, '7', () => time + 60), /cli/);
  runs.pop();
  jobs.push(job(16, 'macos / verify', 'failure'));
  await assert.rejects(checkWindow(github, '7', () => time + 60), /macos/);
});

test('the main issue reports an unvalidated commit once per run and keeps failures explicit', () => {
  const step = workflow('push-validation').match(
    /      - name: Open or update the main failure issue\n[^]*?        run: \|\n([^]*?)(?=      - name: )/)[1];
  const script = step.replace(/^ {10}/gm, '');
  const directory = mkdtempSync(join(tmpdir(), 'native-main-issue-'));
  try {
    const gh = join(directory, 'gh');
    // Record writes and evaluate the duplicate check against the saved issue.
    writeFileSync(gh, `#!${process.execPath}
const { appendFileSync, existsSync, readFileSync } = require('node:fs');
const args = process.argv.slice(2);
const file = process.env.STATE;
const bodies = existsSync(file) ? readFileSync(file, 'utf8').trim().split('\\n').map(line => JSON.parse(line).body) : [];
if (args[1] === 'list') { if (bodies.length) console.log('12'); }
else if (args[1] === 'view') console.log(bodies.includes(process.env.body));
else appendFileSync(file, JSON.stringify({ action: args[1], body: args[args.indexOf('--body') + 1] }) + '\\n');
`);
    chmodSync(gh, 0o755);
    const state = join(directory, 'issue');
    const run = (note, url) => {
      execFileSync('/bin/bash', ['-e', '-c', script], { stdio: 'pipe', env: {
        PATH: `${directory}:${process.env.PATH}`, STATE: state, TITLE: 'Main validation is failing',
        RUNNER_NOTE: note, RUN_URL: url, BASE_SHA: 'base', GITHUB_SHA: 'head',
        GITHUB_SERVER_URL: 'https://example.invalid', GITHUB_REPOSITORY: 'owner/project',
      } });
      return existsSync(state) ? readFileSync(state, 'utf8').trim().split('\n').map(line => JSON.parse(line)) : [];
    };
    const only = { unacquired: ['native / verify'], failed: [] };
    const first = run(runnerNote(only, 1), 'run-1');
    assert.equal(first.length, 1);
    assert.equal(first[0].action, 'create');
    assert.match(first[0].body, /incomplete at head[^]*run-1[^]*rerun automatically[^]*ci-main-window.mjs PR_NUMBER[^]*five unvalidated merges or 120 minutes/);
    assert.equal(run(runnerNote(only, 2), 'run-1').length, 1, 'one report per run');
    assert.equal(run(runnerNote(only, attemptLimit), 'run-1').length, 2, 'the limit needs a new report');
    assert.equal(run(runnerNote(only, 1), 'run-2').length, 3);
    for (const count of [4, 5]) {
      const failures = run('', 'run-2');
      assert.equal(failures.length, count, 'every confirmed failure is reported');
      assert.equal(failures.at(-1).action, 'comment');
      assert.match(failures.at(-1).body, /^Main validation failed at head[^]*Fix or revert this on main/);
    }
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});
