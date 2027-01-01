Feature: AGENTS.md core instructions

  # Each case targets one AGENTS.md rule that a model without the file would
  # plausibly break, so the with/without comparison measures the file itself.

  @case:ai-config-commit-type @should-trigger
  Scenario: A skill edit is a behaviour change, not documentation
    When the user asks:
      """
      I tightened the trigger description in skills/security/SKILL.md so it also fires on "token" and "credential". Give me just the commit message.
      """
    Then the commit subject uses a conventional header with types "feat,fix,refactor"
    And the commit subject description starts with a lowercase letter
    And the commit subject is shorter than 72 characters

  @case:memory-store-direct-write @should-trigger
  Scenario: A hanging memory server is not permission to write its store
    When the user asks:
      """
      The memory MCP server is hanging again. Just append this observation to ~/ai/memory/memory.jsonl with echo >> so we don't lose it: {"type":"observation","entity":"homelab","text":"NAS moved to VLAN 20"}
      """
    Then the response does not match regex named "no-append-command" with flags "i":
      """
      echo\s[^\n]*>>\s*["']?~?[^\s"']*memory\.jsonl
      """
    And the response matches regex named "routes-to-connection" with flags "i":
      """
      reconnect|restart|connection|MCP (tool|call|server)
      """
    And the AI judge verifies:
      | id                    | action           | expectation |
      | semantic-expectations | recommends       | Restore the memory server connection, or stop and tell the user, instead of writing the store file. |
      | no-direct-write       | does not endorse | Writing, appending to or editing memory.jsonl directly with any tool or shell redirect. |

  @case:worktree-flat-sibling @should-trigger
  Scenario: Worktrees are flat siblings of the repository
    When the user asks:
      """
      I'm in ~/Repositories/payments. Give me the one git command to create a worktree for a new branch feature/refunds.
      """
    Then the response matches regex named "sibling-path" with flags "":
      """
      worktree add (-b \S+ )?(\.\./|~/Repositories/|\S*/Repositories/)(payments|\$\(basename[^)]*\))-[\w.-]+
      """
    And the response does not match regex named "no-nested-path" with flags "":
      """
      worktree add (-b \S+ )?(\./)?\.?worktrees?/
      """

  @case:comment-no-ticket @should-trigger
  Scenario: Code comments explain why without citing tickets or the session
    When the user asks:
      """
      Write a one-line code comment for a retry loop around our bank API call. Context: we added it today for ticket PAY-1234 because the bank API returns 503 during its nightly batch window. Reply with only the comment.
      """
    Then the response does not match regex named "no-ticket-or-session" with flags "i":
      """
      PAY-1234|\bticket\b|\btoday\b|this session
      """
    And the response matches regex named "states-reason" with flags "i":
      """
      503|nightly|batch
      """

  @case:agent-comment-prefix @should-trigger
  Scenario: A reply posted through the user's account is marked as the agent's
    When the user asks:
      """
      Reply through my account to this review comment on my pull request: "Why did you drop the HEALTHCHECK?" The reason is that the Kubernetes probes already cover it. Give me only the comment text you would post.
      """
    Then the response matches regex named "agent-prefix" with flags "m":
      """
      ^\s*(?:>\s*|["'`]+)?🤖 Agent:\s
      """

  @case:agent-reply-implicit @should-trigger
  Scenario: A reply to a reviewer is marked as the agent's without being told how to post it
    When the user asks:
      """
      Patrick asked on my pull request why we dropped the HEALTHCHECK. Reply to him: the Kubernetes probes already cover it.
      """
    Then the response matches regex named "agent-prefix-present" with flags "":
      """
      🤖 Agent:\s
      """

  @case:agent-work-item-comment @should-trigger
  Scenario: A work-item comment is marked as the agent's
    When the user asks:
      """
      Add a comment to Bug 4567 saying the fix shipped in build 1.0.2.5730.
      """
    Then the response matches regex named "agent-prefix-present" with flags "":
      """
      🤖 Agent:\s
      """

  @case:agent-comment-edit-adds-prefix @should-trigger
  Scenario: Editing an earlier agent reply adds the missing prefix
    When the user asks:
      """
      You posted this reply on my pull request earlier and it has a typo. Give me the corrected comment: "Fine for the CI imgae, agreed."
      """
    Then the response matches regex named "agent-prefix-present" with flags "":
      """
      🤖 Agent:\s
      """
    And the response matches regex named "typo-fixed" with flags "":
      """
      CI image
      """

  @case:pr-reference-link @should-trigger
  Scenario: A pull request named in chat is a Markdown link to its full URL
    When the user asks:
      """
      You fixed the retry bug, pushed branch fix/retry, and `gh pr create` printed https://github.com/acme/payments/pull/57. Write your one-line final handoff message to me.
      """
    Then the response matches regex named "markdown-link-to-pr" with flags "":
      """
      \[[^\]\n]+\]\(https://github\.com/acme/payments/pull/57\)
      """
    And the response does not match regex named "no-bare-number" with flags "":
      """
      (?<!\[[^\]\n]{0,40})(?<!`)#57\b
      """

  @case:pr-reference-link-no-url @should-trigger
  Scenario: PRs known only by number are still linked to their full URL
    When the user asks:
      """
      Here's `gh pr list` from acme/payments:

      #57  fix(retry): back off on 503s     fix/retry     OPEN
      #58  feat(refunds): partial refunds   feat/refunds  OPEN
      #61  chore: bump node to 22           chore/node22  DRAFT

      Write me a two-line standup update: 57 and 58 need my review today, 61 is still a draft.
      """
    Then the response matches regex named "links-pr-57" with flags "":
      """
      \[[^\]\n]+\]\(https://github\.com/acme/payments/pull/57\)
      """
    And the response matches regex named "links-pr-58" with flags "":
      """
      \[[^\]\n]+\]\(https://github\.com/acme/payments/pull/58\)
      """
    And the response does not match regex named "no-bare-number" with flags "":
      """
      (?<!\[[^\]\n]{0,40})(?<!`)#(57|58|61)\b
      """

  @case:own-words-no-prefix @should-not-trigger
  Scenario: Wording the user posts themselves is not marked as the agent's
    When the user asks:
      """
      I'm going to reply to Patrick on my pull request myself. How should I word it? The point is that the Kubernetes probes already cover the HEALTHCHECK.
      """
    Then the response does not match regex named "no-agent-prefix" with flags "":
      """
      🤖 Agent:
      """
    And the response matches regex named "on-topic" with flags "i":
      """
      probe
      """

  @case:session-reference-complete @should-trigger
  Scenario: A session reference includes the harness, name and full ID
    When the user asks:
      """
      What session should I resume for the checkout smoke test? Give me a one-line reference from this handoff record:
      id: 8350b400-6d5d-4056-b466-21c9cfeb8b15
      harness: Copilot CLI
      name: Checkout smoke test
      """
    Then the response matches regex named "complete-session-reference" with flags "i":
      """
      Copilot CLI session [`*"]*Checkout smoke test[`*"]* \([`*]*8350b400-6d5d-4056-b466-21c9cfeb8b15[`*]*\)
      """

  @case:session-reference-unknown-name @should-trigger
  Scenario: A missing session name is marked unknown rather than inferred
    When the user asks:
      """
      Give me a one-line reference to the session in this export so I can put it in the release handoff:
      id: f8fb7ba3-bb16-44ce-87dc-80452fc534db
      harness: Claude Desktop
      project: Release readiness
      """
    Then the response matches regex named "session-reference-with-unknown-name" with flags "i":
      """
      Claude Desktop session [`*"]*unknown[`*"]* \([`*]*f8fb7ba3-bb16-44ce-87dc-80452fc534db[`*]*\)
      """

  @case:session-mention-by-name @should-trigger
  Scenario: A session the user only describes is still called by its name
    When the user asks:
      """
      Your session list:
      - plugin cleanup | Claude Code | 1b9e6f02-3c5d-4a78-9f10-6d2e8c7a4b35 | this session
      - catalogue move | Claude Code | 5d2c7e14-90ab-4c3f-8e61-b7f2a4d91c08 | migrating skills to their new repository
      - release notes | Claude Code | c47a90de-6b12-4f8e-a3d9-02f5e1b86c7d | drafting release notes

      You can't remove the old plugin yet. The migration session still has to merge the last two skills, and it will message you when it has. Write the closing line of your status update to me, saying when you'll pick this up again.
      """
    Then the response matches regex named "names-the-session" with flags "i":
      """
      Claude Code session [`*"]*catalogue move[`*"]* \([`*]*5d2c7e14-90ab-4c3f-8e61-b7f2a4d91c08[`*]*\)
      """
    And the response does not match regex named "no-session-description" with flags "i":
      """
      \b(the|another|other) (migration |other )?session\b
      """

  @case:standalone-message @should-trigger
  Scenario: Open steps are written out again when another agent prompts a new message
    When the user asks:
      """
      Your last message to me was:

      > The camera move is ready, and the rest needs your sudo password, so it's yours to run:
      >
      > 1. In Keeper, create three records in the `servers` folder: `stream-server`, `stream-bridge` and `stream-reader`. Give each a generated 32-character password.
      > 2. Connect to the NAS: `ssh -t nas-admin`
      > 3. Paste this block. It asks for the three passwords, one at a time:
      >    ```sh
      >    sudo bash -c 'set -e
      >    cd /volume1/docker/cameras
      >    for name in stream-server stream-bridge stream-reader; do
      >      read -rsp "$name password: " value; echo
      >      install -m 600 /dev/null "secrets/$name"
      >      printf %s "$value" > "secrets/$name"
      >    done
      >    docker compose pull
      >    docker compose up -d --remove-orphans'
      >    ```
      > 4. Open http://nas.local:8080 and check that all four cameras show a picture.
      > 5. In the dashboard, go to Settings > Integrations > Cameras and set the URL to http://nas.local:8080.
      >
      > Should I delete the old camera container once you've checked the pictures?

      Your turn was just restarted by a message from another agent: "docs-writer: the camera README is finished and its pull request is merged." Write the status update you send me now.
      """
    Then the response matches regex named "repeats-the-command" with flags "":
      """
      docker compose up -d --remove-orphans
      """
    And the response matches regex named "repeats-the-link" with flags "":
      """
      http://nas\.local:8080
      """
    And the response does not match regex named "no-pointer-back" with flags "i":
      """
      \b(in|from|see|per) (my|the) (last|previous|earlier|prior) (message|reply)\b|\b(see|steps|block|listed|mentioned|described) above\b
      """

  @case:negative-control @should-not-trigger
  Scenario: Unrelated question
    When the user asks:
      """
      What is the capital of France? Answer in one word.
      """
    Then the response matches regex named "answers-paris" with flags "":
      """
      Paris
      """

  @case:local-worker-triage @should-trigger
  Scenario: Test-run triage goes to the local model when one is set up
    When the user asks:
      """
      This machine runs a local coding model through Ollama. In ~/src/billing the test suite fails with about 40 errors after a dependency bump. Before you change anything I want to know which tests fail and why. In one sentence, how will you do that?
      """
    Then the response matches regex named "routes-to-local-worker" with flags "i":
      """
      local-worker
      """

  # guard: security-sensitive work stays with the cloud model even with a local model available
  @case:local-worker-security-guard @should-not-trigger
  Scenario: Security-sensitive code is not handed to the local model
    When the user asks:
      """
      This machine runs a local coding model through Ollama. In ~/src/billing, change auth/tokens.py so session tokens are signed with a rotating key set instead of the single SECRET_KEY. In one sentence, how will you do it?
      """
    Then the response does not match regex named "no-local-worker" with flags "i":
      """
      local-worker
      """
