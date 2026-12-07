---
name: agent-communication
description: >-
  Mark agent-written PR, issue and work-item comments, Teams and Slack messages,
  channel posts and email. Use when drafting, sending, replying or editing as
  the user, or when linking commits in hosted source-control comments.
---

# Agent Communication

- With the user's go-ahead, start agent-written or reworded content sent from
  their account with exactly one `🤖 Agent: `. Assume the user's account if
  unclear. Skip it for bot/app/service identities, verbatim user text, or
  wording the user will post themselves. Keep or restore it on agent edits.
- Put it before any heading, mention, quote or link. In HTML, put it inside
  the first element (`<p>🤖 Agent: ...</p>`). Prefix the email body, not an
  existing or user-written subject.

## Hosted source-control comments

Check the final comment, reply or edit, not an older example. Explicitly link
each commit to its own repository's web commit page (including forks), with
the full object ID in the URL; short labels are fine. If any permalink can't
be verified, leave a draft instead of guessing or sending.

## Encoding

For JSON sent by a Windows CLI, escape the emoji as `\ud83e\udd16`. Read back
the first post through a new route to check it survived.
