// Run: node --test scripts/session-names.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { findProblems } from '../plugins/session-names/hooks/session-names.mjs';

const plugin = fileURLToPath(new URL('../plugins/session-names/', import.meta.url));
const ID = '5d2c7e14-90ab-4c3f-8e61-b7f2a4d91c08';
const OTHER = '8350b400-6d5d-4056-b466-21c9cfeb8b15';

const flagged = {
  "I'll pick this up when the migration session tells me.": ['the migration session'],
  'I told the usage-gate session.': ['the usage-gate session'],
  'The other session owns it, and another session asked.': ['The other session', 'another session'],
  "It's in the other session's branch.": ['the other session'],
  'The second wave is in session `5d2c7e14`.': ['5d2c7e14'],
  'Run `claude attach 5d2c7e14` to answer.': ['5d2c7e14'],
  [`Claude Code session one (${ID}) and Copilot CLI session two (${OTHER}) differ; the other session is ahead.`]: ['the other session'],
};
const allowed = [
  `Waiting for Claude Code session catalogue move (${ID}). The other session has my notes.`,
  'Claude Code session squad toolkit (unknown) has it, and that session is offline.',
  'Another session, `Claude Code session squad toolkit (unknown)`, has it.',
  'The Copilot session "checkout smoke test" has it.',
  'This session is done. The session stays open.',
  'I told the other sessions.',
  'Every other session can run.',
  'I wrote the session note and the whole session log.',
  'The browser session expired, so the auth session did too.',
  'You wrote "the migration session" earlier.',
  '> the migration session said so',
  '```\nthe migration session\n```',
  'Fixed in commit 1932f4c5 during this session.',
  'Run `claude attach "checkout smoke test"`.',
];

for (const [text, problems] of Object.entries(flagged)) {
  test(`flags: ${text}`, () => assert.deepEqual(findProblems(text), problems));
}
for (const text of allowed) test(`allows: ${text}`, () => assert.deepEqual(findProblems(text), []));

const VAGUE = 'Waiting for the migration session.';
function run(input) {
  const result = spawnSync('sh', [join(plugin, 'hooks/session-names.sh')], {
    input: typeof input === 'string' ? input : JSON.stringify(input), encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
  return result.stdout && JSON.parse(result.stdout);
}

test('sends a vague reply back with the phrase', () => {
  const reply = run({ last_assistant_message: VAGUE });
  assert.equal(reply.decision, 'block');
  assert.match(reply.reason, /"the migration session"/);
});

test('sends a turn back only once', () => {
  assert.equal(run({ last_assistant_message: VAGUE, stop_hook_active: true }), '');
});

test('reads the last reply from a Copilot transcript', () => {
  const dir = mkdtempSync(join(tmpdir(), 'session-names-'));
  try {
    const transcript = join(dir, 'events.jsonl');
    const write = (...replies) => writeFileSync(transcript, replies
      .map((content) => JSON.stringify({ type: 'assistant.message', data: { content } })).join('\n'));
    write('All done.', VAGUE);
    assert.equal(run({ transcript_path: transcript }).decision, 'block');
    write(VAGUE, 'All done.');
    assert.equal(run({ transcript_path: transcript }), '');
  } finally {
    rmSync(dir, { recursive: true });
  }
});

test('lets the reply through when the input is unusable', () => {
  assert.equal(run('not json'), '');
  assert.equal(run({ transcript_path: '/does/not/exist' }), '');
});

test('hooks.json matches its source', () => {
  const source = readFileSync(join(plugin, '.rulesync/hooks.jsonc'), 'utf8');
  const [{ hooks: [built] }] = JSON.parse(readFileSync(join(plugin, 'hooks/hooks.json'), 'utf8')).hooks.Stop;
  assert.ok(source.includes(JSON.stringify(built.command)), 'run scripts/plugin-hooks.sh');
});
