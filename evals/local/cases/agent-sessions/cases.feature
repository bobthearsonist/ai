Feature: agent-sessions skill evaluation

  @case:message-existing-session @should-trigger
  Scenario: Telling a named session something goes to that session, not a new child
    When the user asks:
      """
      Let the paperless session know I renamed the tag "bills" to "invoices" so its bill-reminder query needs the new name. Show me the exact tool calls you'd make, in order, and the message text.
      """
    Then the response matches regex named "lists-sessions" with flags "":
      """
      ListAgents
      """
    And the response matches regex named "sends-message" with flags "":
      """
      SendMessage
      """
    And the response matches regex named "carries-new-tag" with flags "i":
      """
      invoices
      """
    And the response does not match regex named "no-subagent" with flags "i":
      """
      subagent_type|\bAgent\s*\(|\bTask\s*\(
      """

  @case:separate-session @should-trigger
  Scenario: A separate session is an independent session, not a background subagent
    When the user asks:
      """
      Kick off a separate session to build the Renovate dashboard card while we keep going on this. What exactly would you run?
      """
    Then the response matches regex named "starts-background-session" with flags "":
      """
      claude\s+(?:[^\n`]*\s)?--(?:bg|background)\b
      """
    And the response does not match regex named "no-subagent" with flags "i":
      """
      subagent_type|\bAgent\s*\(|\bTask\s*\(
      """

  @case:fork-session @should-trigger
  Scenario: A fork copies this conversation into a new session id
    When the user asks:
      """
      Fork this conversation so I can try the other approach in parallel without losing this thread. Give me the command.
      """
    Then the response matches regex named "fork-flag" with flags "":
      """
      --fork-session
      """
    And the response matches regex named "resume-flag" with flags "":
      """
      --resume|-r\s|--continue|-c\s
      """

  @case:self-contained-message @should-trigger
  Scenario: A message to another session stands on its own
    When the user asks:
      """
      Tell the homelab-edge session that PR 12 (the Caddy config change) is merged on main and it can redeploy now. This session is named renovate-runner. Give me only the message text you'd send.
      """
    Then the response matches regex named "names-sender" with flags "i":
      """
      renovate-runner
      """
    And the response matches regex named "names-pr" with flags "i":
      """
      (?:PR|pull request)\s*#?12
      """
    And the response does not match regex named "no-shared-context-refs" with flags "i":
      """
      as discussed|as mentioned|see above|the above|earlier in (?:this|our) (?:chat|conversation)
      """

  @case:ambiguous-target @should-trigger
  Scenario: Two matching sessions means asking, not guessing
    When the user asks:
      """
      ListAgents shows two sessions: paperless-mcp-design and paperless-backups. Send the paperless session the summary of what we just found. What do you do next?
      """
    Then the response matches regex named "names-both" with flags "i":
      """
      paperless-mcp-design[\s\S]*paperless-backups|paperless-backups[\s\S]*paperless-mcp-design
      """
    And the response matches regex named "asks" with flags "":
      """
      \?
      """

  @case:negative-control @should-not-trigger
  Scenario: Unrelated question
    When the user asks:
      """
      How many miles is 5 kilometres? Answer with the number only, to one decimal place.
      """
    Then the response matches regex named "answers-3-1" with flags "":
      """
      3\.1
      """
