# dircleaner catalog

The full list of what `scripts/clean.py` detects, per category and ecosystem, and the
rules that keep it from flagging things that only look like junk.

Category ids (used with `--only`): `os`, `caches`, `deps`, `build`, `editor`, `logs`,
`empty`. Report-only categories: `tracked-ignored`, `large`, `duplicates`.

## How every item is judged

| Git status | Action in the plan | Verdict effect |
|---|---|---|
| tracked (published) | `git-rm-cached`: print `git rm --cached`, never move | BLOCK for `os`, `caches`, `deps`, `build`; WARN for the rest |
| untracked, not ignored (would be published by `git add -A`) | `move` | WARN |
| ignored | `keep` (or `move` with `--include-ignored`) | none (info) |
| no git repository | `move`, counted as untracked | WARN |

A directory counts as tracked when any file inside it is tracked; the plan shows how many.
Directories git reports as entirely ignored are not scanned at all unless you pass
`--include-ignored`, which keeps big ignored data folders fast and quiet.

## OS junk (`os`)

| Pattern | Kind | Notes |
|---|---|---|
| `.DS_Store` | file | macOS Finder metadata, matched case-insensitively |
| `._*` | file | AppleDouble resource forks on non-Apple filesystems |
| `Thumbs.db`, `ehthumbs.db` | file | Windows thumbnail cache, case-insensitive |
| `desktop.ini` | file | Windows folder settings, case-insensitive |
| `Icon\r` | file | macOS custom folder icon |
| `$RECYCLE.BIN/` | dir | Windows recycle bin on removable drives |
| `.Spotlight-V100/`, `.Trashes/`, `.fseventsd/`, `.TemporaryItems/` | dir | macOS volume metadata |

## Caches (`caches`)

| Pattern | Ecosystem |
|---|---|
| `__pycache__/`, `*.pyc`, `*.pyo` | Python |
| `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.hypothesis/` | Python tools |
| `.tox/`, `.nox/` | Python test runners |
| `.ipynb_checkpoints/` | Jupyter |
| `.parcel-cache/`, `.turbo/`, `.sass-cache/` | JavaScript bundlers and build tools |
| `.eslintcache`, `.stylelintcache` | JavaScript linters |
| `.cache/` | generic tool cache (Gatsby, Vite, pre-commit inside a project, ...) |

## Dependencies and environments (`deps`)

| Pattern | Condition |
|---|---|
| `node_modules/`, `bower_components/`, `jspm_packages/` | always |
| `.venv/`, `venv/` | always |
| any directory with `pyvenv.cfg` or `conda-meta/` | always; this is how `env/`, `myenv/`, `.env3/` are found |
| `env/` | **only** if it contains `pyvenv.cfg`; otherwise it is usually configuration |
| `vendor/` | **only** Composer (`vendor/autoload.php` next to `composer.json`) |
| `vendor/bundle/` | **only** Bundler (a `Gemfile` next to `vendor/`) |

Not flagged on purpose: Go `vendor/` (committed vendoring is a deliberate Go workflow),
Yarn `.yarn/cache` (zero-install repositories commit it), CocoaPods `Pods/`.

## Build output (`build`)

| Pattern | Condition | Ecosystem |
|---|---|---|
| `*.egg-info/`, `.eggs/` | always | Python packaging |
| `dist/`, `build/` | a project manifest next to it (`pyproject.toml`, `setup.py`, `setup.cfg`, `package.json`, `CMakeLists.txt`, `Makefile`, Gradle, `meson.build`, `pubspec.yaml`, `Cargo.toml`, `pom.xml`, `build.sbt`, `angular.json`, `tsconfig.json`, `*.csproj`, `*.sln`) | many |
| `out/` | `package.json`, Gradle, Maven, Next.js config or an IntelliJ `*.iml` next to it | Next.js export, IntelliJ, Gradle |
| `target/` | `Cargo.toml`, `pom.xml` or `build.sbt` next to it | Rust, Maven, sbt |
| `coverage/` | contains `lcov.info`, `coverage-final.json`, `lcov-report/`, `clover.xml` or `coverage-summary.json` | JavaScript coverage |
| `htmlcov/`, `.coverage`, `.coverage.*` | always | coverage.py |
| `.next/`, `.nuxt/`, `.svelte-kit/` | always | JavaScript frameworks |
| `.nyc_output/` | always | nyc |
| `*.tsbuildinfo` | always | TypeScript incremental builds |
| `_build/` | `conf.py` or `Makefile` next to it | Sphinx |

`dist/`, `build/`, `out/`, `coverage/` and `_build/` are **generic names**. When one is
tracked, it is WARN, not BLOCK, with a note to confirm it really is build output: some
projects commit them on purpose (electron-builder keeps icons in `build/`, docs sites
publish `out/`). A tracked generic directory that `.gitignore` already matches is
BLOCK, because then it is clearly a mistake. `dist/` next to `action.yml` is a
GitHub Action bundle that must be committed, so it is report-only.

## Editor and temp files (`editor`)

| Pattern | Notes |
|---|---|
| `*.swp`, `*.swo` | Vim swap files |
| `*~` | Emacs/Vim backups |
| `.idea/` | JetBrains; teams sometimes share `codeStyles/` or run configurations, so check before untracking |
| `.vscode/` | see below |
| `*.tmp`, `*.temp` | temp files |
| `*.orig`, `*.rej` | merge and patch leftovers |
| `*.bak` | backups |
| `.~lock.*#`, `~$*` | LibreOffice and Microsoft Office lock files |

`.vscode/` is handled file by file. Shared files (`extensions.json`, `launch.json`,
`tasks.json`, `settings.json`, `c_cpp_properties.json`, `mcp.json`, `*.code-snippets`)
are **report-only**: the plan lists them and never moves them. `settings.json` that
contains a local user path (`/Users/<name>`, `/home/<name>`, `C:\Users\<name>`) is
marked as personal (WARN). Anything else in `.vscode/` (caches, logs, IntelliSense
databases) can be moved.

## Logs and dumps (`logs`)

| Pattern | Notes |
|---|---|
| `*.log` | case-insensitive |
| `npm-debug.log*`, `yarn-debug.log*`, `yarn-error.log*`, `pnpm-debug.log*`, `lerna-debug.log*` | package managers |
| `hs_err_pid*.log` | JVM crash logs |
| `core`, `core.<pid>` | **only** if the file is an ELF core (`ET_CORE`) or a Mach-O core (`MH_CORE`); a text file or package named `core` is ignored |

Logs and editor files inside a test or fixture directory (`test`, `tests`, `testdata`,
`fixtures`, `__fixtures__`, `__snapshots__`, `samples`, `examples`) are report-only:
they are often test data.

## Report-only categories

| Category | What | Fix |
|---|---|---|
| `empty` | directories with no entries at all | git never publishes them, so in a git repository they are info; outside git they are WARN and movable |
| `tracked-ignored` | tracked files that match `.gitignore` | still published; `git rm --cached -- <path>` |
| `large` | published files above `--large-mb` (default 10 MB) | Git LFS, a release asset, or `.gitignore` |
| `duplicates` | published files of 1 KB or more with the same SHA-256 | decide by hand; never moved |

## `.gitignore` gaps

An entry is a gap when no `.gitignore` inside the repository covers it. Global excludes
(`core.excludesFile`) and `.git/info/exclude` do not count, because they are not
published and other contributors do not have them. The check asks git itself
(`git check-ignore -v --no-index`), so negations and nested `.gitignore` files are
handled; outside a git repository the root `.gitignore` is matched textually.

Required gaps make the verdict WARN; recommended ones are only suggestions.

| Stack | Detected by | Required | Recommended |
|---|---|---|---|
| Junk found in the plan | any untracked or tracked item | its entry, e.g. `.DS_Store`, `node_modules/` | |
| Python | `*.py`, `requirements.txt`, `Pipfile` | `__pycache__/`, `*.py[cod]` | `.venv/`, `.pytest_cache/` |
| Python package | `pyproject.toml`, `setup.py`, `setup.cfg` | as Python | `dist/`, `build/`, `*.egg-info/` |
| Node | `package.json` | `node_modules/` | `dist/`, `npm-debug.log*` |
| Rust | `Cargo.toml` | `target/` | |
| Maven | `pom.xml` | `target/` | |
| Gradle | `build.gradle(.kts)`, `settings.gradle(.kts)` | `.gradle/`, `build/` | |
| Jupyter | `*.ipynb` | `.ipynb_checkpoints/` | |
| Next.js | `next.config.*` | `.next/` | `out/` |
| Every repository | | | `.DS_Store`, `Thumbs.db` |

Stack entries are checked relative to the shallowest manifest, so a Rust crate in
`crates/app/` is checked for `crates/app/target/`.

## Hard limits of `--apply`

- Moves only items whose action is `move` and whose category was approved.
- Moves into `<system temp>/dircleaner-<repo>-<timestamp>-<random>/files/<original path>`
  with a `dircleaner-manifest.json`; `--restore <folder>` puts everything back and never
  overwrites a path that exists again.
- Never touches `.git`, never enters a nested repository, never moves a directory that
  contains a `.git`.
- Never follows a symlink: symlinks are not scanned and not moved (the stats count them,
  and how many point outside the repository).
- Re-checks each path before moving it: it must still exist, not be a symlink, resolve
  inside the repository, and not be tracked.
