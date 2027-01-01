# diffmage

**Diff for controlled agentic engineering.**

A terminal tool for engineers who read their agent's code before shipping it. The agent explains what the code
does, how and why.

![diffmage showing a change to an HTTP client, with the agent's explanations above the new lines](docs/review.png)

## Install

Needs Git and [uv](https://docs.astral.sh/uv/). Linux and macOS.

```sh
git clone https://github.com/martynasjocius/diffmage
cd diffmage
./diffmage
```

On the first run, *diffmage* offers to add itself to your `PATH`.

## Use

**1. Connect your agent.** Claude Code or Codex. Setup asks before it changes anything.

```sh
diffmage setup claude   # or codex
```

**2. Turn it on for a session.** From then on, the agent explains what it changes. In Codex, use the `diffmage-on`
skill.

```
/diffmage:on
```

**3. Read beside your agent.** Open it in a second pane, in the same repository. <kbd>space</kbd> marks a block
reviewed, <kbd>m</kbd> leaves a mark for the agent, <kbd>?</kbd> shows the rest.

```sh
diffmage
```

## Features

### Review

- **Commit messages.** Suggested from the changes and the reasons behind them.
- **Explanations.** What the code does, how and why, written by the agent that changed it.
- **Progress.** Shows what you have reviewed and what is left.
- **Marks.** Comment on any line, and go through your comments with the agent later.

### Map

The whole repository on one screen, as a grid of files or functions. Press <kbd>2</kbd> to open it.

- **Size.** Shows which files and functions are too large.
- **Test coverage.** Shows which code the tests do not run.
- **Suggestions.** The agent can read the same map and suggest what to fix.

## Commands

| In the terminal | |
|---|---|
| `diffmage` | Local changes |
| `diffmage review [base]` | This branch, as it would be merged |
| `diffmage pr 125` | A GitHub pull request; needs `gh` |
| `diffmage show HEAD` | A commit, with the explanations it was made with |
| `diffmage browse` | Any file |
| `diffmage --sample` | Invented data, to look around |
| `diffmage data` | What is stored; `diffmage forget` deletes it for this repository |
| `diffmage setup claude --remove` | Disconnect the agent |

| In Claude Code | In Codex | |
|---|---|---|
| `/diffmage:on` | `diffmage-on` | Explain changes in this session |
| `/diffmage:off` | `diffmage-off` | Stop |
| `/diffmage:explain [files or PR]` | `diffmage-explain` | Explain now |
| `/diffmage:marks [file, folder or PR]` | `diffmage-marks` | Go through your marks |
| `/diffmage:messages` | `diffmage-messages` | Propose commit messages for what you reviewed |
| `/diffmage:map [map, file or folder]` | `diffmage-map` | Read the Map and suggest what to fix |

In Codex, trust the hooks once with `/hooks`.

## Good to know

- Explanations and marks are kept in `~/.local/share/diffmage`, not in your repository.
- An explanation is the agent's own word; nothing checks it. When the agent gives no reason, *diffmage* says
  "Reason unknown."
- Agents cannot mark code reviewed, clear marks or commit through *diffmage*.
- Commit messages are suggested only when you ask. The staged diff, recent commit subjects and recorded explanations
  then go to `claude -p`. Set `suggest = ""` under `[commit]` to turn this off.
- Of files encrypted with git-crypt, only the names are sent. With `decrypt = "code"`, source code is sent too, with its
  explanations; documents, data and unknown file types are not. Known kinds of secret are removed from that code, but
  other private data in it is not recognised.

## Settings

All optional, in `~/.config/diffmage/config.toml`:

```toml
[explain]
detail      = "normal"     # brief | normal | deep
granularity = "block"      # function | block | fine
scope       = "changed"    # changed | context
what_lines  = 1
how_lines   = 3
why_lines   = 3
when        = "turn-end"   # turn-end | on-request

[view]
comments = "full"          # full | one-line | hidden
color    = "magenta"
wrap     = true

[activate]
always = ["~/work/app"]    # sessions here start activated

[commit]
decrypt = "none"           # none | code: git-crypt files that suggestions may read

[review]
base = "origin/develop"    # default: origin's main, else main or master

[keys]
down = "j,down"            # all names: KEYS in src/diffmage/config.py
```

## Development

```sh
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run pyright
```

## Licence

*diffmage* is free software under the [MIT licence](LICENSE), made by [Martynas Jocius](https://jocius.net).

https://diffmage.dev
