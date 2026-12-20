[English](README.md) | [日本語](README.ja.md)

# live-board

live-board is a local progress board for people who run multiple AI coding agents—such as Antigravity and Claude Code—in parallel across projects.

When several sessions run at once, checking across windows and conversations to see which agent is active, which task is waiting for your answer, and what is blocked takes effort. Copying tasks into a separate tracker adds even more overhead.

live-board brings together read-only Antigravity session tracking, Claude Code plugin hook records, and your existing YAML backlogs and WBS (`wbs.json`) files on one local board. Antigravity and Claude Code sessions working in the same folder are automatically merged into a single project, and the UI updates via SSE within about a second. Everything stays on your machine with no external telemetry. Open it in any browser or in the browser pane next to the chat in the Claude Code desktop app. The UI text is in Japanese.

![live-board demo](assets/demo.gif)

## Highlights (v0.3.0)

- **Antigravity session tracking (read-only)**: The `antigravity-sessions` adapter reads Antigravity's local `conversation_summaries.db` in read-only mode along with session transcripts and background task logs. It shows parent/child/subagent hierarchy, status (running, waiting for your answer, waiting on child agents, idle, completed, canceled), and live tool or background task activity.
- **Claude Code hooks integration**: The plugin's hooks automatically record each Claude Code session's task list, the first 120 characters of the latest prompt, and whether it is waiting for your input, grouping sessions by working folder (Git root). Sessions sharing a folder with Antigravity merge into one project automatically.
- **Cross-project Kanban (`#for-you?tab=board`)**: View tasks across all projects on one Kanban board with dynamic `Group by` swimlanes and an expandable right side drawer, plus the personal `#for-you` view for in-progress and owner-waiting tasks.
- **Multi-select AND quick filters**: Combine keyword search with independent status pills (`進行中のみ` / `自分待ちのみ` / `ブロックのみ`) and multi-select agent chips (`Antigravity` / `Claude` / `Codex` / `計画台帳`). Selecting execution agents together with `計画台帳` scopes plan-ledger tasks to projects linked to those agents.
- **YAML backlog & WBS (`wbs.json`) support**: Add existing `winsmux-backlog` YAML files and schema 1 `wbs-cards` JSON files alongside live agent sessions. Supports optional file-count progress, running job activity (`activity_dir`), and optional GitHub PR/CI status via authenticated `gh`.
- **Local-only with live SSE updates**: A Python server listens only on `127.0.0.1` and polls source files every second. On read errors, it keeps the last good snapshot and surfaces source age, stale/connection warnings, and validation errors.

### Views

- For You (cross-project Kanban `#for-you?tab=board`, plus in-progress and owner-waiting lists)
- Project directory
- Per project: Overview, Timeline, Backlog, Board, List, and Releases

## How it works

- **Antigravity (`antigravity-sessions`)**: Opens `conversation_summaries.db` inside the configured Antigravity data folder in read-only mode (`mode=ro`, `PRAGMA query_only = ON`) and inspects `brain/<conversation_id>/.system_generated/` for transcripts, background tasks, and undelivered messages. Active sessions and sessions modified within the last 48 hours (configurable via `retention_hours`) are shown.
- **Claude Code (`claude-sessions`)**: Plugin hooks write each session to `${CLAUDE_PLUGIN_DATA}/sessions`—capturing the desktop app's plan tool or CLI task tools, the first 120 characters of the latest prompt, and waiting-for-user status. Models without a CLI task list tool show their latest prompt. Records within 7 days (ended sessions within 1 day) are grouped into one project per working folder.
- **Backlog / WBS (`winsmux-backlog` / `wbs-cards`)**: `winsmux-backlog` reads YAML through a trusted local `build_py` module; `wbs-cards` reads schema 1 WBS JSON with `cards` and `done_hidden`.
- **WBS states**: `p-run` (in progress), `p-hold` (not started), `p-wait` (waiting), and `p-owner` (waiting for the owner). Legacy `p-sora` is accepted as `p-owner` with a warning; unknown values display as not started with a warning. Complete a WBS card by removing it from `cards` and incrementing `done_hidden` (`status: "done"` is unsupported).
- **Card description history**: Tracks card description age and the oldest in-progress description (age alone does not trigger a warning). Saved in `tmp/card-history.json` next to the resolved config file (`${CLAUDE_PLUGIN_DATA}/tmp/card-history.json` for plugin use) so it survives restarts and plugin updates. Override with `--history PATH`.

## Install & Run

You need Python 3.13+, PyYAML in the server's Python environment, and a browser. If PyYAML is missing, run:

```sh
python -m pip install pyyaml
```

### Option 1: Run from a clone (Antigravity / multi-agent / standalone)

To monitor Antigravity sessions alongside Claude Code or local backlogs/WBS files, clone the repository and prepare a local config:

```sh
git clone https://github.com/Sora-bluesky/live-board.git
cd live-board
python -c "import shutil; shutil.copyfile('projects.example.json', 'projects.local.json')"
```

Replace the example paths in `projects.local.json` with your real absolute paths, remove unused entries, and start the server:

```sh
python skills/live-board/scripts/server.py --config projects.local.json --port 8795
```

Open <http://127.0.0.1:8795/> in your browser. Stop with `Ctrl+C`. Always pass `--config`; `projects.local.json` is ignored by Git.

### Option 2: Install as a Claude Code plugin

For automatic Claude Code session recording and chat-driven board management:

```sh
claude plugin marketplace add Sora-bluesky/live-board
claude plugin install live-board@live-board
```

Then ask Claude Code to open and manage the board:

- "Open live-board."
- "Add the project at C:/work/alpha with its .claude/local/wbs/wbs.json to the board."
- "Remove the configured project alpha from the board."
- "Hide the automatic folder C:/work/alpha from the board."

The plugin records Claude Code sessions automatically and shows one board project per working folder (Git root inside a repository). The [skill](skills/live-board/SKILL.md) creates `${CLAUDE_PLUGIN_DATA}/projects.json` with a session source if missing and manages additional sources and hidden folders there. For a config from v0.1.0, the skill asks before adding the session source if missing. This folder survives plugin updates (`${CLAUDE_PLUGIN_DATA}` is a skill-body substitution, not a shell environment variable). Config changes require a board restart; Claude restarts a board it started and checks `/healthz`.

You can also add an `antigravity-sessions` entry to the same `${CLAUDE_PLUGIN_DATA}/projects.json` to track Antigravity and Claude Code together under the plugin setup.

## Configuration

[projects.example.json](projects.example.json) has a top-level `projects` array. Each entry supports these keys:

| Key | Meaning |
| --- | --- |
| `id` | Unique project identifier. |
| `name` | Display name. |
| `adapter` | `antigravity-sessions`, `claude-sessions`, `winsmux-backlog`, or `wbs-cards`. |
| `source` | Absolute path to the Antigravity data folder, Claude sessions folder, YAML backlog, or WBS JSON. |
| `hidden` | Optional array of absolute folder paths to hide; supported by `antigravity-sessions` and `claude-sessions`. Paths use the same normalization as session grouping (case-insensitive on Windows). |
| `retention_hours` | Optional positive number of hours to keep recent sessions visible (default `48`); `antigravity-sessions` only. |
| `agent` | Optional agent name (e.g., `Antigravity`, `Claude`, `Codex`) to associate a plan ledger (`wbs-cards` / `winsmux-backlog`) with when combining agent chips and `計画台帳`. |
| `build_py` | Absolute path to a trusted local Python module; required by `winsmux-backlog`. |
| `github_repo` | Optional GitHub repository in `owner/name` form for PR status. |
| `activity_dir` | Optional absolute path to a folder of job activity files; supported by `winsmux-backlog` and `wbs-cards`. |

For PR status on `winsmux-backlog`, authenticate `gh`, set `github_repo`, and add `pr: 6` or `pr: [6, 7]` to YAML tasks. Keep private configs and activity files out of commits.

## Writing cards

- Keep the title (`text` in WBS, `title` in winsmux-backlog) to the work's name, within 40 characters as counted by Python `len`. Put background, numbers and PR references in `note`.
- Keep WBS `label` to a short badge of 12 characters or fewer; put sentences in `note`.
- Write WBS `status` as exactly one of these four strings: `p-run` (in progress), `p-hold` (not started), `p-wait` (waiting), `p-owner` (waiting for the owner).
- Legacy `p-sora` and `ball: true` keep their meaning but warn; write `status: "p-owner"` instead. `ball` is optional and defaults to `false`; when present, it must be a boolean.
- WBS card keys are `code`, `section`, `text`, `note`, `status`, `label`, `ball`, `progress`; top-level keys are `schema`, `lane`, `repo`, `handoff`, `generated_at`, `done_hidden`, `cards`. Other keys warn that their content belongs in `note` because the board does not show them.

These writing warnings still allow the card to load. The WBS checker and optional hook report them too; `check_wbs.py` exits 1 on any warning.

## Optional WBS check hook

Validate a WBS file with `python skills/live-board/scripts/tools/check_wbs.py /absolute/path/to/wbs.json` from the clone root. It exits with 0 on success and 1 on errors or warnings; WBS-only validation needs no PyYAML.
The optional Claude Code `PostToolUse` hook is `skills/live-board/scripts/tools/wbs_hook.py`. It checks existing files named `wbs.json` and reports problems to Claude.
It is not registered automatically. Ask the skill for registration instructions if you want it.

## What it does not do & security notes

- It never writes to source files, task statuses, or Antigravity's database, and does not replace a task tracker. Its own card history is stored separately.
- No data is sent externally except optional GitHub reads through `gh`; credentials stay with `gh`.
- live-board is meant for single-user machines. While the board runs, other local accounts can read what it shows, including recorded prompt beginnings and task names, so do not run it on shared machines with private projects. Common token and password shapes are masked before saving/displaying, but other sensitive text is not, so do not paste secrets at the start of a prompt on shared machines.
- `build_py` executes local Python code with the server process's permissions. Use only trusted files; the board does not sandbox that script.

## Development

Use Node.js 24 for JavaScript tests. Run from the repository root:

```sh
python -m unittest discover -s tests -t .
node tests/test_app.cjs
node tests/test_app.cjs layout
```

The third command is optional and needs Playwright and Chromium. Existing installations can be selected with `PLAYWRIGHT_MODULE` and `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH`. Tests use local fixtures and a fake `gh`, without contacting GitHub.

## License

MIT. See [LICENSE](LICENSE).
