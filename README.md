# dircleaner

**Pre-publish junk cleanup for Claude Code and other agents that read `SKILL.md`.**

Before you publish a repository, `dircleaner` finds what should not be in it: OS
files, caches, `node_modules` and virtual environments, build output, editor and temp
files, logs, empty folders, tracked files that `.gitignore` already excludes, and
`.gitignore` gaps for your stack. For each item it tells you whether it is **tracked**
(already published), **untracked** (would be published by `git add -A`) or **ignored**.

It never deletes anything. The default is a dry run; cleaning moves items into a
timestamped folder in the system temp directory, and one command restores them. It
never touches `.git`, never moves tracked files (it gives you the `git rm --cached`
command instead) and never follows symlinks.

## What it finds

| Category | Examples |
|---|---|
| OS junk | `.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`, `$RECYCLE.BIN` |
| Caches | `__pycache__`, `*.pyc`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.ipynb_checkpoints`, `.parcel-cache`, `.eslintcache`, `.cache` |
| Dependencies and environments | `node_modules`, `.venv`, `venv`, any folder with `pyvenv.cfg` (so `env/` only when it really is a virtualenv), Composer `vendor/`, Bundler `vendor/bundle` |
| Build output | `dist`, `build`, `out` (only next to a project manifest), `*.egg-info`, `.next`, `target` (Rust/Maven), `coverage`, `htmlcov`, `.coverage` |
| Editor and temp files | `*.swp`, `*~`, `.idea`, personal `.vscode` files, `*.tmp`, `*.orig`, `*.rej`, `*.bak` |
| Logs and dumps | `*.log`, `npm-debug.log*`, real `core` dumps (checked by file header) |
| Report only | empty folders, duplicate files, large files, tracked files matching `.gitignore` |

Shared `.vscode` files (`extensions.json`, `launch.json`, `settings.json`, ...) are
reported, never moved. Go `vendor/`, a GitHub Action's committed `dist/` and logs inside
test fixture folders are not treated as junk. The full catalog, with the rules that
avoid false positives, is in [`references/catalog.md`](references/catalog.md).

The agent then shows you the plan as a short table, asks which categories to clean,
cleans only those, proposes `git rm --cached` and `.gitignore` entries for tracked junk,
and runs them only after you approve. In a shared repository it only reports.

## Install

The repository root is the skill folder.

macOS / Linux:

```bash
git clone https://github.com/Yukseltt/dircleaner.git ~/.claude/skills/dircleaner
```

Windows (PowerShell):

```powershell
git clone https://github.com/Yukseltt/dircleaner.git "$env:USERPROFILE\.claude\skills\dircleaner"
```

Requires Python 3.8+ and git. No other dependencies. It also works on folders that are
not git repositories.

Update:

```bash
git -C ~/.claude/skills/dircleaner pull
```

## Usage

In Claude Code:

```
/dircleaner
/dircleaner ~/projects/my-app
```

It also triggers when you ask to clean up a repository or what should not be committed.

The script also works on its own (use `py -3` instead of `python3` on Windows):

```bash
python3 ~/.claude/skills/dircleaner/scripts/clean.py .                    # dry run: the plan
python3 ~/.claude/skills/dircleaner/scripts/clean.py . --json             # the plan as JSON
python3 ~/.claude/skills/dircleaner/scripts/clean.py . --gitignore        # plus suggested .gitignore lines
python3 ~/.claude/skills/dircleaner/scripts/clean.py . --apply --only os,caches
python3 ~/.claude/skills/dircleaner/scripts/clean.py --restore <temp folder printed by --apply>
```

- `--apply` needs `--only <categories>` or `--yes` (all cleanable categories).
  Categories: `os`, `caches`, `deps`, `build`, `editor`, `logs`, `empty`.
- Git-ignored items are listed but kept; `--include-ignored` also scans ignored folders
  and lets `--apply` move ignored junk (useful before zipping a folder).
- `--large-mb <n>` sets the large-file threshold (default 10).
- `--gitignore` only prints. Nothing is ever written to `.gitignore` by the script.

Exit codes: `0` clean, `1` warn, `2` block, `3` error. The last line of the text output
is `DIRCLEANER: <verdict> items=<n> size=<MB> tracked_junk=<n>`, easy to use in CI or
from another skill.

- **BLOCK**: OS junk, caches, dependencies, environments or build output are tracked by git.
- **WARN**: untracked junk, other tracked junk, required `.gitignore` gaps or large files.
- **CLEAN**: nothing published or publishable; ignored junk does not count.

Example output:

```
dircleaner plan for my-app  (git: yes)

== OS junk [os]  2 item(s), 11.7 KB
  BLOCK tracked          5.9 KB  docs/.DS_Store  [git-rm-cached]
  WARN  untracked        5.9 KB  .DS_Store  [move]

== Caches [caches]  1 item(s), 39.1 KB
  WARN  untracked       39.1 KB  src/__pycache__/  [move]

== Dependencies and environments [deps]  2 item(s), 3.3 MB
  WARN  untracked      488.3 KB  .venv/  [move]
  INFO  ignored          2.9 MB  node_modules/  [keep]

== Logs and dumps [logs]  1 item(s), 2.0 KB
  WARN  untracked        2.0 KB  npm-debug.log  [move]

tracked junk is published; untrack it (files stay on disk), then add .gitignore entries:
  git rm --cached -- docs/.DS_Store

suggested .gitignore additions (not written; add them after review):
  *.py[cod]              # python project
  .DS_Store              # found .DS_Store
  .venv/                 # found .venv/
  __pycache__/           # found src/__pycache__/
  npm-debug.log*         # found npm-debug.log
  .pytest_cache/         # python project (recommended)
  Thumbs.db              # common OS junk (recommended)
  dist/                  # node project (recommended)
DIRCLEANER: BLOCK items=5 size=0.5 tracked_junk=1
```

## Recovering cleaned items

`--apply` prints the temp folder it moved items into, for example
`/tmp/dircleaner-my-app-20260101-120000-ab12cd34`. Inside are the items under their
original paths and a `dircleaner-manifest.json`. `--restore <folder>` moves everything
back and skips any path that exists again. The system may empty its temp directory
after a reboot or a few days, so restore soon if you need something back.

## Field results

Dry runs on four real repositories (cleaning was tested only on temporary copies):

| Target | Verdict | Findings |
|---|---|---|
| Skill repository, Markdown only | CLEAN | Nothing; one recommended `.gitignore` line |
| Skill repository, Python script and tests | CLEAN | Nothing; three recommended `.gitignore` lines |
| Shared Python + JavaScript web project | CLEAN | 16 ignored items, about 570 MB (`.venv` 418 MB, `node_modules` 149 MB, 13 cache folders, a frontend `dist/`), all correctly ignored and kept. On a copy, `--apply --include-ignored` moved 15 items (154 MB) and `--restore` brought back an identical tree |
| Personal Markdown notes vault | WARN | 1 tracked file that `.gitignore` already excludes (`git rm --cached` proposed), 4 groups of duplicate notes (report only), 1 ignored `.DS_Store` |

The first version recommended up to ten `.gitignore` lines for a two-file Python
script. Recommendations are now tied to evidence: packaging entries (`dist/`,
`build/`, `*.egg-info/`) only appear when there is a `pyproject.toml` or `setup.py`.
Directories that git reports as entirely ignored are skipped by default, which kept
the vault scan under a second.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
```

## Files

- `SKILL.md`: the workflow the agent follows
- `scripts/clean.py`: the scanner and safe mover (standard library only)
- `references/catalog.md`: every pattern per ecosystem and the false-positive rules
- `tests/test_clean.py`: tests on temporary directories and git repositories

## License

MIT
