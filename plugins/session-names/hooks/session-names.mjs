#!/usr/bin/env node
// Stop hook that sends a reply back once when it mentions another agent session without naming it.
// The rule it enforces is "Session References" in AGENTS.md.
import { readFileSync, realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

const words = (list) => new Set(list.trim().split(/\s+/));

// A phrase is a determiner, up to four describing words and "session", as in "the migration session".
const DETERMINERS = words(`the another other my your different separate second`);
// A word that cannot be part of the description, so the phrase did not start before it.
const BREAKS = words(`a an and any as at be but by can did do does each every for from had has have if in into is it
  its no not of on or so than that then these this those to via was were when where which while with`);
// These say which part of a session, or which of the speaker's own, so they name no other session.
const OWN = words(`current same whole entire first last next own real single long main`);
// "The other session" is clear once the reply has named exactly one.
const POINTS_BACK = words(`other new`);
// Sessions that are not agent sessions.
const NOT_AGENT = words(`user shell terminal powershell bash browser chrome login signin auth authenticated oauth sso
  saml http https ssh rdp tmux websocket signalr grpc tcp redis express cookie database db sql sqlalchemy orm
  debug debugger debugging test eval acp mcp web server client app training planning working brainstorming workshop
  demo review meeting breakout pairing refinement kickoff onboarding interview`);
// Nouns that make "session" part of another name, as in "the Copilot session note". Words that are
// also verbs, such as "logs" and "files", are left out: "the migration session logs every step".
const COMPOUND = words(`note notes summary summaries id ids list limit log file history transcript transcripts
  reference references rule hook token tokens template cookie state storage key title folder cleanup count picker
  data tab tabs scratch`);
// "Start another session" asks for a new one, so there is nothing to name.
const STARTS_ONE = /\b(?:start|open|launch|spawn|create|begin|need|want|use)(?:s|ed|ing)?(?: up)? (?:a |an )?$/i;
// A name right after the phrase, as in `the Copilot session "checkout smoke test"`.
const NAMED_AFTER = /^(?:,|:| called| named| titled)? ?\(?["“`]/;

const HEX = "([0-9a-f]{8})\\b(?!-)";
const UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
const REFERENCE = new RegExp(`\\bsession [^()\\n]{1,100} \\(\`?(${UUID})\`?\\)`, "gi");
const SHORT_IDS = [
  new RegExp(`(?:\\bclaude attach|--resume)[ =]["'\`]?${HEX}`, "gi"),
  new RegExp(`(?<!\\b(?:this|last|current|same) )\\bsessions? (?:ID:? )?[("'\`]*${HEX}`, "gi"),
  new RegExp(`\\bsession [^()\\n.]{2,100} \\(\`?${HEX}\`?\\)`, "gi"),
];

// Quoted text, code blocks and link targets repeat someone else's words, so they are not checked.
const prose = (text) =>
  text
    .replace(/^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?^[ \t]*\1[^\n]*$/gm, "")
    .replace(/^[ \t]*>.*$/gm, "")
    .replace(/\]\([^)\s]*\)/g, "]")
    .replace(/"[^"\n]*"|“[^”\n]*”/g, '""')
    .replace(/\*\*|__/g, "")
    .replace(/([^\n])\n[ \t]*(?=[a-z])/g, "$1 ");

// Returns where the phrase that ends at `end` starts, with its describing words, or null.
function phraseBefore(body, end) {
  const before = body.slice(Math.max(0, end - 100), end);
  const tail = before.match(/(?:[\w.'’-]+ ){1,6}$/)?.[0].trimEnd().split(" ") ?? [];
  const described = [];
  while (tail.length > 0 && described.length <= 4) {
    const word = tail.pop();
    const lower = word.toLowerCase();
    if (BREAKS.has(lower) || /^\d+$|[.'’]$/.test(word)) return null;
    described.unshift(word);
    if (!DETERMINERS.has(lower)) continue;
    if (/^(?:every|each|any|no|all)$/i.test(tail.at(-1) ?? "")) return null;
    // "the other session" and "your second session" start one word earlier.
    if (tail.length > 0 && DETERMINERS.has(tail.at(-1).toLowerCase())) described.unshift(tail.pop());
    const start = end - described.join(" ").length - 1;
    return { start, described: described.map((w) => w.toLowerCase()) };
  }
  return null;
}

export function findProblems(text) {
  const body = prose(text);
  const references = [...body.matchAll(REFERENCE)];
  const problems = [];
  for (const { index, 0: session } of body.matchAll(/\bsession\b(?![-_/]\w)/gi)) {
    const phrase = phraseBefore(body, index);
    if (!phrase) continue;
    const end = index + session.length;
    const after = body.slice(end);
    const { start, described } = phrase;
    const details = described.filter((w) => w !== "the" && w !== "my" && w !== "your");
    if (details.length === 0 || details.some((w) => OWN.has(w) || NOT_AGENT.has(w))) continue;
    if (COMPOUND.has(after.match(/^ ([a-z]+)/i)?.[1].toLowerCase()) || NAMED_AFTER.test(after)) continue;
    if (details[0] !== "other" && described[0] !== "the" && STARTS_ONE.test(body.slice(0, start))) continue;
    const named = new Set(references.filter((r) => r.index < start).map((r) => r[1].toLowerCase()));
    if (details.length === 1 && POINTS_BACK.has(details[0]) && named.size === 1) continue;
    problems.push(body.slice(start, end));
  }
  for (const pattern of SHORT_IDS) {
    for (const [, id] of body.matchAll(pattern)) if (/\d/.test(id) && /[a-f]/i.test(id)) problems.push(id);
  }
  return [...new Set(problems)];
}

// Claude Code passes the reply itself. Copilot CLI passes only a transcript, which also holds earlier
// turns and the messages of subagents.
function lastReply(input) {
  if (typeof input.last_assistant_message === "string") return input.last_assistant_message;
  const path = input.transcript_path ?? input.transcriptPath;
  if (!path) return "";
  for (const line of readFileSync(path, "utf8").split("\n").reverse()) {
    if (!/"(?:assistant|user)\.message"/.test(line)) continue;
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      continue;
    }
    if (event.agentId || event.data?.agentId || event.data?.parentToolCallId) continue;
    if (event.type === "user.message") return "";
    if (event.type === "assistant.message" && event.data?.content) return String(event.data.content);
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
