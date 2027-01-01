#!/usr/bin/env node
// Stop hook that sends a reply back once when it mentions another agent session without naming it.
// The rule it enforces is "Session References" in AGENTS.md.
import { readFileSync, realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

const UUID = /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/gi;
// "the other session", "the migration session", "another session". Plurals, "this session" and
// "that session" are left alone: they name a group, the speaker, or a session just named.
const VAGUE = /(?<!\b(?:every|any|no|each) )\b(?:the|another|other) (?:([\w-]+) )?(?:([\w-]+) )?session\b(?![-_/]\w)(?: ([a-z]+))?/gi;
// A name or reference right after the description, as in `the Copilot session "checkout smoke test"`.
const NAMED_AFTER = /^[^\n.;]{0,25}?["“`(*]/;
// Words before "session" that do not point at another agent session.
const NOT_ANOTHER = new Set(`current same whole entire new first last next previous earlier original own main
  each every single live real long background parent child agent user shell terminal powershell bash browser
  chrome login auth authenticated http ssh tmux database sql debug debugger training planning working test
  eval acp mcp web desktop interactive headless the a an`.split(/\s+/));
// Words after "session" that make it part of another noun, as in "the session note".
const COMPOUND = new Set(`note notes summary summaries id ids name names list limit limits log logs file files
  history transcript transcripts reference references rule hook hooks token tokens template start cookie state
  storage key title folder cleanup count picker data`.split(/\s+/));
const SHORT_ID = /\b(?:sessions?|claude attach|--resume)[ :(`*"]+([0-9a-f]{8})\b(?!-)/gi;

// Quoted text, code blocks and link targets repeat someone else's words, so they are not checked.
const prose = (text) =>
  text
    .replace(/^(`{3,}|~{3,})[^\n]*\n[\s\S]*?^\1[^\n]*$/gm, "")
    .replace(/^[ \t]*>.*$/gm, "")
    .replace(/\]\([^)\s]*\)/g, "]")
    .replace(/"[^"\n]*"|“[^”\n]*”/g, '""');

export function findProblems(text) {
  const body = prose(text);
  const problems = [];
  // One full reference in the reply already says which session is meant.
  const named = new Set((text.match(UUID) ?? []).map((id) => id.toLowerCase())).size;
  if (named !== 1) {
    for (const { 0: match, 1: first, 2: second, 3: after, index } of body.matchAll(VAGUE)) {
      const phrase = match.replace(/(session)\b.*$/i, "$1");
      const words = [first, second].filter(Boolean).map((w) => w.toLowerCase());
      const bare = words.length === 0 && /^the/i.test(match);
      if (bare || words.some((w) => NOT_ANOTHER.has(w)) || COMPOUND.has(after?.toLowerCase())) continue;
      if (NAMED_AFTER.test(body.slice(index + phrase.length))) continue;
      problems.push(phrase);
    }
  }
  for (const [, id] of body.matchAll(SHORT_ID)) if (/\d/.test(id) && /[a-f]/i.test(id)) problems.push(id);
  return [...new Set(problems)];
}

const textOf = (content) =>
  typeof content === "string"
    ? content
    : (content ?? []).filter((part) => part?.type === "text").map((part) => part.text).join("\n");

// Copilot CLI passes only a transcript path. Claude Code passes the reply itself.
function lastReply(input) {
  if (typeof input.last_assistant_message === "string") return input.last_assistant_message;
  const path = input.transcript_path ?? input.transcriptPath;
  if (!path) return "";
  for (const line of readFileSync(path, "utf8").split("\n").reverse()) {
    if (!line.includes("assistant")) continue;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      continue;
    }
    const text =
      event.type === "assistant.message" ? textOf(event.data?.content)
      : event.type === "assistant" ? textOf(event.message?.content)
      : "";
    if (text) return text;
  }
  return "";
}

export function decide(input) {
  // Set when a stop hook already sent this turn back, so a reply is returned once at most.
  if (input.stop_hook_active || input.stopHookActive) return null;
  const problems = findProblems(lastReply(input));
  if (problems.length === 0) return null;
  const quoted = problems.slice(0, 5).map((p) => `"${p}"`).join(", ");
  return {
    decision: "block",
    reason:
      `Your reply mentions another agent session without naming it: ${quoted}. Send the whole reply again with ` +
      "the first mention of each session written as `<harness> session <name> (<full ID>)` and later ones by name. " +
      "Look up what you don't have, and write `unknown` for what you can't find. In a command, use the name or the " +
      "full ID. Leave a phrase as it is when it doesn't mean another agent session. Don't mention this check.",
  };
}

// A broken check must never keep a session from stopping, so every failure lets the reply through.
if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  try {
    const result = decide(JSON.parse(readFileSync(0, "utf8")));
    if (result) process.stdout.write(JSON.stringify(result));
  } catch (error) {
    process.stderr.write(`session-names: ${error.message}\n`);
  }
}
