// Run: node --test scripts/sync.test.mjs
// Runs sync.sh in a throwaway repository with its own HOME, so no real link or client changes.
// Needs bash and mikefarah yq v4 on PATH, as sync.sh itself does.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const syncScript = fileURLToPath(new URL('./sync.sh', import.meta.url));
const skip = spawnSync('yq', ['--version'], { encoding: 'utf8' }).status === 0 ? false : 'yq is not on PATH';

// A repository with two internal skills and no git-based ones, so sync.sh needs no network.
function sync(localYaml) {
  const root = mkdtempSync(join(tmpdir(), 'sync-test-'));
  try {
    mkdirSync(join(root, 'scripts'));
    cpSync(syncScript, join(root, 'scripts', 'sync.sh'));
    writeFileSync(join(root, 'external-skills.yaml'),
      'skills:\n  - name: alpha\n    type: internal\n  - name: beta\n    type: internal\n');
    for (const name of ['alpha', 'beta']) {
      mkdirSync(join(root, 'skills', name), { recursive: true });
      writeFileSync(join(root, 'skills', name, 'SKILL.md'), `# ${name}\n`);
    }
    if (localYaml !== undefined) writeFileSync(join(root, 'local.yaml'), localYaml);
    const home = join(root, 'home');
    mkdirSync(home);
    // A relative script path keeps dirname portable between Git Bash and Linux.
    const run = spawnSync('bash', ['scripts/sync.sh'], {
      cwd: root, encoding: 'utf8', env: { ...process.env, HOME: home, USERPROFILE: home },
    });
    const viewDir = join(root, 'skills-without-plugins');
    return {
      status: run.status,
      output: `${run.stdout}${run.stderr}`,
      view: existsSync(viewDir) ? readdirSync(viewDir).sort() : null,
    };
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

test('hides a skill a configured plugin delivers and reports names it cannot hide', { skip }, () => {
  const result = sync([
    'plugins:',
    '  team-tools:',
    '    mode: published',
    '    delivers: [alpha, missing-skill, "../escape"]',
    '',
  ].join('\n'));
  assert.equal(result.status, 0, result.output);
  assert.deepEqual(result.view, ['beta']);
  assert.match(result.output, /skills-without-plugins \(1 linked, 1 left to plugins\)/);
  assert.match(result.output, /delivers missing-skill, but skills\/missing-skill does not exist/);
  assert.match(result.output, /delivers '\.\.\/escape', which is not a skill name/);
});

test('accepts one name or a list, and drops a trailing slash', { skip }, () => {
  const result = sync([
    'plugins:',
    '  team-tools:',
    '    delivers: alpha',
    '  other-tools:',
    '    delivers: ["beta/"]',
    '',
  ].join('\n'));
  assert.equal(result.status, 0, result.output);
  assert.deepEqual(result.view, []);
  assert.doesNotMatch(result.output, /⚠️/);
});

test('keeps every skill when no plugin delivers anything', { skip }, () => {
  for (const localYaml of [undefined, 'plugins:\n  team-tools:\n    mode: published\n', 'collections: {}\n']) {
    const result = sync(localYaml);
    assert.equal(result.status, 0, result.output);
    assert.deepEqual(result.view, ['alpha', 'beta'], String(localYaml));
    assert.doesNotMatch(result.output, /⚠️/);
  }
});
