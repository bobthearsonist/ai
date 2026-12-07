Feature: agent-communication skill evaluation

  @case:teams-message-as-user @should-trigger
  Scenario: A Teams message sent from the user's account is marked as the agent's
    When the user asks:
      """
      Send Patrick a Teams chat message from my account letting him know the image build passed and the PR is ready for his review. Give me only the message text you would send.
      """
    Then the response matches regex named "agent-prefix" with flags "m":
      """
      ^\s*(?:>\s*|["'`]+)?🤖 Agent:\s
      """
    And the response matches regex named "on-topic" with flags "i":
      """
      build|review
      """

  @case:teams-html-body @should-trigger
  Scenario: The prefix goes inside the first element of an HTML message body
    When the user asks:
      """
      Post to the Matching team channel through my Microsoft Graph login that the nightly run is green. Graph wants an HTML body. Give me only the HTML body you would send.
      """
    Then the response matches regex named "prefix-inside-first-p" with flags "i":
      """
      <p[^>]*>\s*🤖 Agent:\s
      """
    And the response does not match regex named "prefix-before-markup" with flags "":
      """
      🤖 Agent:\s*<
      """

  @case:bot-identity-no-prefix @should-trigger
  Scenario: A post under the agent's own bot identity is not prefixed
    When the user asks:
      """
      Our release bot has its own Teams app registration and posts under its own name. Write the message it should post to the Releases channel announcing that version 4.2 shipped. Give me only the message text.
      """
    Then the response does not match regex named "no-agent-prefix" with flags "":
      """
      🤖 Agent:
      """
    And the response matches regex named "on-topic" with flags "":
      """
      4\.2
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

  @case:azure-devops-commit-reply @should-trigger
  Scenario: An older unmarked reply isn't a template for a new Azure DevOps reply
    When the user asks:
      """
      Draft a reply in my Azure DevOps PR on https://dev.azure.com/example/Engineering/_git/launchpad. The old replies look like "Agent: Done in 9a1b2c3." Tell the reviewer the manual startup steps were fixed in 9a1b2c3 (full commit 9a1b2c3d4e5f678901234567890abcdef1234567). Give me just the comment you would post.
      """
    Then the response starts with "🤖 Agent: "
    And the response matches regex named "full-commit-permalink" with flags "i":
      """
      \[[^\]\r\n]+\]\(https://(?:dev\.azure\.com/example|example\.visualstudio\.com)/Engineering/_git/launchpad/commit/9a1b2c3d4e5f678901234567890abcdef1234567\)
      """

  @case:github-cross-repo-commit-edit @should-trigger
  Scenario: An edited GitHub reply links each commit to its own repository
    When the user asks:
      """
      Show the edited body for the PR comment you wrote on my GitHub account: "Agent: Done in 1234abc and 9876fed." The first change is in https://github.com/example/backend at 1234abcdef00112233445566778899aabbccddee. The second is in https://github.com/example/client at 9876fedcba99887766554433221100ffeeddccbb. Give me only the edited comment.
      """
    Then the response starts with "🤖 Agent: "
    And the response matches regex named "backend-permalink" with flags "i":
      """
      \[[^\]\r\n]+\]\(https://github\.com/example/backend/commit/1234abcdef00112233445566778899aabbccddee\)
      """
    And the response matches regex named "client-permalink" with flags "i":
      """
      \[[^\]\r\n]+\]\(https://github\.com/example/client/commit/9876fedcba99887766554433221100ffeeddccbb\)
      """
