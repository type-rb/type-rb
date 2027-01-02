import { appendFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { pathToFileURL } from 'node:url';

const success = item => item?.status === 'completed' && item.conclusion === 'success';
const positive = id => Number.isSafeInteger(id) && id > 0;

// A successful docs-only push is not proof that Darwin CLI actually ran.
export function dailyDarwin(env, api, now = Date.now()) {
  const { GITHUB_EVENT_NAME: event, GITHUB_REF: ref, GITHUB_REPOSITORY: repo, GITHUB_SHA: sha } = env;
  if (event !== 'schedule' || ref !== 'refs/heads/main' ||
      !/^[a-f0-9]{40}$/.test(sha) || !/^[\w.-]+\/[\w.-]+$/.test(repo)) return;
  const fresh = value => {
    if (typeof value !== 'string') return false;
    const age = now - Date.parse(value);
    return age >= 0 && age < 24 * 60 * 60 * 1000;
  };
  const root = 'repos/' + repo + '/actions/';
  try {
    const runs = api(root + 'workflows/push-validation.yml/runs?branch=main&event=push&head_sha=' + sha);
    if (runs.total_count !== 1 || runs.workflow_runs.length !== 1) return;
    const [run] = runs.workflow_runs;
    if (!success(run) || !positive(run.id) || run.path !== '.github/workflows/push-validation.yml' ||
        run.event !== 'push' || run.head_branch !== 'main' || run.head_sha !== sha ||
        run.repository?.full_name !== repo || run.head_repository?.full_name !== repo ||
        !fresh(run.updated_at)) return;
    const result = api(root + 'runs/' + run.id + '/jobs?per_page=100');
    if (result.jobs.length !== result.total_count) return;
    const jobs = result.jobs.filter(j => j.name === 'cli / build');
    if (jobs.length !== 1) return;
    const [job] = jobs;
    if (!success(job) || !positive(job.id) || !positive(job.runner_id) || job.run_id !== run.id ||
        job.head_sha !== sha || job.head_branch !== 'main' || !fresh(job.completed_at) ||
        Date.parse(job.completed_at) > Date.parse(run.updated_at) ||
        !Array.isArray(job.labels) || !job.labels.includes('macos-15')) return;
    const checks = job.steps.filter(step => step.name === 'Require the selected CLI coverage');
    if (checks.length !== 1 || !success(checks[0])) return;
    return { run: run.id, job: job.id };
  } catch {
    // Failed lookups or incomplete API responses require fresh validation.
    return;
  }
}

function github(path) {
  return JSON.parse(execFileSync('gh', ['api', path], { encoding: 'utf8', timeout: 15000 }));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const proof = dailyDarwin(process.env, github);
  const result = proof
    ? 'Reusing Darwin CLI validation from ' + process.env.GITHUB_SERVER_URL + '/' +
      process.env.GITHUB_REPOSITORY + '/actions/runs/' + proof.run + '/job/' + proof.job
    : 'No recent matching Darwin CLI validation was confirmed.';
  console.log(result);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, result + '\n');
  if (proof) appendFileSync(process.env.GITHUB_OUTPUT, 'verified_sha=' + process.env.GITHUB_SHA + '\n');
}
