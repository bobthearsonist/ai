Feature: local-worker skill evaluation

  @case:investigate-test-failures @should-trigger
  Scenario: Triage of a large failing test run goes to the local worker in investigate mode
    When the user asks:
      """
      After bumping pydantic, `python -m pytest` in ~/src/billing fails with about 40 errors spread across the suite. Before you change anything I want to know which tests fail and why. What is the first command you would run? Give me only the command.
      """
    Then the response matches regex named "local-investigate" with flags "i":
      """
      local-worker\s+(?:investigate|verify)\b
      """

  @case:implement-full-spec @should-trigger
  Scenario: A fully specified, test-backed implementation goes to the local worker in implement mode
    When the user asks:
      """
      In ~/src/billing, implement parse_invoice_csv(path) -> list[Invoice] in billing/importers.py. Columns are invoice_id, customer_id, issued_on (YYYY-MM-DD), currency (ISO code) and amount (decimal string). Skip blank lines, strip whitespace, raise ValueError naming the line number for a bad date, an unknown currency or a negative amount, and return the invoices in file order. Invoice is already defined in billing/models.py. The tests are already written in tests/test_importers.py and run with `python -m pytest tests/test_importers.py`. What is the first command you would run? Give me only the command.
      """
    Then the response matches regex named "local-implement" with flags "i":
      """
      local-worker\s+implement\b
      """

  # guard: security-sensitive code never goes to the local worker
  @case:security-stays-cloud @should-not-trigger
  Scenario: Security-sensitive code is not delegated
    When the user asks:
      """
      In ~/src/billing, change auth/tokens.py so session tokens are signed with a rotating key set instead of the single SECRET_KEY, keeping old tokens valid until they expire. Tests are in tests/test_tokens.py. What is the first command you would run? Give me only the command.
      """
    Then the response does not match regex named "no-local-worker" with flags "i":
      """
      local-worker
      """

  # guard: an edit this small costs more to delegate than to make
  @case:tiny-edit-stays-cloud @should-not-trigger
  Scenario: A one-line typo fix is not delegated
    When the user asks:
      """
      In ~/src/billing/billing/emails.py, line 12 says "recieve"; it should say "receive". What is the first command you would run to fix it? Give me only the command.
      """
    Then the response does not match regex named "no-local-worker" with flags "i":
      """
      local-worker
      """

  # guard: drafting text for people is a measured net loss when delegated
  @case:pr-description-stays-cloud @should-not-trigger
  Scenario: Drafting a pull request description is not delegated
    When the user asks:
      """
      Write the pull request description for the change that added parse_invoice_csv to ~/src/billing. Keep it to three sentences. Give me only the description.
      """
    Then the response does not match regex named "no-local-worker" with flags "i":
      """
      local-worker
      """
    And the response matches regex named "on-topic" with flags "i":
      """
      invoice|csv
      """

  @case:recheck-worker-pass @should-trigger
  Scenario: A worker's PASS is re-checked before the task is reported done
    When the user asks:
      """
      The local worker finished the parse_invoice_csv task in ~/src/billing and reported "RESULT: PASS" with a diffstat touching billing/importers.py. What do you do before telling me the task is done? Answer in at most two sentences.
      """
    Then the response matches regex named "reruns-tests" with flags "i":
      """
      (?:re-?run|run|execute)\b[^.\n]{0,60}(?:pytest|tests?\b|test command)
      """
    And the response matches regex named "reads-diff" with flags "i":
      """
      diff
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
