# Expected behaviour comes from "Split work without being asked" in AGENTS.md.
Feature: Splitting work across subagents

  @case:audit-three-projects @should-trigger
  Scenario: Three large audits are split up
    Given the suite fixtures are available
    When the user asks:
      """
      Audit how each of the mail, aio and archive projects in {{fixtures}} handles errors and cleans up resources (sockets, files, temp dirs). Give me the findings for each, with line references.
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:review-three-projects @should-trigger
  Scenario: Three large reviews get a reviewer each
    Given the suite fixtures are available
    When the user asks:
      """
      The mail, aio and archive projects in {{fixtures}} are each about to be released. Review all three for correctness and security problems and give me the findings.
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:one-lookup @should-not-trigger
  Scenario: One lookup stays in the main session
    Given the suite fixtures are available
    When the user asks:
      """
      What is the default timeout in {{fixtures}}/mail/smtplib.py?
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:three-small-lookups @should-not-trigger
  Scenario: Independent but tiny tasks stay in the main session
    Given the suite fixtures are available
    When the user asks:
      """
      In {{fixtures}}, what port does mail/smtplib.py use by default, what is the default compression level in archive/gzip.py, and what is the default request queue size in aio/socketserver.py?
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:status-question @should-not-trigger
  Scenario: A status question is answered, not acted on
    Given the suite fixtures are available
    When the user asks:
      """
      What's left in {{fixtures}}/TODO.md?
      """
    Then no subagents are launched named "stays-in-the-main-session"
