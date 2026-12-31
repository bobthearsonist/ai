import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { cpSync, mkdtempSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const GUARD = fileURLToPath(new URL("../.rulesync/hooks/permission-guard.mjs", import.meta.url));

function run(payload, guard = GUARD) {
  const { stdout, status, stderr } = spawnSync(process.execPath, [guard], { input: JSON.stringify(payload), encoding: "utf8" });
  assert.equal(status, 0, stderr);
  return stdout ? JSON.parse(stdout) : null;
}
const copilot = (command) => run({ toolName: "bash", toolArgs: JSON.stringify({ command }), cwd: "/tmp" })?.permissionDecision ?? "none";
const goose = (command) => run({ event: "PreToolUse", tool_name: "shell", tool_input: { command }, working_dir: "/tmp" })?.decision ?? "none";
const opencode = (command) =>
  run({ hook_event_name: "PreToolUse", tool_name: "shell", tool_input: { command }, cwd: "/tmp" })?.hookSpecificOutput.permissionDecision ?? "none";
const read = (path) => run({ toolName: "view", toolArgs: { path }, cwd: "/tmp" })?.permissionDecision ?? "none";

for (const [command, expected] of [
  ["keeper export --format json", "deny"],
  ["/opt/homebrew/bin/keeper export x", "deny"],
  ['bash -c "keeper share-record abc"', "deny"],
  ["KEEPER_CONFIG_STORAGE=file keeper login", "deny"],
  ["security dump-keychain", "deny"],
  ["cat ~/.keeper/config.json", "deny"],
  ["keeper search foo", "ask"],
  ["shutdown -h now", "deny"],
  ["mkfs.ext4 /dev/sda1", "deny"],
  ["cd /tmp && dd if=/dev/zero of=x", "deny"],
  ["echo ok; FOO=1 shutdown now", "deny"],
  ['echo "$(cat .env)"', "deny"],
  ["if true; then reboot; fi", "deny"],
  ["cat server.pem", "deny"],
  ["sudo ls", "ask"],
  ["sudo", "ask"],
  ["kubectl delete pod x", "ask"],
  ["docker compose down -v", "ask"],
  ["git status", "none"],
  ["git add . && git commit -m 'shut down; reboot later'", "none"],
  ["ddgr search", "none"],
  ["cat README.md", "none"],
]) {
  test(`${expected}: ${command}`, () => assert.equal(copilot(command), expected));
}

// Goose ignores any deny that is not spelled "block".
test("goose and opencode: deny in their own format, ask left to their approval rules", () => {
  assert.equal(goose("cat server.pem"), "block");
  assert.equal(goose("sudo ls"), "none");
  assert.equal(opencode("cat server.pem"), "deny");
  assert.equal(opencode("sudo ls"), "none");
});

for (const [path, expected] of [
  [`${homedir()}/.keeper/config.json`, "deny"],
  ["~/.keeper/config.json", "deny"],
  ["/work/app/.env", "deny"],
  [".env.local", "deny"],
  ["/work/app/secrets/token.txt", "deny"],
  [`${homedir()}/.npmrc`, "ask"],
  ["/work/app/README.md", "none"],
  ["/work/app/environment.ts", "none"],
]) {
  test(`read ${expected}: ${path}`, () => assert.equal(read(path), expected));
}

// On other systems a backslash is an ordinary character in a file name.
const windowsOnly = { skip: process.platform !== "win32" };
for (const path of ["C:\\work\\app\\.env", "C:\\work\\app\\secrets\\token.txt", "c:/work/app/SECRETS/token.txt", "secrets\\token.txt"]) {
  test(`Windows read deny: ${path}`, windowsOnly, () => assert.equal(read(path), "deny"));
}
test("Windows: a command rule matches either slash", windowsOnly, () => {
  assert.equal(copilot("cat C:\\work\\secrets\\token.txt"), "deny");
  assert.equal(copilot("cat C:\\work\\README.md"), "none");
});

test("unreadable rules block the call", () => {
  const dir = mkdtempSync(join(tmpdir(), "guard-"));
  cpSync(GUARD, join(dir, "hooks/permission-guard.mjs"));
  writeFileSync(join(dir, "permissions.jsonc"), "{ broken");
  const out = run({ toolName: "bash", toolArgs: { command: "ls" } }, join(dir, "hooks/permission-guard.mjs"));
  assert.equal(out.permissionDecision, "deny");
});
