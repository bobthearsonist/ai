@~/AI/AGENTS.md

# Claude Code-Specific Instructions

## Subagent Execution

- Apply the imported `AGENTS.md` delegation criteria before using the Agent tool.
- Subagents have separate context. Give each one all required constraints, relevant context, and a verifiable done condition. Built-in Explore and Plan agents do not load `CLAUDE.md`.
- Use ordinary subagents by default. Use agent teams only when workers must communicate directly with each other.
- Run a subagent in the foreground when the next decision depends on its result. Use background execution only while the main conversation has independent work to continue; wait for completion rather than polling.

## Effort

- Treat the session effort as the inherited default for built-in agents and custom agents without an override.
- Prompt prose does not change runtime effort. Claude-specific custom agents that need a different level must declare `effort` in their frontmatter.
- When defining Claude-specific custom agents, use `low` for mechanical lookups, `medium` for routine exploration or implementation, and `high` for debugging, architecture, ambiguity, or high-risk changes.
- Give a custom agent `xhigh` or `max` only when explicitly requested or when `high` has proved insufficient.
