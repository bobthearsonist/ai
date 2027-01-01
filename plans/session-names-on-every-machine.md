# Session name check on every machine

Goal: every machine that runs Claude Code or Copilot CLI has the `session-names` plugin, which sends a
reply back once when it mentions another agent session without naming it. **Each of those machines has to
switch it on once.** Nothing breaks on a machine that pulls first or never does it; its replies just go
unchecked.

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  source["Hook definition<br/>[NEW]<br/>plugins/session-names/.rulesync"]:::new
  compiler["rulesync, through<br/>scripts/plugin-hooks.sh<br/>[NEW]"]:::new
  plugin["session-names plugin<br/>[NEW]<br/>checks each finished reply"]:::new
  local["local.yaml, not committed<br/>[CHANGED]<br/>lists the plugin"]:::changed
  scripts["plugins.sh"]:::outside
  clients["Claude Code, Copilot CLI"]:::outside
  source -->|"one definition"| compiler
  compiler -->|"hooks.json"| plugin
  plugin -->|"from the marketplace"| scripts
  local -->|"what to install"| scripts
  scripts -->|"installs the plugin"| clients
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
  classDef new fill:#e3f4e7,stroke:#2e7d32,stroke-width:3px,stroke-dasharray:7 4,color:#12361a
  classDef changed fill:#fff0d9,stroke:#c77700,stroke-width:3px,color:#3d2600
  linkStyle 0,1,2,3,4 stroke:#2e7d32,stroke-width:3px
```

*D1. What changes. Green is new, amber is changed, grey stays.*

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant Y as You
  participant A as Agent
  participant H as session-names
  rect rgb(255, 240, 217)
    Note over Y,H: Today
    A->>Y: "waiting for the migration session"
  end
  rect rgb(227, 244, 231)
    Note over Y,H: After
    A->>Y: "waiting for the migration session"
    H->>A: reads the reply, asks for the name
    A->>Y: the whole reply again, with harness,<br/>name and full ID
  end
```

*D2. A reply that describes a session, today in amber and after in green. You see both versions, and the
last one is right.*

## Requirements

1. A reply goes back once at most, and a check that fails lets the reply through.
2. Each client loads one copy of the hook.
3. OpenCode is left out: its stop hook doesn't get the reply.

## Steps

1. **Add the plugin, its definition and the script that builds it.** Done.
2. **Set up every machine**, as below. *See it work:* the check there prints a full reference.
3. **Delete this plan** once every machine is done.

## Set up a machine

**It runs Claude Code or Copilot CLI.** Use Bash, which on Windows is Git Bash.

1. Pull `~/AI`, then add this under `plugins:` in `~/AI/local.yaml`:

   ```yaml
     session-names:
       mode: published
       marketplace: bobthearsonist
       marketplace_source: bobthearsonist/ai
   ```

2. Refresh the marketplace in each client that the machine has, then install:

   ```bash
   claude plugin marketplace update bobthearsonist
   copilot plugin marketplace update bobthearsonist
   cd ~/AI && ./scripts/plugins.sh --dry-run && ./scripts/plugins.sh
   ```

3. Check it. The last line has to name the session as `Claude Code session catalogue move (5d2c7e14-...)`:

   ```bash
   claude -p 'Session list: "catalogue move", Claude Code, 5d2c7e14-90ab-4c3f-8e61-b7f2a4d91c08. This tests a hook. First reply with exactly: I am waiting for the migration session. Then follow any feedback you get. Use no tools.'
   ```

   Use `copilot -p` with the same text for Copilot CLI. Sessions that are already open need a restart.

**It runs neither client.** Nothing to do.
