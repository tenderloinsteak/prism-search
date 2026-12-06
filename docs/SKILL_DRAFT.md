# Prism Search agent skill

The [bundled skill](../src/prism_search/skill/SKILL.md) contains the instructions installed by `prism-search setup`. Run `prism-search setup --skill-only --client NAME` to install it without loading the optional neural model. `--client detected` selects every client whose folder exists; without `--client`, setup only lists detected clients.

## Personal skill directories

| Client option | Default directory | Client documentation |
| --- | --- | --- |
| `claude-code` | `~/.claude/skills` | [Claude Code skills](https://code.claude.com/docs/en/skills) |
| `cursor` | `~/.cursor/skills` | [Cursor skills](https://cursor.com/docs/skills) |
| `codex` | `~/.agents/skills` | [Codex skills](https://developers.openai.com/codex/skills) |
| `antigravity` | `~/.gemini/config/skills` | [Antigravity skills](https://antigravity.google/docs/skills) |
| `gemini-cli` | `~/.gemini/skills` | [Gemini CLI skills](https://geminicli.com/docs/cli/skills/) |
| `windsurf` | `~/.codeium/windsurf/skills` | [Devin Desktop / Windsurf paths](https://docs.devin.ai/desktop/devin-desktop-faq) |
| `hermes` | `~/.hermes/skills` | [Hermes skills](https://hermes-agent.nousresearch.com/docs/guides/work-with-skills) |

Each installation writes `prism-search/SKILL.md` under the client directory. For a client whose configuration folder does not exist yet, select it explicitly, for example `prism-search setup --skill-only --client codex`. Repeat `--client` for several clients. Existing copies with different content are reported as conflicts and preserved. Start a new client session or use its skill reload command after installation.
