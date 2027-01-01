import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const script = join(import.meta.dirname, 'delegation-report.py');
let id = 0;
const user = (timestamp, content, extra = {}) => ({ type: 'user', uuid: `u${++id}`, timestamp, message: { content }, ...extra });
const tools = (...names) => ({ type: 'assistant', message: { content: names.map((name) => ({ type: 'tool_use', id: `t${++id}`, name })) } });
const reads = (n) => Array(n).fill('Read');

function run(t, sessions, ...args) {
  const projects = mkdtempSync(join(tmpdir(), 'delegation-report-'));
  t.after(() => rmSync(projects, { recursive: true, force: true }));
  for (const [path, entries] of Object.entries(sessions)) {
    mkdirSync(join(projects, path, '..'), { recursive: true });
    writeFileSync(join(projects, path), entries.map((e) => (typeof e === 'string' ? e : JSON.stringify(e))).join('\n'));
  }
  const result = spawnSync('python3', [script, '--projects', projects, '--long', '3', ...args], { encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  return result.stdout;
}

test('counts long turns that used agents, leaving out short and requested ones', (t) => {
  const out = run(t, { 'p/a.jsonl': [
    user('2026-01-01T10:00:00Z', 'audit it'), tools(...reads(3), 'Agent', 'Agent'),
    user('2026-01-01T11:00:00Z', 'fix it'), tools(...reads(3), 'Agent'),
    user('2026-01-01T12:00:00Z', 'build it'), tools(...reads(4)),
    user('2026-01-01T13:00:00Z', 'typo'), tools('Read'),
    user('2026-01-01T14:00:00Z', 'thread this out'), tools(...reads(3), 'Agent'),
  ] });
  assert.match(out, /1 sessions, 5 prompts/);
  assert.match(out, /asked for agents: +1\/5 \(20%\)/);
  assert.match(out, /using any agent: 2\/3 \(67%\)/);
  assert.match(out, /using several: +1\/3 \(33%\)/);
  assert.doesNotMatch(out, /thread this out/, 'prompts stay private by default');
});

test('ignores text the user did not type, subagent transcripts, repeated blocks and broken lines', (t) => {
  const work = tools(...reads(3));
  const out = run(t, {
    'p/a.jsonl': [
      user('2026-01-01T10:00:00Z', 'go'), work, work, '{broken',
      user('2026-01-01T10:01:00Z', 'Another Claude session sent a message: use a team'),
      user('2026-01-01T10:02:00Z', 'use agents', { isMeta: true }),
      user('2026-01-01T10:03:00Z', 'use agents', { promptSource: 'sdk' }),
      user('2026-01-01T10:04:00Z', [{ type: 'tool_result', content: 'use a team' }]),
    ],
    'p/a/subagents/b.jsonl': [user('2026-01-01T10:00:00Z', 'use a team'), tools('Agent')],
  }, '--long', '4');
  assert.match(out, /1 sessions, 1 prompts/);
  assert.match(out, /using any agent: 0\/0/);
});

test('counts a prompt copied into a fork once', (t) => {
  const first = user('2026-01-01T10:00:00Z', 'go');
  const out = run(t, { 'p/a.jsonl': [first, tools(...reads(3))], 'p/b.jsonl': [first, tools(...reads(3), 'Agent')] });
  assert.match(out, /1 prompts/);
  assert.match(out, /using any agent: 1\/1/);
});

test('splits by when the session started, not when the prompt was sent', (t) => {
  const long = () => tools(...reads(3), 'Agent');
  const out = run(t, {
    'p/old.jsonl': [user('2026-01-01T10:00:00Z', 'a'), tools(...reads(3)), user('2026-01-03T10:00:00Z', 'b'), long()],
    'p/new.jsonl': [user('2026-01-03T11:00:00Z', 'c'), tools(...reads(3))],
  }, '--split', '2026-01-02T00:00Z');
  const [before, spanning, after] = out.split(/^(?=\S)/m);
  assert.match(before, /^Before[^]*any agent: 0\/1/);
  assert.match(spanning, /^Older[^]*any agent: 1\/1/);
  assert.match(after, /^Sessions started after[^]*any agent: 0\/1/);
});

test('filters by time and session, and shows requests only on demand', (t) => {
  const sessions = {
    'p/a.jsonl': [user('2026-01-01T10:00:00Z', 'use a team'), user('2026-01-05T10:00:00Z', 'fan out on this')],
    'p/b.jsonl': [user('2026-01-05T11:00:00Z', 'in parallel please')],
  };
  const out = run(t, sessions, '--since', '2026-01-04T00:00Z', '--exclude', 'b', '--show-requests');
  assert.match(out, /1 sessions, 1 prompts/);
  assert.match(out, /2026-01-05 10:00Z a fan out on this/);
  assert.doesNotMatch(out, /use a team|in parallel/);
});
