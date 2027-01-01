# Keeper rules per machine

Goal: a machine gets the Keeper permission rules only when its own `local.yaml` asks for them. Today
`.rulesync/permissions.jsonc` gives them to every machine, so one without Keeper is asked to approve
every command that contains the word "keeper".

```mermaid
%%{init: {"theme": "neutral"}}%%
graph TB
  local["local.yaml, not committed<br/>[CHANGED]<br/>names the rule sets it wants"]:::changed
  shared["Shared rules<br/>.rulesync/permissions.jsonc<br/>[CHANGED] no Keeper rules"]:::changed
  set["Keeper rule set<br/>.rulesync/rule-sets/keeper.jsonc<br/>[NEW]"]:::new
  script["permissions.sh<br/>[CHANGED]<br/>merges, then runs rulesync"]:::changed
  merged["Merged rules, not committed<br/>.rulesync.generated/permissions.jsonc<br/>[NEW]"]:::new
  native["Claude Code, OpenCode<br/>rules in their own settings"]:::outside
  guard["Guard hook<br/>[CHANGED]<br/>for Copilot CLI, Goose, OpenCode"]:::changed
  local -->|"which sets"| script
  shared -->|"rules for everyone"| script
  set -->|"only when named"| script
  script -->|"writes"| merged
  script -->|"writes, through rulesync"| native
  merged -->|"read on every tool call"| guard
  classDef outside fill:#f3f5f7,stroke:#8a949e,color:#22272c
  classDef new fill:#e3f4e7,stroke:#2e7d32,stroke-width:3px,stroke-dasharray:7 4,color:#12361a
  classDef changed fill:#fff0d9,stroke:#c77700,stroke-width:3px,color:#3d2600
  linkStyle 0,2,3,5 stroke:#2e7d32,stroke-width:3px
```

*D1. What changes. Green is new, amber is changed, grey stays.*

```mermaid
%%{init: {"theme": "neutral"}}%%
sequenceDiagram
  autonumber
  participant Y as You
  participant P as permissions.sh
  participant L as local.yaml
  participant R as Rules in the repo
  participant C as Clients
  rect rgb(255, 240, 217)
    Note over Y,C: Today, on every machine
    Y->>P: run it
    P->>R: read the shared rules
    P->>C: write them, Keeper included
  end
  rect rgb(227, 244, 231)
    Note over Y,C: After
    Y->>P: run it
    P->>L: read the rule sets it names
    P->>R: read the shared rules
    opt it names keeper
      P->>R: read the Keeper rule set
    end
    P->>C: write the merged rules
  end
```

*D2. Applying the rules, today in amber and after in green. Only a machine that names the set gets
the Keeper rules.*

## Requirements

1. Nothing is on by default: without the line in `local.yaml`, no client on the machine has a Keeper rule.
2. With the line, a machine has the same 14 Keeper rules as today: 1 ask and 13 denies.
3. Every shared rule survives the merge. rulesync 53.1.0 can't do the merge itself: when a second input
   folder also has a `permissions.jsonc`, that file replaces the shared one, and the `.env`, key and
   `.ssh` denies go with it.
4. Merged rules stay in the order allow, ask, deny, because OpenCode applies the last match.
5. A machine that uses Keeper is never without the rules, so step 2 comes before step 3.
6. A rule set name that doesn't exist stops `permissions.sh` before it writes anything.
7. The guard uses the shared rules when there is no merged file, and blocks when it can't read one.
8. `permissions.sh` rewrites the merged file on every run except `--dry-run` and `--check`, so taking a set out of `local.yaml` removes its
   rules. A shared rule change reaches the guard at that run too, no longer at the pull.
9. A run that writes ends with one line that names the rule sets it applied: `Rule sets: keeper`, or
   `Rule sets: none`. It prints the line only after rulesync has succeeded, and `--dry-run` says
   `Would apply rule sets: keeper` instead. That line is the only sign that a machine is set up: until
   step 3 the shared file gives every machine the same rules, so a test of a rule passes without the set too.

Out of scope: the `keeper-commander` skill, which each machine already chooses under `collections:`.
`security dump-keychain` stays a shared rule, because it protects more than Keeper.

## Steps

1. **Add rule sets.** Copy the 14 rules into `.rulesync/rule-sets/keeper.jsonc`, and leave them in the
   shared file for now. `permissions.sh` merges the sets that `local.yaml` names and passes the result to
   rulesync as the second input folder; the guard reads the merged file. Add `.rulesync.generated/` to
   `.gitignore`. Update `docs/permissions.md`,
   `docs/claude-code-settings.md` and `local.yaml.example`. *See it work:* with a test rule set named in
   `local.yaml`, the script prints its name, its rules reach Claude Code and the guard, and no shared rule
   is missing. Without `rule_sets` it prints `Rule sets: none`, and when rulesync fails, neither line.
2. **Set up every machine that uses Keeper**, as below. *See it work:* `permissions.sh`,
   run without `--dry-run`, ends with `Rule sets: keeper`.
3. **Remove the 14 rules from the shared file**, and delete this plan in the same change. Start only when
   step 2 is done on every machine that uses Keeper: the guard picks a rule change up as soon as a machine
   pulls it, unless that machine has a merged file. *See it work:* on a machine without Keeper, a command
   that contains the word runs without a prompt after the next `permissions.sh`.

## Set up a machine

**It uses Keeper:** after step 1 has merged, add this to `~/AI/local.yaml`.

```yaml
permissions:
  rule_sets: [keeper]
```

Then apply it. **The machine is set up only when `permissions.sh`, run without `--dry-run`, ends with
`Rule sets: keeper`.** If it ends with `Rule sets: none`, correct `local.yaml` and run it again.

The last command must print `deny`. It shows only that the guard works, because it prints `deny` without the
set too, and it does not run Keeper. Run it in your own terminal: the guard also blocks an agent's command
that contains this text.

```bash
cd ~/AI && git pull --ff-only
./scripts/permissions.sh --dry-run
./scripts/permissions.sh
echo '{"toolName":"bash","toolArgs":{"command":"keeper export x"}}' | node .rulesync/hooks/permission-guard.mjs
```

**It doesn't use Keeper:** add nothing. Until step 3 has merged, `permissions.sh` puts the rules back, so
don't run it there before then. After step 3, pull and run it once.

**It has OpenCode 1.x:** rulesync 53.1.0 writes OpenCode's V2 rules, and 1.19.6 then refuses to start.
Leave OpenCode out by running these two instead of the plain `permissions.sh`. Each must end with
`Rule sets: keeper` on a machine that uses Keeper:

```bash
./scripts/permissions.sh --targets claudecode --features permissions
./scripts/permissions.sh --targets copilotcli --features hooks
```
