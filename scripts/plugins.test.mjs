// Run: node --test scripts/plugins.test.mjs
// Runs plugins.sh and doctor.sh in a throwaway repository and HOME, with stub claude and
// copilot commands, so no real client changes. Needs bash and mikefarah yq v4 on PATH.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
  chmodSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const scripts = fileURLToPath(new URL('.', import.meta.url));
const skip = process.platform === 'win32' ? 'stub commands need a POSIX PATH'
  : spawnSync('yq', ['--version']).status === 0 ? false : 'yq is not on PATH';

const wanted = { id: 'tool@market', scope: 'user', enabled: true };
const shadowed = {
  id: 'tool@synced', scope: 'synced', enabled: true, noteDetails: [{ type: 'synced-plugin-shadowed' }],
};
const direct = { name: 'tool', enabled: true, source: 'installed', marketplace: '' };

// Answers the list commands from JSON files and logs every other call.
const stub = `#!/usr/bin/env bash
me=$(basename "$0")
case "$*" in
  "plugin list --json") cat "$STUBS/$me-list.json" ;;
  "plugin marketplace list --json") echo '[{"name":"market"}]' ;;
  *) echo "$me $*" >> "$STUBS/calls" ;;
esac
`;

function run({
  claude = [wanted], copilot = [], enabledPlugins = {}, mode = 'published', settings = true, claudeSettings,
}) {
  const root = mkdtempSync(join(tmpdir(), 'plugins-test-'));
  try {
    const home = join(root, 'home');
    for (const dir of ['scripts', 'bin', 'home/.copilot', 'home/.claude', 'tool/.claude-plugin']) {
      mkdirSync(join(root, dir), { recursive: true });
    }
    for (const name of ['plugins.sh', 'doctor.sh']) cpSync(join(scripts, name), join(root, 'scripts', name));
    for (const name of ['claude', 'copilot']) {
      writeFileSync(join(root, 'bin', name), stub);
      chmodSync(join(root, 'bin', name), 0o755);
    }
    writeFileSync(join(root, 'claude-list.json'), JSON.stringify(claude));
    writeFileSync(join(root, 'copilot-list.json'), typeof copilot === 'string' ? copilot : JSON.stringify(copilot));
    if (settings) writeFileSync(join(home, '.copilot', 'settings.json'), JSON.stringify({ enabledPlugins }));
    if (claudeSettings) {
      const file = join(home, '.claude', 'settings.json');
      const shared = join(root, 'shared.json');
      writeFileSync(claudeSettings === 'link' ? shared : file, '{}');
      if (claudeSettings === 'link') symlinkSync(shared, file);
    }
    writeFileSync(join(root, 'tool', '.claude-plugin', 'plugin.json'), '{"name":"tool"}');
    writeFileSync(join(root, 'local.yaml'), [
      `dev_marketplace: { name: local, root: "${root}" }`,
      'plugins:',
      `  tool: { mode: ${mode}, path: tool, marketplace: market }`,
      '',
    ].join('\n'));
    const env = {
      ...process.env, HOME: home, STUBS: root, PATH: `${join(root, 'bin')}${delimiter}${process.env.PATH}`,
    };
    const exec = (name) => {
      const result = spawnSync('bash', [`scripts/${name}`], { cwd: root, encoding: 'utf8', env });
      return { status: result.status, output: `${result.stdout}${result.stderr}` };
    };
    const doctor = exec('doctor.sh');
    const plugins = exec('plugins.sh');
    const log = join(root, 'calls');
    return { doctor, plugins, calls: existsSync(log) ? readFileSync(log, 'utf8').trim().split('\n') : [] };
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
}

const inCopilot = { enabledPlugins: { 'tool@market': true } };

test('ignores a claude.ai copy that an installed plugin shadows', { skip }, () => {
  const { doctor, plugins, calls } = run({ claude: [wanted, shadowed], ...inCopilot });
  assert.match(doctor.output, /OK +Claude Code loads tool@market/);
  assert.equal(plugins.status, 0, plugins.output);
  assert.deepEqual(calls, []);
});

test('still reports a claude.ai copy that is really loaded', { skip }, () => {
  const { doctor } = run({ claude: [wanted, { ...shadowed, noteDetails: undefined }], ...inCopilot });
  assert.match(doctor.output, /FAIL Claude Code enables more than one copy of 'tool'.*turn the @synced copy off/);
});

test('still disables a second installed copy', { skip }, () => {
  const { doctor, calls } = run({ claude: [wanted, { ...wanted, id: 'tool@other' }], ...inCopilot });
  assert.match(doctor.output, /FAIL Claude Code enables more than one copy of 'tool'/);
  assert.deepEqual(calls, ['claude plugin disable tool@other --scope user']);
});

test('accepts a direct Copilot install as the published copy', { skip }, () => {
  const { doctor, plugins, calls } = run({ copilot: [direct] });
  assert.match(doctor.output, /OK +Copilot loads tool \(direct install\)/);
  assert.equal(plugins.status, 0, plugins.output);
  assert.deepEqual(calls, []);
});

test('reports a direct Copilot install next to a marketplace or dev copy', { skip }, () => {
  for (const setup of [inCopilot, { mode: 'dev', claude: [{ ...wanted, id: 'tool@local' }] }]) {
    const { doctor, plugins } = run({ copilot: [direct], ...setup });
    assert.match(doctor.output, /FAIL Copilot has a direct install of 'tool'/);
    assert.equal(plugins.status, 1, plugins.output);
    assert.match(plugins.output, /copilot plugin uninstall tool/);
  }
});

test('installs a missing Copilot copy, and ignores a disabled direct one', { skip }, () => {
  for (const copilot of [[], [{ ...direct, enabled: false }]]) {
    const { doctor, calls } = run({ copilot });
    assert.match(doctor.output, /WARN Copilot has no enabled copy of 'tool'/);
    assert.deepEqual(calls, ['copilot plugin install tool@market']);
  }
});

test('does not take a marketplace or built-in plugin for a direct install', { skip }, () => {
  for (const other of [{ ...direct, marketplace: 'market' }, { ...direct, source: 'builtin' }]) {
    const { doctor, plugins, calls } = run({ copilot: [other], ...inCopilot });
    assert.match(doctor.output, /OK +Copilot loads tool@market/);
    assert.equal(plugins.status, 0, plugins.output);
    assert.deepEqual(calls, []);
  }
});

test('carries on when the Copilot plugin list is unreadable', { skip }, () => {
  const { doctor, plugins } = run({ copilot: 'unknown option --json', ...inCopilot });
  assert.match(doctor.output, /WARN could not read 'copilot plugin list --json'/);
  assert.match(doctor.output, /OK +Copilot loads tool@market/);
  assert.equal(plugins.status, 0, plugins.output);
  assert.match(plugins.output, /direct installs are not detected/);
});

test('keeps a direct install and disables an unwanted marketplace copy', { skip }, () => {
  const { doctor, calls } = run({ copilot: [direct], enabledPlugins: { 'tool@other': true } });
  assert.match(doctor.output, /FAIL Copilot enables tool@other .*run \.\/scripts\/plugins\.sh/);
  assert.deepEqual(calls, ['copilot plugin disable tool@other']);
});

test('sees a direct install when Copilot has no settings file', { skip }, () => {
  const { doctor } = run({ copilot: [direct], settings: false });
  assert.match(doctor.output, /OK +Copilot loads tool \(direct install\)/);
});

test('warns while the Claude Code settings are a link', { skip }, () => {
  assert.match(run({ claudeSettings: 'link', ...inCopilot }).doctor.output, /WARN \S+\/\.claude\/settings\.json is a symlink/);
  const { output } = run({ claudeSettings: 'file', ...inCopilot }).doctor;
  assert.match(output, /OK +Claude Code settings are local to this machine/);
  assert.doesNotMatch(output, /is a symlink/);
});
