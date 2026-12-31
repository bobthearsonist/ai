// Run: node --test scripts/skill-check.test.mjs
// Needs bash and jq on PATH, as the hook itself does.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const hooks = fileURLToPath(new URL('../skills/ai-repo-management/hooks/', import.meta.url));
const skip = spawnSync('jq', ['--version']).status === 0 ? false : 'jq is not on PATH';

// Returns a function that sends one edit to the hook. Its markers go to a folder of their own.
function start(t) {
  const markers = mkdtempSync(join(tmpdir(), 'skill-check-test-'));
  t.after(() => rmSync(markers, { recursive: true, force: true }));
  return (file_path, session_id = 's-1') => {
    // A relative script path works in Git Bash and on Linux.
    const run = spawnSync('bash', ['skill-check.sh'], {
      cwd: hooks, encoding: 'utf8', env: { ...process.env, TMPDIR: markers.replaceAll('\\', '/') },
      input: JSON.stringify({ session_id, tool_name: 'Edit', tool_input: { file_path } }),
    });
    assert.equal(run.status, 0, run.stderr);
    assert.equal(run.stderr, '');
    return run.stdout ? JSON.parse(run.stdout).hookSpecificOutput : null;
  };
}

for (const path of [
  '/home/me/AI/skills/demo/SKILL.md',
  '/home/me/.copilot/skills/demo/SKILL.md',
  'C:\\Users\\me\\.claude\\skills\\demo\\SKILL.md',
]) {
  test(`asks for the skill once: ${path}`, { skip }, (t) => {
    const edit = start(t);
    const reply = edit(path);
    assert.equal(reply.permissionDecision, 'deny');
    assert.match(reply.permissionDecisionReason, /ai-repo-management/);
    assert.equal(edit(path), null);
  });
}

test('asks again in another session', { skip }, (t) => {
  const edit = start(t);
  assert.ok(edit('/home/me/ai/skills/demo/SKILL.md', 's-1'));
  assert.ok(edit('/home/me/ai/skills/demo/SKILL.md', 's-2'));
});

test('lets other files through', { skip }, (t) => {
  const edit = start(t);
  for (const path of ['/home/me/project/src/main.py', '/home/me/ai/README.md', '/home/me/demo.code-workspace', undefined]) {
    assert.equal(edit(path), null, path);
  }
});
