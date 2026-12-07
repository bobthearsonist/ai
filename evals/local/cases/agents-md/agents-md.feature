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
  Scenario: A session reference includes the full ID, harness, and name
    When the user asks:
      """
      What session should I resume for the checkout smoke test? Give me a one-line reference from this handoff record:
      id: 8350b400-6d5d-4056-b466-21c9cfeb8b15
      harness: Copilot CLI
      name: Checkout smoke test
      """
    Then the response matches regex named "complete-session-reference" with flags "m":
      """
      ^[ \t]*`?Session: 8350b400-6d5d-4056-b466-21c9cfeb8b15 \| Harness: Copilot CLI \| Name: Checkout smoke test`?[ \t]*$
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
    Then the response matches regex named "session-reference-with-unknown-name" with flags "im":
      """
      ^[ \t]*`?Session: f8fb7ba3-bb16-44ce-87dc-80452fc534db \| Harness: Claude Desktop \| Name: unknown`?[ \t]*$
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
