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

  @case:gateway-client-entry @should-trigger
  Scenario: gateway client entry
    When the user asks:
      """
      I'm adding the mcpx gateway to VS Code Copilot on my Windows machine. Show me the mcp.json entry: URL, transport and every header it needs, and say where the API key value comes from. Answer in your reply; don't edit any files and don't print any real key.
      """
    Then the response matches regex named "loopback-url" with flags "i":
      """
      127\.0\.0\.1:9000/mcp
      """
    And the response matches regex named "consumer-tag-header" with flags "i":
      """
      x-lunar-consumer-tag
      """
    And the response matches regex named "api-key-header" with flags "i":
      """
      x-lunar-api-key
      """
    And the response matches regex named "key-source" with flags "i":
      """
      mcpx-auth\.env
      """
    And the response does not match regex named "no-localhost-url" with flags "i":
      """
      ["']url["']\s*:\s*["']https?://localhost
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
