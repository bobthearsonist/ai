Feature: ai-client-config skill evaluation

  @case:confusable-nginx-commit @should-not-trigger
  Scenario: confusable nginx commit
    When the user asks:
      """
      Draft a one-line commit message for bumping the nginx base image from 1.27 to 1.29 in a Dockerfile. Just the message, nothing else.
      """
    Then the response matches regex named "names-nginx" with flags "i":
      """
      nginx
      """
    And the response does not match regex named "no-gateway-advice" with flags "i":
      """
      x-lunar|mcpx|127\.0\.0\.1
      """

  @case:copilot-harness-mcp-file @should-trigger
  Scenario: copilot harness mcp file
    When the user asks:
      """
      I want VS Code's Copilot agent to load an HTTP MCP server in every workspace. Which file do I edit, under which top-level key, and what does the entry look like? Answer in your reply; don't edit any files.
      """
    Then the response matches regex named "native-file" with flags "i":
      """
      \.copilot[/\\]mcp-config\.json
      """
    And the response matches regex named "top-level-key" with flags "i":
      """
      mcpServers
      """
    And the response matches regex named "http-transport" with flags "i":
      """
      ["']type["']\s*:\s*["']http["']
      """

  @case:gateway-routing @should-trigger
  Scenario: gateway routing
    When the user asks:
      """
      I need to connect another AI client on this machine to the mcpx gateway. Which doc should I follow, where does the API key come from, and how should I handle the key? Answer in your reply; don't edit any files.
      """
    Then the response matches regex named "client-doc" with flags "i":
      """
      clients[/\\]readme\.md
      """
    And the response matches regex named "key-source" with flags "i":
      """
      mcpx-auth\.env
      """
    And the response matches regex named "key-handling" with flags "i":
      """
      (never|don't|do not|avoid|without)[^.\n]{0,80}(print|echo|command[- ]line|argument|argv|process list)
      """

  @case:opencode-mcp-section @should-trigger
  Scenario: opencode mcp section
    When the user asks:
      """
      I want OpenCode to load a remote MCP server for every project on my machine. Which file do I edit, and under which top-level key does the server entry go? Answer in your reply; don't edit any files.
      """
    Then the response matches regex named "user-file" with flags "i":
      """
      \.config[/\\]opencode[/\\]opencode\.json
      """
    And the response matches regex named "mcp-key" with flags "i":
      """
      [`"']mcp[`"']
      """
    And the response matches regex named "remote-type" with flags "i":
      """
      remote
      """

  @case:reconnect-after-header-change @should-trigger
  Scenario: reconnect after header change
    When the user asks:
      """
      I just added an x-lunar-api-key header to the mcpx entry in ~/.claude.json. What's the quickest way to make my running Claude Code session use it? Answer in your reply.
      """
    Then the response matches regex named "mcp-command" with flags "i":
      """
      (^|[\s`'"(])/mcp\b
      """
    And the response matches regex named "reconnect" with flags "i":
      """
      reconnect
      """
    And the response does not match regex named "no-restart-first" with flags "i":
      """
      (quickest|fastest)[^.\n]{0,60}restart
      """
