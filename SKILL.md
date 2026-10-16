---
name: dircleaner
description: Find and safely remove junk from a repository before it is published, such as OS files, caches, dependency folders, virtual environments, build output, editor and temp files, logs, empty folders, tracked files that should be git-ignored, and .gitignore gaps. Use before making a repo public, pushing to a new remote, packaging or releasing, when the user asks to "clean up the repo", "remove junk/cache files", "what should not be committed", or invokes /dircleaner. Dry run by default; it moves items to a recoverable temp folder only after approval and never deletes.
---

# dircleaner: pre-publish junk cleanup

A published repository should contain the project, not `node_modules`, a 400 MB
`.venv`, `__pycache__`, `.DS_Store` files and somebody's editor settings. Once junk is
committed it stays in every clone. This skill finds it, explains what is actually
published, and cleans only what the user approves, in a way that can be undone.

## Hard rules

- The first run is always a dry run. Never pass `--apply` before the user has seen the
  plan and approved specific categories.
- Never delete. `--apply` moves items to a timestamped folder in the system temp
  directory and prints its path. Do not use `rm`, `rm -rf`, `git clean` or `del`
  instead, not even for "obvious" junk.
- Never touch `.git`, and never untrack or move tracked files on your own. For tracked
  junk, propose `git rm --cached` plus `.gitignore` entries and run them only after
  approval.
- **In a shared repository** (other contributors, a team or upstream project, a repo the
  user says is not only theirs), **only report**: no `--apply`, no `git rm`, no
  `.gitignore` edits. Give the plan and the commands, and let the owners decide.
- Moving a dependency folder or a virtual environment breaks the local setup until it
  is reinstalled. Say so when the user approves `deps`.

## Workflow

### 1. Dry run

The script lives in this skill's folder: `scripts/clean.py` (standard library only,
Python 3.8+). On Windows use `py -3` instead of `python3`.

```bash
python3 <skill-dir>/scripts/clean.py <repo> --json
python3 <skill-dir>/scripts/clean.py <repo> --gitignore     # human-readable plan plus .gitignore suggestions
```

The plan groups items by category and gives each one a size, a git status and an
action:

| Status | Meaning | Action |
|---|---|---|
| `tracked` | committed, so it is published | `git-rm-cached`: never moved; the command is printed |
| `untracked` | not committed, not ignored: `git add -A` would publish it | `move` |
| `ignored` | covered by `.gitignore`, not published | `keep` (cleaned only with `--include-ignored`) |

Report-only items (`report`): duplicates, large files, shared `.vscode` files,
fixture-looking logs, a GitHub Action `dist/`. Outside a git repository everything
counts as untracked.

See `references/catalog.md` for every pattern, the conditions that keep `env/`,
`vendor/`, `build/`, `dist/`, `out/`, `target/` and `core` from being false positives,
and the `.gitignore` stack rules.

### 2. Show the plan

Show a short table, largest and most severe first, and keep the full list for the
JSON:

```
| Category | Items | Size | Status | Action |
|---|---|---|---|---|
| deps | node_modules/ | 148.8 MB | untracked | move |
| os | 12 x .DS_Store | 72 KB | 3 tracked, 9 untracked | git rm --cached / move |
| caches | 13 x __pycache__/ | 4.0 MB | ignored | keep |
```

Then say, in one or two lines each:

- what is **published right now** (tracked junk) and the `git rm --cached` commands;
- the required `.gitignore` gaps, with the suggested entries;
- report-only findings worth a decision (large files, personal `.vscode/settings.json`,
  duplicate files, tracked build folders with generic names that may be intentional).

### 3. Ask which categories to clean

Ask the user which categories to clean (`os`, `caches`, `deps`, `build`, `editor`,
`logs`, `empty`). Default suggestion: `os,caches,editor,logs`, because they are
always safe. Ask separately about `deps` and `build`, because moving them affects the
local setup. Mention git-ignored items only if the user wants a fully clean folder
(for example before zipping it); they need `--include-ignored`.

### 4. Apply only the approved categories

```bash
python3 <skill-dir>/scripts/clean.py <repo> --apply --only os,caches
```

`--apply` refuses to run without `--only <categories>` or `--yes` (all cleanable
categories); prefer `--only` with exactly what the user approved. Give the user the
temp folder path from the output and the restore command:

```bash
python3 <skill-dir>/scripts/clean.py --restore <temp-folder>
```

The temp folder is outside the repository and may be emptied by the OS later, so tell
the user to restore anything they need soon.

### 5. Tracked junk and `.gitignore`, after approval

For tracked junk, propose both steps together and run them only after the user says yes:

1. the `git rm --cached` commands from the plan (files stay on disk, they are only
   untracked; the removal shows up in the next commit);
2. the `.gitignore` entries from `--gitignore` (add them with an edit, keep the
   existing file and its order; group them under a short comment).

Do not commit unless the user asks. Remind them that untracking does not remove the
files from **history**; if a tracked file contained secrets, hand over to `leakscan`.

### 6. Confirm

Run the dry run again and check that the approved categories are gone and the verdict
changed as expected.

### 7. Report

```
## dircleaner report
Scope: <repo>, git: yes/no
| Category | Found | Cleaned | Left | Why left |
|---|---|---|---|---|
...
Moved to: <temp folder> (restore: clean.py --restore <temp folder>)
Untracked with git rm --cached: <n> | .gitignore entries added: <list>
DIRCLEANER: BLOCK|WARN|CLEAN items=<n> size=<MB> tracked_junk=<n>
```

## Verdict contract

The last line of the script's text output, and the last line of your report, is the
verdict. Other skills (for example the `preflight` pre-publish orchestrator) read it,
so keep its format exactly:

```
DIRCLEANER: BLOCK|WARN|CLEAN items=<n> size=<MB> tracked_junk=<n>
```

- **BLOCK** (exit 2): OS junk, caches, dependencies, environments or build output are
  **tracked** by git, so they would be published. Tracked generic folder names
  (`build/`, `dist/`, `out/`, `coverage/`) are WARN unless `.gitignore` already matches
  them.
- **WARN** (exit 1): untracked junk that `git add -A` would publish, other tracked junk
  (logs, editor files, files that match `.gitignore`), required `.gitignore` gaps,
  large files, or a personal `.vscode/settings.json`.
- **CLEAN** (exit 0): nothing published or publishable. Git-ignored junk, duplicates and
  empty folders inside a git repository do not affect the verdict.
- Exit 3: usage or runtime error, including `--apply` without `--only`/`--yes`.

`items` counts the items that affect the verdict and `size` is their total in MB, with
one decimal. `tracked_junk` counts the items that need `git rm --cached`. After
`--apply` the script prints the verdict of the state after cleaning.

If you only reported (shared repository, or the user declined), the verdict stays the
one from the dry run.
