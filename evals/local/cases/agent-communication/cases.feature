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
