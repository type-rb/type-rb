// Choose local feedback only. PR acceptance is always planned from committed
// inputs by ci-plan.mjs and never consults the local success record.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, readdirSync } from 'node:fs';
import { release } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { classify } from './ci-plan.mjs';

// Changes to the check implementations or their fixtures keep all the
// original probes. The quick job runs the CLI closure and reference suites
// only for non-registry code and CLI changes.
function ordinary(path, hasCompilerSource) {
  return /^compiler\/(src|cli|packages\/internal)\/[a-z0-9_/-]+\.trb$/.test(path) ||
    (hasCompilerSource && /^recovery\/src\/compiler\/(layout|mutations)\.trb$/.test(path)) ||
    path.startsWith('compiler/conformance/') || path.startsWith('tools/fixtures/') ||
    path.startsWith('fixtures/projects/') || path === 'tools/native-language-cases.json' ||
    (/^tools\/native-[a-z0-9-]+-test\.py$/.test(path) &&
      !/^tools\/native-(bootstrap|test-|web-)/.test(path)) ||
    path.endsWith('.md') || path.startsWith('docs/');
}

export function profile(paths, full = false) {
  if (full) return 'code';
  // Assume modifications for the registry exception. Including an addition
  // or a deletion can only select more local checks in this case.
  const plan = classify(paths, false, 'tiered', paths.map(path => ({ path, status: 'M' })));
  if (!plan.code && !plan.cli) {
    return paths.some(path => /^tools\/ci-plan(-test)?\.mjs$/.test(path)) ? 'planner' : 'documentation';
  }
  // Keep local recovery checks for the two tables synchronized with source
  // edits. Independent recovery changes still take the broad path.
  const source = paths.some(path => path.startsWith('compiler/src/'));
  if (!plan.quick || !plan.cli || plan.registry_only ||
      !paths.every(path => ordinary(path, source))) return 'code';
  if (plan.tooling && paths.some(path => path.startsWith('fixtures/projects/'))) return 'projects';
  // CLI-only changes need local Linux setup controls because they can skip
  // the macOS tooling job that checks them for other source changes.
  return plan.tooling ? 'source' : 'cli';
}

export function localPaths(base, cwd) {
  const names = args => execFileSync('git', [...args, '-z'], { cwd, encoding: 'utf8' })
    .split('\0').filter(Boolean);
  return [...new Set([...names(['diff', '--name-only', '--no-renames', base]),
    ...names(['ls-files', '--others', '--exclude-standard'])])];
}

// Only compiler type checking and snapshot generation are deterministic
// enough to reuse. Read the actual working tree, including untracked files,
// and the compiler bytes. A missing input or symlink disables reuse.
export function coreKey(reference, root = '.') {
  const key = createHash('sha256');
  const add = value => key.update(String(value.length)).update(':').update(value);
  function input(path) {
    const info = lstatSync(path);
    add(path);
    if (info.isDirectory()) {
      add('directory');
      for (const name of readdirSync(path).sort()) input(join(path, name));
    } else if (info.isFile()) {
      add('file');
      add(readFileSync(path));
    } else {
      throw new Error('Unsupported preflight input');
    }
  }
  add(JSON.stringify([process.platform, process.arch, release(), process.version, process.env.PATH]));
  add(execFileSync('python3', ['-c', 'import sys; print(sys.executable, sys.version)']));
  add(readFileSync(new URL('./preflight.sh', import.meta.url)));
  add(readFileSync(new URL(import.meta.url)));
  input(reference);
  for (const path of ['TYPE_RB_REVISION', 'compiler/trbconfig.jsonc', 'compiler/go.mod', 'compiler/src',
    'recovery/src/managed/snapshot.trb', 'tools/compiler_sources.py',
    'tools/check-bootstrap-snapshot.sh', 'tools/bootstrap_snapshot_size.py']) input(join(root, path));
  return key.digest('hex');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [, , command, arg, extra] = process.argv;
  if (command === 'key') {
    try {
      console.log(coreKey(arg));
    } catch {
      // The checks themselves handle invalid inputs and report the cause.
      console.error('preflight: unable to fingerprint compiler inputs, running checks');
    }
  } else if (command === 'plan') {
    console.log(profile(localPaths(arg), extra === '--full'));
  } else {
    throw new Error('Unknown preflight command');
  }
}
