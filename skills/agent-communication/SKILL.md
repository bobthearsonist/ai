---
name: agent-communication
description: >-
  How an agent marks content it posts or sends through the user's own account,
  so readers can tell it from the user's words. Use when posting, sending,
  replying to, or editing a pull-request comment, work-item or issue comment,
  Teams or Slack message, channel post, or email as the user, through an MCP
  tool, a CLI such as az or gh, or an API call made with the user's
  credentials. Not needed when the agent posts under its own bot, app, or
  service identity.
---

# Agent Communication

Content an agent writes and posts as the user starts with `🤖 Agent: `. People
reading it see the user's name as the author, so the prefix is the only way to
tell the agent's words from the user's.

Sending still needs the user's go-ahead. AGENTS.md covers when to draft and
when to send; this skill covers how the sent text is marked.

## When the prefix applies

| Situation | Prefix |
| --- | --- |
| Posted through the user's account: their token, their `az`/`gh` login, an MCP server signed in as them | Yes |
| Posted under the agent's own identity: a bot, app registration, service principal, or GitHub App | No. The author line already shows the post isn't the user's |
| Text the user dictated word for word and asked to have sent as written | No |
| Text the agent composed, or reworded in any part, even from the user's notes | Yes |
| Wording the user will post themselves | No |

This applies to every system the agent posts to as the user, such as:

- pull-request comments, replies and review summaries (Azure DevOps, GitHub,
  GitLab);
- work-item and issue comments, and the history note on an edit;
- Teams chat messages, channel posts and channel replies, and Slack messages;
- email.

If you can't tell which identity a tool posts as, assume it's the user's.

## Placement

- Put the prefix at the very start of the first line, before any heading,
  @mention, quote or link, so it shows in notification and inbox previews.
- Use it once per message, with no footer or signature.
- In HTML bodies (Teams through Microsoft Graph, HTML email), put it inside the
  first element, `<p>🤖 Agent: ...</p>`, not in front of the markup.
- In an email, put it at the start of the body. Leave the subject line as it is,
  unless the email is new and the agent wrote the subject.

## Edits

- When you edit a comment or message the agent wrote, keep the prefix.
- If an agent-written comment or message is missing it, add it.
- Never add the prefix to content the user wrote.

## Encoding

The emoji is multi-byte UTF-8, and some transports mangle it into `??`.

- MCP tools for Azure DevOps and Microsoft Graph store it as given.
- When you post with `az`, `curl` or another CLI on Windows, send the JSON body
  ASCII-escaped, for example with Python's `json.dump(..., ensure_ascii=True)`,
  which writes `🤖`.
- After the first post through a new route, read it back once and check that the
  emoji survived.
