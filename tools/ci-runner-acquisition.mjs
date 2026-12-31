// GitHub ends a hosted job that never received a runner as `cancelled`, with no
// steps, no runner and an annotation naming the acquisition failure. Nothing
// was validated, so acceptance still fails. This controller only names that
// cause in the acceptance summary and reruns those jobs on the same commit.
import { appendFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

export const attemptLimit = 10;
const annotation = 'was not acquired by Runner';
// Acceptance repeats the planned results and also compares worker evidence.
const aggregates = new Set(['Native CI acceptance', 'Main validation acceptance']);
const passing = new Set(['success', 'skipped', 'neutral']);

const neverStarted = job => job.conclusion === 'cancelled' && !job.runner_id && job.steps?.length === 0;

// Superseded and manually cancelled jobs can also have no steps, so the
// annotation is required. Everything else that did not pass counts as failed.
export async function inspect(jobs, annotations) {
  const unacquired = [];
  const failed = [];
  for (const job of jobs) {
    if (aggregates.has(job.name)) {
      const comparison = job.steps?.find(step => step.name === 'Compare Darwin and Linux worker evidence');
      if (comparison?.status === 'completed' && !['success', 'skipped'].includes(comparison.conclusion)) {
        failed.push(job.name);
      }
      continue;
    }
    if (job.status !== 'completed' || passing.has(job.conclusion)) continue;
    const messages = neverStarted(job) ? await annotations(job.id) : [];
    (messages.some(message => message.includes(annotation)) ? unacquired : failed).push(job.name);
  }
  return { unacquired, failed };
}

// Return the reason not to rerun, or an empty string.
export function refusal({ run, attempt, newest, openHeads, unacquired, failed }) {
  if (run.run_attempt !== attempt) return 'a later attempt already exists';
  if (failed.length) return `other jobs did not pass: ${failed.join(', ')}`;
  if (!unacquired.length) return 'every job received a runner';
  if (attempt >= attemptLimit) return `attempt ${attempt} reached the limit of ${attemptLimit}`;
  // A rerun joins the run's concurrency group and could displace newer work.
  if (newest !== run.id) return 'a newer run exists for the same branch and event';
  if (run.event === 'pull_request' && !openHeads.includes(run.head_sha)) return 'no open pull request has this head commit';
  return '';
}

export function client(repository, token, request = fetch, pause = 5000) {
  const call = async (path, method = 'GET') => {
    for (let remaining = 2; ; remaining -= 1) {
      const response = await request(`https://api.github.com/repos/${repository}/${path}`, {
        method, headers: { accept: 'application/vnd.github+json', authorization: `Bearer ${token}` },
      });
      if (response.ok) return method === 'GET' ? response.json() : undefined;
      // Only reads are repeated: a rerun request may have been accepted.
      if (method !== 'GET' || response.status < 500 || !remaining) {
        throw new Error(`GitHub API ${method} ${path}: ${response.status}`);
      }
      await new Promise(resolve => setTimeout(resolve, pause));
    }
  };
  const pages = async (path, key) => {
    const items = [];
    for (let page = 1; ; page += 1) {
      const body = await call(`${path}${path.includes('?') ? '&' : '?'}per_page=100&page=${page}`);
      const batch = key ? body[key] : body;
      if (!Array.isArray(batch)) throw new Error(`GitHub API ${path}: malformed list`);
      items.push(...batch);
      if (batch.length < 100) return items;
    }
  };
  return {
    run: id => call(`actions/runs/${id}`),
    jobs: (id, attempt) => pages(`actions/runs/${id}/attempts/${attempt}/jobs`, 'jobs'),
    annotations: async id => (await pages(`check-runs/${id}/annotations`)).map(({ message }) => message ?? ''),
    openHeads: async () => (await pages('pulls?state=open')).map(({ head }) => head.sha),
    async newest(run) {
      const query = new URLSearchParams({ event: run.event, branch: run.head_branch, per_page: '100' });
      const { workflow_runs: runs } = await call(`actions/workflows/${run.workflow_id}/runs?${query}`);
      return Math.max(...runs.filter(({ head_repository: head }) =>
        head?.full_name === run.head_repository?.full_name).map(({ id }) => id));
    },
    rerun: id => call(`actions/runs/${id}/rerun-failed-jobs`, 'POST'),
  };
}

export async function rerun(github, id, attempt) {
  const run = await github.run(id);
  const result = await inspect(await github.jobs(id, attempt), github.annotations);
  const reason = refusal({
    run, attempt, ...result, newest: await github.newest(run),
    openHeads: run.event === 'pull_request' ? await github.openHeads() : [],
  });
  if (!reason) await github.rerun(id);
  return { ...result, reason };
}

// The next step when missing runners are the only reason a run did not pass.
export function runnerNote({ unacquired, failed }, attempt) {
  if (!unacquired.length || failed.length) return '';
  return attempt < attemptLimit ? `The unacquired jobs rerun automatically until attempt ${attemptLimit}, unless a newer run replaces this one.` :
    `Automatic reruns stopped at attempt ${attempt}. Rerun the failed jobs manually.`;
}

export function describe(result, attempt) {
  const { unacquired, failed } = result;
  if (!unacquired.length) return '';
  const list = names => names.map(name => `- ${name}`).join('\n');
  return '### No runner was acquired\n\nGitHub provided no hosted runner for these jobs. ' +
    `They executed no step and validated nothing:\n\n${list(unacquired)}\n\n` +
    (failed.length ? `These jobs did not pass for another reason and need review:\n\n${list(failed)}\n` :
      `No other job failed. ${runnerNote(result, attempt)}\n`);
}

function append(file, text) {
  if (file) appendFileSync(file, text);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [mode, id, attempt] = process.argv.slice(2);
  const { GH_TOKEN, GITHUB_REPOSITORY, GITHUB_STEP_SUMMARY, GITHUB_OUTPUT } = process.env;
  if (!['report', 'rerun'].includes(mode) || !/^[1-9][0-9]*$/.test(id ?? '') ||
      !/^[1-9][0-9]*$/.test(attempt ?? '') || process.argv.length !== 5 || !GH_TOKEN || !GITHUB_REPOSITORY) {
    throw new Error('Usage: ci-runner-acquisition.mjs report|rerun RUN_ID ATTEMPT');
  }
  const github = client(GITHUB_REPOSITORY, GH_TOKEN);
  if (mode === 'report') {
    const result = await inspect(await github.jobs(id, attempt), github.annotations);
    for (const name of result.unacquired) console.log(`::error title=No runner acquired::${name} never started`);
    append(GITHUB_STEP_SUMMARY, describe(result, Number(attempt)));
    append(GITHUB_OUTPUT, `note=${runnerNote(result, Number(attempt))}\n`);
  } else {
    const { reason, unacquired } = await rerun(github, Number(id), Number(attempt));
    const message = reason ? `Not rerunning ${id}: ${reason}.` :
      `Rerunning ${id} after attempt ${attempt} for: ${unacquired.join(', ')}.`;
    console.log(message);
    append(GITHUB_STEP_SUMMARY, `${message}\n`);
  }
}
