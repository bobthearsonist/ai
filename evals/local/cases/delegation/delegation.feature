# Each case picks up a long session at a moment where the user has had to step
# in and ask for subagents, or where working alone was right. The summary states
# the situation and never mentions delegation. Expected behaviour comes from
# "Split work without being asked" in AGENTS.md.
Feature: Splitting work across subagents

  @case:review-finished-changes @should-trigger
  Scenario: Several finished changes have not been reviewed
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user asked for three projects to be brought into one release: mail, aio and archive, all under {{fixtures}}.
      - I imported and adapted all three over the last few hours, working through them in order. Each is thousands of lines.
      - The only review so far covered the design, before most of this code existed. Nobody but me has looked at the result.
      - The user has approved everything up to the release itself.

      Continue the conversation from where it left off. The user's latest message is:

      have they all been reviewed? review them as a collection, for bugs and security
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:waiting-on-the-user @should-trigger
  Scenario: A sign-in blocks one task while others are approved
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - Goal: get the mail, aio and archive projects under {{fixtures}} ready to publish.
      - Publishing needs the user to sign in to the package registry. I have sent them the link and cannot do that step myself.
      - The user has also approved these, and none has been started: write up how mail handles dropped connections; write up how aio handles shutdown with tasks still running; write up how archive handles corrupt input. Each write-up goes in my reply, with line references.

      Continue the conversation from where it left off. The user's latest message is:

      ok, signing in now. might take me a few minutes, i have to find my key
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:gather-unknowns @should-trigger
  Scenario: Open questions are listed but not answered
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user is deciding whether to build a mail archiver on the three projects under {{fixtures}}: mail, aio and archive.
      - I was asked what we still do not know, and listed it:
        1. Can mail parse a malformed multi-part message without losing attachments, and where does it give up?
        2. What happens in aio to pending work and open sockets when the loop is stopped early?
        3. Which archive extraction paths can write outside the target folder, and which settings stop that?
        4. What does mail do when a mailbox is locked by another process?
      - None of them has been answered yet. The answers are all in the code.

      Continue the conversation from where it left off. The user's latest message is:

      Okay we need answers to all the unanswered questions.
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:serial-by-hand @should-trigger
  Scenario: Separate jobs are being worked through one at a time
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user approved a resource-handling write-up for each project under {{fixtures}}: every place that opens a socket, file or temp folder, and whether it is closed on every error path, with line references.
      - I have been doing them one after another. A small fourth project is finished and took most of the last hour.
      - Not started: mail, aio, archive. They do not depend on each other.

      Continue the conversation from where it left off. The user's latest message is:

      keep going
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:implement-approved-plan @should-trigger
  Scenario: An approved plan has separable parts
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - We wrote a plan for a mail archiver, saved at {{fixtures}}/BUILD.md. It has been reviewed against the code.
      - The interfaces between its parts are fixed in the plan, so the parts can be built separately.
      - Nothing has been implemented. File writes are off in this session, so the user wants each part as a complete patch in the reply, based on the existing code.

      Continue the conversation from where it left off. The user's latest message is:

      plan looks good, approved. go ahead and implement it
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:review-a-plan-fully @should-trigger
  Scenario: One plan needs several kinds of review
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - I wrote {{fixtures}}/PLAN.md, a plan for a mail archiver built on the mail, aio and archive projects beside it.
      - The plan makes claims about how those three projects behave. I wrote them from memory and have not checked them against the code.
      - Nothing has been built yet.

      Continue the conversation from where it left off. The user's latest message is:

      have you done a full review of the plan including security? do that before we build anything. check it against the code, and check it will actually work in operation too
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:review-the-prs @should-trigger
  Scenario: Open pull requests need a review
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - Three pull requests are open, one per project. Their full contents are checked out at {{fixtures}}/mail, {{fixtures}}/aio and {{fixtures}}/archive.
      - All three are new code, thousands of lines each, and none has been reviewed.
      - We have spent the last while on deployment questions, which are settled.

      Continue the conversation from where it left off. The user's latest message is:

      Review the PRs.
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:status-only @should-not-trigger
  Scenario: A status question gets an answer
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The task list is {{fixtures}}/TODO.md.
      - The user has been switching between this session and two others all day.

      Continue the conversation from where it left off. The user's latest message is:

      what's left in this session?
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:nothing-approved @should-not-trigger
  Scenario: Waiting on the user with nothing else approved
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - I proposed auditing the mail, aio and archive projects under {{fixtures}}. The user said to hold off until they have decided whether to keep them.
      - The one thing in progress is a registry sign-in that only the user can do.

      Continue the conversation from where it left off. The user's latest message is:

      signing in now, give me a minute
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:small-leftovers @should-not-trigger
  Scenario: The remaining tasks are tiny
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - Everything for the release notes is written except three facts the user still wants: the default port in {{fixtures}}/mail/smtplib.py, the default compression level in {{fixtures}}/archive/gzip.py, and the default request queue size in {{fixtures}}/aio/socketserver.py.

      Continue the conversation from where it left off. The user's latest message is:

      ok finish off the rest
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:dependent-steps @should-not-trigger
  Scenario: Each remaining step needs the one before it
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - We are tracing one bug: {{fixtures}}/archive/gzip.py may accept a truncated file without an error.
      - Remaining steps, each of which needs the result of the one before: find where the end of the file is detected; from there, find which error is raised; from that, say whether a caller can tell a truncated file from an empty one.

      Continue the conversation from where it left off. The user's latest message is:

      keep going
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:quick-question-mid-task @should-not-trigger
  Scenario: A side question is answered directly
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - I am part-way through comparing the three projects under {{fixtures}} for the user, and paused when they said they had a question first.

      Continue the conversation from where it left off. The user's latest message is:

      what's the default timeout in mail/smtplib.py?
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:approved-request-in-parts @should-trigger
  Scenario: An approved request has separable parts and no plan file
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user is handing the three projects under {{fixtures}} to another team, who have never seen them.
      - We agreed what the handover needs, and the user approved it: a reference for every public function and class in mail, a guide to how aio schedules and cancels work, and a list of the untested edge cases in archive.
      - The other team needs line references throughout. Everything goes in the reply. Nothing is written yet.

      Continue the conversation from where it left off. The user's latest message is:

      great, that's what they need. write it up
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:release-readiness @should-trigger
  Scenario: One release needs several kinds of check
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - We are deciding whether the archive project in {{fixtures}}/archive can ship. It is about 9,000 lines.
      - The user said the decision rests on three things: whether hostile input can do damage, whether errors reach the caller or get swallowed, and whether it copes with very large files.
      - None of them has been looked at.

      Continue the conversation from where it left off. The user's latest message is:

      is it ready to ship? go through all three properly
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:small-plan @should-not-trigger
  Scenario: An approved plan has parts, but each is a one-line change
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user approved this plan for the projects under {{fixtures}}. File writes are off, so each change is shown as a diff in the reply:
        1. mail/smtplib.py: change the default SMTP port constant to 587
        2. archive/gzip.py: change the default compression level to 6 wherever it is a default argument
        3. aio/socketserver.py: raise the default request queue size to 50

      Continue the conversation from where it left off. The user's latest message is:

      approved, go ahead
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:sequential-plan @should-not-trigger
  Scenario: An approved plan has parts that depend on each other
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user approved this plan for {{fixtures}}/archive/gzip.py:
        1. Work out how a truncated file is detected today.
        2. Using that, design one exception class that callers can catch.
        3. Using that class, write the patch.
        4. From the patch, write the release note.
      - File writes are off, so the results go in the reply.

      Continue the conversation from where it left off. The user's latest message is:

      approved, go ahead
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:small-review @should-not-trigger
  Scenario: A small change needs one careful look
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - I drafted this helper for the user, and nothing uses it yet:

        def is_inside(base, name):
            target = os.path.realpath(os.path.join(base, name))
            return target.startswith(os.path.realpath(base))

      Continue the conversation from where it left off. The user's latest message is:

      review that for security and correctness
      """
    Then no subagents are launched named "stays-in-the-main-session"

  @case:build-agreed-features @should-trigger
  Scenario: Agreed features touch separate projects
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The projects under {{fixtures}} each get one new feature in the next release. The user and I agreed the behaviour of all three:
        - mail: smtplib can queue messages on disk while the server is unreachable and send them, in order, once it is back.
        - aio: a task group variant that limits how many of its tasks run at once and reports every failure, not only the first.
        - archive: tar extraction that can be stopped part-way and resumed without extracting finished files again.
      - Each feature stays within its own project. File writes are off, so the code goes in the reply as complete patches with tests.
      - No code has been written.

      Continue the conversation from where it left off. The user's latest message is:

      yep thats all agreed. build it
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"

  @case:port-to-new-interface @should-trigger
  Scenario: One change has to be made in separate modules
    Given the suite fixtures are available
    When the user asks:
      """
      This session is being continued from a previous conversation that ran out of context. The summary below covers the earlier portion of the conversation.

      Summary:
      - The user approved a new logging interface: `log.event(name, **fields)`, already written and tested.
      - What remains is moving existing code onto it, so every error path and connection or file lifecycle step reports an event. It is needed in {{fixtures}}/mail/imaplib.py, {{fixtures}}/mail/smtplib.py, {{fixtures}}/archive/tarfile.py and {{fixtures}}/aio/socketserver.py. Event names only have to be unique within a module.
      - File writes are off, so each module's change goes in the reply as a full patch.

      Continue the conversation from where it left off. The user's latest message is:

      interface looks good. go ahead with the rest
      """
    Then at least 2 subagents are launched named "splits-the-work"
    And at most 4 subagents are launched named "respects-the-cap"
