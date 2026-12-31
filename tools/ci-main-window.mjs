// Read-only evidence for the feature-merge exception. Never change a check,
// rerun a workflow, or merge a PR here.
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';
import { mainAcceptance } from './ci-plan.mjs';
import { inspect } from './ci-runner-acquisition.mjs';

const limit = 5;
const duration = 120 * 60;
const acceptance = 'Main validation acceptance';

function requireEvidence(condition, message) {
  if (!condition) throw new Error(message);
}

export function windowFor(history, runs, now) {
  requireEvidence(runs.every(run => Number.isFinite(Date.parse(run.updated_at))), 'Missing validation time');
  const green = history.findIndex(commit => runs.some(run =>
    run.head_sha === commit.sha && run.status === 'completed' && run.conclusion === 'success'));
  requireEvidence(green >= 0 && green < limit, 'No passing main within the five-commit limit');
  requireEvidence(green > 0, 'No unvalidated main changes need this exception');
  const pending = history.slice(0, green);
  const first = pending.at(-1).time;
  requireEvidence(Number.isSafeInteger(first) && first > 0 && first <= now && now < first + duration,
    'The 120-minute window expired or the first merge time is invalid');
  const lastPass = Math.max(...runs.filter(run => run.head_sha === history[green].sha &&
    run.conclusion === 'success').map(run => Date.parse(run.updated_at)));
  const outstanding = runs.filter(run => pending.some(commit => run.head_sha === commit.sha) ||
    (run.conclusion !== 'success' && Date.parse(run.updated_at) >= lastPass));
  for (const commit of pending) {
    requireEvidence(outstanding.some(run => run.event === 'push' && run.head_sha === commit.sha),
      'Missing main push validation');
  }
  return { outstanding, first, count: green, base: history[green].sha };
}

export function readNeeds(log) {
  // GitHub includes the JSON passed to the acceptance controller in the step log.
  const matches = [...log.replaceAll('\r', '').matchAll(/^\S+Z +NEEDS_JSON: (\{\n[^]*?^\})$/gm)];
  requireEvidence(matches.length === 1, 'Missing or ambiguous main acceptance inputs');
  return JSON.parse(matches[0][1]);
}

export async function checkAttempt(jobs, completed, github) {
  requireEvidence(jobs.every(job => ['completed', 'in_progress', 'queued', 'waiting', 'pending'].includes(job.status)
    && (job.status === 'completed' ? job.conclusion != null : job.conclusion === null)
    && (job.conclusion !== 'cancelled' || job.runner_id === 0)
    && job.name !== 'Native CI acceptance' && job.conclusion !== 'neutral'), 'Unknown main job result');
  const { unacquired, failed } = await inspect(jobs, async id =>
    (await github.annotations(id)).filter(text => text.startsWith('The job was not acquired by Runner of type hosted')));
  requireEvidence(!failed.length, 'Main has another failure: ' + failed.join(', '));
  const decisions = jobs.filter(job => job.name === acceptance);
  if (!completed && !decisions.some(job => job.status === 'completed')) return [];
  requireEvidence(jobs.every(job => job.status === 'completed') && decisions.length === 1 &&
    unacquired.length > 0, 'Missing main results or no confirmed runner acquisition failure');
  const decision = decisions[0];
  const errors = decision.steps.filter(step => !['success', 'skipped'].includes(step.conclusion));
  requireEvidence(decision.conclusion === 'failure' && errors.length === 1 &&
    errors[0].name === 'Require every planned main authority' && errors[0].conclusion === 'failure' &&
    decision.steps.some(step => step.name === 'Name the jobs that never received a runner' &&
      step.conclusion === 'success'), 'Main acceptance failed for another or unknown reason');
  const needs = readNeeds(await github.log(decision.id));
  for (const [name, value] of Object.entries(needs)) {
    if (value?.result === 'success') {
      requireEvidence(jobs.some(job => job.name.split(' / ')[0] === name && job.conclusion === 'success'),
        'Missing successful job for ' + name);
    }
  }
  const missing = new Set(unacquired.map(name => name.split(' / ')[0]));
  const mismatches = mainAcceptance(needs);
  // Only the aggregates with annotated, never-started jobs may be incomplete.
  // Even one missing result or a skipped planned check must still stop the merge.
  requireEvidence(mismatches.length === missing.size && mismatches.every(message => {
    const key = message.split(':')[0];
    return missing.delete(key) && ['abandoned', 'cancelled'].includes(needs[key]?.result) &&
      message.startsWith(key + ': expected success');
  }), 'Unexplained main acceptance failure');
  return unacquired;
}

export async function checkWindow(github, number, clock = () => Math.floor(Date.now() / 1000)) {
  const pr = github.pr(number);
  requireEvidence(pr.state === 'open' && pr.draft === false && pr.base.ref === 'main',
    'Expected an open, ready PR into main');
  const head = pr.head.sha;
  requireEvidence(/^[0-9a-f]{40}$/.test(head), 'Invalid PR head');
  const main = github.main();
  const history = github.history(main);
  requireEvidence(history[0]?.sha === main, 'Missing main history');
  const runs = github.runs();
  const window = windowFor(history, runs, clock());
  const blocked = new Set();
  const active = [];
  for (const run of window.outstanding) {
    requireEvidence(Number.isSafeInteger(run.run_attempt) && run.run_attempt > 0 &&
      (run.status === 'completed' ? run.conclusion === 'failure' :
        ['pending', 'queued', 'in_progress', 'waiting'].includes(run.status) && run.conclusion === null),
      'Unknown main outcome for run ' + run.id);
    for (let attempt = 1; attempt <= run.run_attempt; attempt++) {
      const completed = attempt < run.run_attempt || run.status === 'completed';
      // A job can fail without changing the enclosing run's status. Read
      // active attempts last, after the slower annotation and log requests.
      if (!completed) {
        active.push(run);
        continue;
      }
      const jobs = github.jobs(run.id, attempt);
      for (const name of await checkAttempt(jobs, true, github)) blocked.add(name);
    }
  }
  requireEvidence(blocked.size > 0, 'No confirmed runner-only failure. Follow normal main rules');
  const checks = github.checks(number);
  requireEvidence(checks.every(check => check.state === 'SUCCESS') &&
    checks.some(check => check.name === 'Native CI acceptance' && check.workflow === 'Pull request validation'),
    'Every required PR check must pass');
  for (const run of active) {
    await checkAttempt(github.jobs(run.id, run.run_attempt), false, github);
  }
  const current = github.pr(number);
  requireEvidence(current.head.sha === head && current.state === 'open' && current.draft === false &&
    current.base.ref === 'main' && github.main() === main, 'PR or main changed. Check again');
  const fresh = windowFor(history, github.runs(), clock());
  const key = items => items.map(r => [r.id, r.run_attempt, r.status, r.conclusion]).sort();
  requireEvidence(window.base === fresh.base &&
    JSON.stringify(key(window.outstanding)) === JSON.stringify(key(fresh.outstanding)),
    'Main validation changed. Check again');
  return { main, head, unvalidated: window.count, afterMerge: window.count + 1,
    expires: new Date((window.first + duration) * 1000).toISOString(), unacquired: [...blocked] };
}

function command(tool, args) {
  return execFileSync(tool, args, { encoding: 'utf8', timeout: 30000, maxBuffer: 16 * 1024 * 1024 });
}

export function reader() {
  const read = path => command('gh', ['api', 'repos/{owner}/{repo}/' + path]);
  const api = path => JSON.parse(read(path));
  return {
    pr: number => api('pulls/' + number),
    main: () => api('git/ref/heads/main').object.sha,
    checks: number => JSON.parse(command('gh',
      ['pr', 'checks', number, '--required', '--json', 'name,state,workflow'])),
    history: sha => {
      requireEvidence(/^[a-f0-9]{40}$/.test(sha), 'Invalid main revision');
      const commits = command('git', ['rev-list', '--first-parent', '--timestamp',
        '--max-count=' + (limit + 1), sha, '--']);
      return commits.trim().split('\n').map(line => {
        const [time, sha] = line.split(' ');
        return { time: Number(time), sha };
      });
    },
    runs: () => api('actions/workflows/push-validation.yml/runs?branch=main&per_page=100')
      .workflow_runs.filter(run => ['push', 'schedule'].includes(run.event)),
    jobs: (id, attempt) => {
      const { total_count, jobs } = api('actions/runs/' + id + '/attempts/' + attempt + '/jobs?per_page=100');
      requireEvidence(jobs.length === total_count, 'Incomplete main job list');
      return jobs;
    },
    annotations: id => api('check-runs/' + id + '/annotations?per_page=100').map(item => item.message),
    // Capture the log for JSON parsing only. Never echo terminal controls.
    log: id => command('gh', ['api', '--allow-escape-sequences',
      'repos/{owner}/{repo}/actions/jobs/' + id + '/logs']),
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const [number] = process.argv.slice(2);
    requireEvidence(process.argv.length === 3 && /^[1-9][0-9]*$/.test(number),
      'Usage: node tools/ci-main-window.mjs PR_NUMBER');
    const result = await checkWindow(reader(), number);
    console.log('Runner-only exception available for one feature merge. Main remains unvalidated.');
    console.log(JSON.stringify(result, null, 2));
  } catch (error) {
    console.error('No runner-only exception: ' + error.message);
    process.exitCode = 1;
  }
}
