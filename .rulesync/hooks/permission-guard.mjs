#!/usr/bin/env node
// PreToolUse hook that applies ../permissions.jsonc in clients whose settings cannot hold command
// rules. It only tightens: deny and ask are returned, everything else is left to the client.
//
// This matches command text. It is a guard against mistakes, not a sandbox: a script that builds a
// command or path at run time gets past it.
import { readFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const RULES = fileURLToPath(new URL("../permissions.jsonc", import.meta.url));
const SHELL_TOOLS = /^(bash|shell|powershell|execute_command|run_commands|developer__shell)$/i;
const RANK = { allow: 0, ask: 1, deny: 2 };
// Rules are written with "/". Windows paths use "\" and ignore case.
const WINDOWS = process.platform === "win32";
const slashes = (s) => (WINDOWS ? s.replaceAll("\\", "/") : s);

export function parseJsonc(text) {
  const token = /"(?:\\.|[^"\\])*"|\/\/[^\n]*|\/\*[\s\S]*?\*\//g;
  const bare = text.replace(token, (m) => (m[0] === '"' ? m : ""));
  return JSON.parse(bare.replace(/"(?:\\.|[^"\\])*"|,(?=\s*[}\]])/g, (m) => (m === "," ? "" : m)));
}

const escape = (s) => s.replace(/[.+?^${}()|[\]\\]/g, "\\$&");

// `*` matches anything, and a trailing " *" is optional, so "sudo *" also covers a bare "sudo".
export function commandPattern(glob) {
  const optionalArgs = glob.endsWith(" *");
  const body = (optionalArgs ? glob.slice(0, -2) : glob).split("*").map(escape).join("[\\s\\S]*");
  return new RegExp(`^${body}${optionalArgs ? "(?:\\s[\\s\\S]*)?" : ""}$`);
}

export function pathPattern(glob) {
  const full = glob.replace(/^~(?=\/)/, slashes(homedir()));
  const body = full
    .split(/(\*\*\/|\*\*|\*)/)
    .map((part) => ({ "**/": "(?:.*/)?", "**": ".*", "*": "[^/]*" })[part] ?? escape(part))
    .join("");
  return new RegExp(`^${body}$`, WINDOWS ? "i" : "");
}

// Splits on unquoted ; & | newline and on the edges of $(...), (...) and backticks, so each command
// in a chain is checked. Double quotes do not hide a substitution, matching the shell.
export function splitCommands(command) {
  const parts = [];
  let current = "";
  let quote = "";
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    if (c === "\\" && quote !== "'") {
      current += c + (command[++i] ?? "");
    } else if (quote === "'") {
      if (c === "'") quote = "";
      current += c;
    } else if (c === "`" || (c === "$" && command[i + 1] === "(")) {
      parts.push(current);
      current = "";
      if (c === "$") i++;
    } else if (quote === '"') {
      if (c === '"') quote = "";
      current += c;
    } else if (c === "'" || c === '"') {
      quote = c;
      current += c;
    } else if (";&|\n()".includes(c)) {
      parts.push(current);
      current = "";
    } else {
      current += c;
    }
  }
  parts.push(current);
  return parts
    .map((p) => p.trim().replace(/^(?:(?:[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|\S*)|do|then|else|if|while|!|\{)\s+)+/, ""))
    .filter(Boolean);
}

export function evaluate(rules, { tool, command, paths }) {
  let hit = { action: "allow" };
  const consider = (action, pattern) => {
    if (RANK[action] > RANK[hit.action]) hit = { action, pattern };
  };
  if (command && SHELL_TOOLS.test(tool)) {
    // The whole text is checked too, for patterns that start with *.
    const candidates = [command.trim(), ...splitCommands(command)].flatMap((c) => [c, slashes(c)]);
    for (const [glob, action] of Object.entries(rules.bash ?? {})) {
      if (action === "allow") continue;
      const re = commandPattern(glob);
      if (candidates.some((c) => re.test(c))) consider(action, glob);
    }
  }
  for (const [glob, action] of Object.entries(rules.read ?? {})) {
    if (action === "allow") continue;
    const re = pathPattern(glob);
    if (paths.some((p) => re.test(p))) consider(action, glob);
  }
  return hit;
}

// Payloads: Copilot is camelCase, Goose names the event `event`, OpenCode gets the Claude Code shape.
export function normalize(payload) {
  let args = payload.tool_input ?? payload.toolArgs ?? {};
  if (typeof args === "string") {
    try {
      args = JSON.parse(args);
    } catch {
      args = { command: args };
    }
  }
  const cwd = payload.cwd ?? payload.working_dir ?? process.cwd();
  const paths = [args.path, args.file_path, args.filePath]
    .filter((p) => typeof p === "string" && p)
    .map((p) => p.replace(/^~(?=\/|$)/, homedir()))
    .map((p) => (isAbsolute(p) ? resolve(p) : join(cwd, p)))
    .flatMap((p) => {
      try {
        return [p, realpathSync(p)];
      } catch {
        return [p];
      }
    })
    .map(slashes);
  return {
    tool: String(payload.tool_name ?? payload.toolName ?? ""),
    command: typeof args.command === "string" ? args.command : "",
    paths,
    client: "toolName" in payload ? "copilot" : "event" in payload ? "goose" : "claude",
  };
}

export function respond({ action, pattern }, client) {
  if (action === "allow") return null;
  // Only Copilot can ask from a hook. The others keep an ask for their own approval rules.
  if (action === "ask" && client !== "copilot") return null;
  const reason = `${action === "deny" ? "Blocked" : "Needs approval"} by "${pattern}" in ~/ai/.rulesync/permissions.jsonc. Do not work around it; ask the user.`;
  if (client === "goose") return { decision: "block", reason };
  const decision = { permissionDecision: action, permissionDecisionReason: reason };
  return client === "copilot" ? decision : { hookSpecificOutput: { hookEventName: "PreToolUse", ...decision } };
}

function main() {
  const payload = JSON.parse(readFileSync(0, "utf8"));
  const call = normalize(payload);
  let result;
  try {
    result = evaluate(parseJsonc(readFileSync(RULES, "utf8")).permission, call);
  } catch (error) {
    // Unreadable rules block rather than silently disabling every deny.
    result = { action: "deny", pattern: `unreadable rules: ${error.message}` };
  }
  const output = respond(result, call.client);
  if (output) process.stdout.write(JSON.stringify(output));
}

if (process.argv[1] && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) main();
