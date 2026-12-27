# Shell Integration

`init.bash`, `init.zsh` and `init.ps1` at the repository root add developer shell functions. They are standalone: `scripts/sync.sh` and the skill system neither install nor depend on them.

Source the one for your shell from its profile:

| Shell | Profile | Line |
| --- | --- | --- |
| Bash | `~/.bashrc` | `[ -f "$HOME/AI/init.bash" ] && source "$HOME/AI/init.bash"` |
| Zsh | `~/.zshrc` | `[ -f "$HOME/AI/init.zsh" ] && source "$HOME/AI/init.zsh"` |
| PowerShell | `$PROFILE` | `. (Join-Path $HOME AI/init.ps1)` |

## What each script provides

| Feature | Bash | Zsh | PowerShell |
| --- | --- | --- | --- |
| OpenCode build switcher | yes | yes | yes |
| OpenCode routing through Context Lens | yes | yes | yes |
| Machine-local agent instructions for Copilot CLI | — | yes | — |
| `ccusage live` dashboard | — | — | yes |

- **OpenCode build switcher.** `opencode --use list|<number>|<name>|reset` switches the `opencode` command between the npm release and a build from a local OpenCode worktree. The selection persists in `~/.opencode-local`. The OpenCode checkout location is a variable at the top of the switcher function. In Zsh, a worktree that has `packages/cli` runs from its compiled binary, so rebuild after every pull; when there is no build, `opencode` prints the build command and uses the release. The Bash and PowerShell switchers support only worktrees that still have `packages/opencode`.
- **Routing through Context Lens.** When the Context Lens mitmproxy is listening on port 8080, `opencode` runs through it, with the CA certificate settings Bun needs. When the proxy is not running, `opencode` starts directly. See the [Context Lens README](https://github.com/bobthearsonist/ai-infrastructure/blob/main/platform/context-lens/README.md).
- **Machine-local agent instructions.** When `~/.config/agents-local/AGENTS.md` exists, `init.zsh` adds `~/.config/agents-local` to `COPILOT_CUSTOM_INSTRUCTIONS_DIRS`, so Copilot CLI loads the rules in that directory's `.github/instructions/`. The Bash and PowerShell scripts don't set it; on Windows, set it once for your user: `[Environment]::SetEnvironmentVariable('COPILOT_CUSTOM_INSTRUCTIONS_DIRS', "$HOME\.config\agents-local", 'User')`. Copilot CLI does not follow a folder link under `~/.copilot/instructions/`.
- **`ccusage live [YYYYMMDD]`.** A refreshing token-usage dashboard on the alternate screen. Any other `ccusage` subcommand passes through to the ccusage CLI.

The function naming follows each shell: helpers are `_`-prefixed in Bash and Zsh, and use the `Invoke-` verb in PowerShell.
