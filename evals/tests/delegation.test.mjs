import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { join, resolve } from 'node:path';
import { resolveConfig } from '@bobthearsonist/ai-evals/config';
import { validateSamples } from '@bobthearsonist/ai-evals/contract';
import { loadSuite } from '@bobthearsonist/ai-evals/suite';

const root = resolve(import.meta.dirname, '..');
const config = resolveConfig({ configPath: join(root, 'delegation', 'evals.json') });
const hasPython = spawnSync('python3', ['--version']).status === 0;

test('delegation cases load, grade their samples and include solo controls', { skip: !hasPython && 'python3 builds the fixtures' }, () => {
  const built = spawnSync('python3', [join(root, 'delegation', 'fixtures.py'), '--if-missing'], { encoding: 'utf8' });
  assert.equal(built.status, 0, built.stderr);
  const cases = loadSuite(join(config.casesDir, 'delegation'));
  assert.deepEqual(validateSamples(cases), []);
  assert.ok(cases.filter((c) => c.shouldTrigger).length >= 5);
  assert.ok(cases.filter((c) => !c.shouldTrigger).length >= 5);
  for (const c of cases) {
    assert.equal(c.fixtures, true, c.id);
    assert.ok(c.checks.every((check) => check.type === 'subagent_count'), c.id);
    assert.doesNotMatch(c.prompt, /\b(sub-?agents?|teams?|parallel|delegat\w*|separately|independent\w*)\b/i, `${c.id} hints at the answer`);
  }
});

test('the delegation suite stays out of run-all', () => {
  assert.equal(resolveConfig({ configPath: join(root, 'evals.json') }).suites.delegation, undefined);
  assert.deepEqual(config.suites.delegation.subagents, { windowSeconds: 200, settleSeconds: 20 });
});
