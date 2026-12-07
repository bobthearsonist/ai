---
name: agent-communication
description: >-
  Mark agent-written PR, issue and work-item comments, Teams and Slack messages,
  channel posts and email. Use when drafting, sending, replying or editing as
  the user, or when linking commits in hosted source-control comments.
---

# Agent Communication

- Start drafts and final messages written or reworded by the agent for the
  user's account with exactly one `🤖 Agent: `. Send only with permission.
  Assume the user's account if unclear. Skip the prefix for bot/app/service
  identities, verbatim user text, or wording the user will post themselves.
  Keep or restore it on agent edits.
- When asked for just the draft, return only the body.
- Put it before any heading, mention, quote or link. In HTML, put it inside
  the first element (`<p>🤖 Agent: ...</p>`). Prefix the email body, not an
  existing or user-written subject.

## Hosted source-control comments

Check the final comment, reply or edit, not an older example. Explicitly link
each commit to its own repository's web commit page (including forks), with
the full object ID in the URL; short labels are fine. If any permalink can't
be verified, leave a draft instead of guessing or sending.

Use [`scripts/hosted_comment.py`](scripts/hosted_comment.py) for supported
GitHub and Azure DevOps comments. Pass a UTF-8 body file; write commit mentions
as `{{commit:SHORT_SHA}}` and give each verified web permalink with
`--commit-url`. Preview first (the default); add `--publish` only when the
user has authorized that write. The publisher checks the final body, fixes
legacy `Agent:` prefixes and sends the formatted JSON without shell
interpolation. Run it with `--help` for supported targets and edit/reply flags.
For an unsupported publish target, leave the formatted draft; don't fall back
to a raw CLI or API write.

## Encoding

For JSON sent by a Windows CLI, escape the emoji as `\ud83e\udd16`. Read back
the first post through a new route to check it survived.
