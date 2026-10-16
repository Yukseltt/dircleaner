#!/usr/bin/env python3
"""dircleaner: find junk in a repository before it is published, and move it out safely.

Standard library only, Python 3.8+, macOS / Linux / Windows.

The default is a dry run that prints a plan. `--apply` needs `--yes` or `--only <categories>`
and never deletes: it moves items into a timestamped folder in the system temp directory,
so everything can be restored with `--restore <folder>`. It never touches `.git`, never
moves tracked files (it prints the `git rm --cached` command instead) and never follows
symlinks.

Exit codes: 0 CLEAN, 1 WARN, 2 BLOCK, 3 usage or runtime error.
"""

import argparse
import bisect
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

CATEGORIES = [
    ("os", "OS junk"),
    ("caches", "Caches"),
    ("deps", "Dependencies and environments"),
    ("build", "Build output"),
    ("editor", "Editor and temp files"),
    ("logs", "Logs and dumps"),
    ("empty", "Empty directories"),
    ("tracked-ignored", "Tracked but git-ignored"),
    ("large", "Large files"),
    ("duplicates", "Duplicate files"),
]
TITLES = dict(CATEGORIES)
CLEANABLE = {"os", "caches", "deps", "build", "editor", "logs", "empty"}
BLOCKING = {"os", "caches", "deps", "build"}
BLOCK, WARN, INFO = "block", "warn", "info"
MOVE, GIT_RM, REPORT, KEEP = "move", "git-rm-cached", "report", "keep"

MANIFESTS = {
    "pyproject.toml", "setup.py", "setup.cfg", "package.json", "CMakeLists.txt", "Makefile",
    "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "meson.build",
    "pubspec.yaml", "Cargo.toml", "pom.xml", "build.sbt", "angular.json", "tsconfig.json",
}
FIXTURE_DIRS = {"test", "tests", "testdata", "test_data", "fixtures", "__fixtures__", "__snapshots__",
                "samples", "examples", "testing"}
LOCAL_PATH = re.compile(r"(?:/Users/|/home/|[A-Za-z]:[\\/]{1,2}Users[\\/]{1,2})[A-Za-z0-9._\-]+")
DUP_MIN_BYTES = 1024
MAX_LIST = 15
MANIFEST_NAME = "dircleaner-manifest.json"


def nfc(text):
    return unicodedata.normalize("NFC", text)


# --- directory rules -------------------------------------------------------------------------
# Each check gets (abs_path, sibling_names, child_names) and returns True when the directory
# is junk. "generic" names are common words that are sometimes committed on purpose.

def _always(path, siblings, children):
    return True


def _has_manifest(path, siblings, children):
    return bool(MANIFESTS & siblings) or any(s.endswith((".csproj", ".sln")) for s in siblings)


def _out_dir(path, siblings, children):
    return bool({"package.json", "build.gradle", "build.gradle.kts", "pom.xml", "next.config.js",
                 "next.config.mjs", "next.config.ts"} & siblings) or any(s.endswith(".iml") for s in siblings)


def _rust_or_jvm_target(path, siblings, children):
    return bool({"Cargo.toml", "pom.xml", "build.sbt"} & siblings)


def _coverage_report(path, siblings, children):
    return bool({"lcov.info", "coverage-final.json", "lcov-report", "clover.xml", "coverage-summary.json"} & children)


def _sphinx_build(path, siblings, children):
    return "conf.py" in siblings or "Makefile" in siblings


def _composer_vendor(path, siblings, children):
    return "composer.json" in siblings and "autoload.php" in children


def _bundler_vendor(path, siblings, children):
    parent = os.path.dirname(path)
    if os.path.basename(parent) != "vendor":
        return False
    try:
        return "Gemfile" in os.listdir(os.path.dirname(parent))
    except OSError:
        return False


# (name pattern, category, gitignore entry, check, generic)
DIR_RULES = [
    ("$RECYCLE.BIN", "os", "$RECYCLE.BIN/", _always, False),
    (".Spotlight-V100", "os", ".Spotlight-V100", _always, False),
    (".Trashes", "os", ".Trashes", _always, False),
    (".fseventsd", "os", ".fseventsd", _always, False),
    (".TemporaryItems", "os", ".TemporaryItems", _always, False),
    ("__pycache__", "caches", "__pycache__/", _always, False),
    (".pytest_cache", "caches", ".pytest_cache/", _always, False),
    (".mypy_cache", "caches", ".mypy_cache/", _always, False),
    (".ruff_cache", "caches", ".ruff_cache/", _always, False),
    (".hypothesis", "caches", ".hypothesis/", _always, False),
    (".tox", "caches", ".tox/", _always, False),
    (".nox", "caches", ".nox/", _always, False),
    (".ipynb_checkpoints", "caches", ".ipynb_checkpoints/", _always, False),
    (".parcel-cache", "caches", ".parcel-cache/", _always, False),
    (".sass-cache", "caches", ".sass-cache/", _always, False),
    (".turbo", "caches", ".turbo/", _always, False),
    (".cache", "caches", ".cache/", _always, False),
    ("node_modules", "deps", "node_modules/", _always, False),
    ("bower_components", "deps", "bower_components/", _always, False),
    ("jspm_packages", "deps", "jspm_packages/", _always, False),
    (".venv", "deps", ".venv/", _always, False),
    ("venv", "deps", "venv/", _always, False),
    ("vendor", "deps", "vendor/", _composer_vendor, False),
    ("bundle", "deps", "vendor/bundle/", _bundler_vendor, False),
    ("*.egg-info", "build", "*.egg-info/", _always, False),
    (".eggs", "build", ".eggs/", _always, False),
    (".next", "build", ".next/", _always, False),
    (".nuxt", "build", ".nuxt/", _always, False),
    (".svelte-kit", "build", ".svelte-kit/", _always, False),
    (".nyc_output", "build", ".nyc_output/", _always, False),
    ("htmlcov", "build", "htmlcov/", _always, False),
    ("_build", "build", "_build/", _sphinx_build, True),
    ("target", "build", "target/", _rust_or_jvm_target, False),
    ("dist", "build", "dist/", _has_manifest, True),
    ("build", "build", "build/", _has_manifest, True),
    ("out", "build", "out/", _out_dir, True),
    ("coverage", "build", "coverage/", _coverage_report, True),
    (".idea", "editor", ".idea/", _always, False),
]

# (name pattern, category, gitignore entry, case-insensitive)
FILE_RULES = [
    (".DS_Store", "os", ".DS_Store", True),
    ("._*", "os", "._*", False),
    ("Thumbs.db", "os", "Thumbs.db", True),
    ("ehthumbs.db", "os", "ehthumbs.db", True),
    ("desktop.ini", "os", "desktop.ini", True),
    ("Icon\r", "os", "Icon?", False),
    ("*.pyc", "caches", "*.py[cod]", False),
    ("*.pyo", "caches", "*.py[cod]", False),
    (".eslintcache", "caches", ".eslintcache", False),
    (".stylelintcache", "caches", ".stylelintcache", False),
    (".coverage", "build", ".coverage", False),
    (".coverage.*", "build", ".coverage.*", False),
    ("*.tsbuildinfo", "build", "*.tsbuildinfo", False),
    ("*.swp", "editor", "*.swp", False),
    ("*.swo", "editor", "*.swo", False),
    ("*~", "editor", "*~", False),
    ("*.tmp", "editor", "*.tmp", True),
    ("*.temp", "editor", "*.temp", True),
    ("*.orig", "editor", "*.orig", False),
    ("*.rej", "editor", "*.rej", False),
    ("*.bak", "editor", "*.bak", True),
    (".~lock.*#", "editor", ".~lock.*#", False),
    ("~$*", "editor", "~$*", False),
    ("npm-debug.log*", "logs", "npm-debug.log*", False),
    ("yarn-debug.log*", "logs", "yarn-debug.log*", False),
    ("yarn-error.log*", "logs", "yarn-error.log*", False),
    ("pnpm-debug.log*", "logs", "pnpm-debug.log*", False),
    ("lerna-debug.log*", "logs", "lerna-debug.log*", False),
    ("hs_err_pid*.log", "logs", "hs_err_pid*", False),
    ("*.log", "logs", "*.log", True),
]

VSCODE_SHARED = {"extensions.json", "launch.json", "tasks.json", "settings.json", "c_cpp_properties.json", "mcp.json"}

STACKS = {
    # name: (required entries, recommended entries)
    "python": (["__pycache__/", "*.py[cod]"], [".venv/", ".pytest_cache/"]),
    "python-package": ([], ["dist/", "build/", "*.egg-info/"]),
    "node": (["node_modules/"], ["dist/", "npm-debug.log*"]),
    "rust": (["target/"], []),
    "maven": (["target/"], []),
    "gradle": ([".gradle/", "build/"], []),
    "jupyter": ([".ipynb_checkpoints/"], []),
    "next": ([".next/"], ["out/"]),
    "os": ([], [".DS_Store", "Thumbs.db"]),
}


def stack_of(name):
    if name in {"pyproject.toml", "setup.py", "setup.cfg"}:
        return "python-package"
    if name.endswith(".py") or name in {"requirements.txt", "Pipfile"}:
        return "python"
    if name == "package.json":
        return "node"
    if name == "Cargo.toml":
        return "rust"
    if name == "pom.xml":
        return "maven"
    if name in {"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"}:
        return "gradle"
    if name.endswith(".ipynb"):
        return "jupyter"
    if name.startswith("next.config."):
        return "next"
    return None


def match_dir(name, abs_path, siblings):
    children = None
    for pattern, category, entry, check, generic in DIR_RULES:
        if not fnmatch.fnmatchcase(name, pattern):
            continue
        if check is not _always and children is None:
            try:
                children = set(os.listdir(abs_path))
            except OSError:
                children = set()
        if check(abs_path, siblings, children or set()):
            return category, pattern, entry, generic
    if os.path.isfile(os.path.join(abs_path, "pyvenv.cfg")) or os.path.isdir(os.path.join(abs_path, "conda-meta")):
        return "deps", "pyvenv.cfg", name + "/", False  # a virtual environment under any name, e.g. env/
    return None


def is_core_dump(name, abs_path):
    if name != "core" and not re.fullmatch(r"core\.\d+", name):
        return False
    try:
        with open(abs_path, "rb") as fh:
            head = fh.read(18)
    except OSError:
        return False
    if head[:4] == b"\x7fELF" and len(head) >= 18:
        return head[16:18] in (b"\x04\x00", b"\x00\x04")  # ET_CORE
    if head[:4] in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe") and len(head) >= 16:
        return head[12:16] == b"\x04\x00\x00\x00"  # MH_CORE
    return False


def match_file(name, abs_path):
    low = name.lower()
    for pattern, category, entry, nocase in FILE_RULES:
        if fnmatch.fnmatchcase(low if nocase else name, pattern.lower() if nocase else pattern):
            return category, pattern, entry
    if is_core_dump(name, abs_path):
        return "logs", "core dump", "core"
    return None


# --- git -------------------------------------------------------------------------------------

def git(root, args, stdin=None, ok=(0,)):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        out = subprocess.run(["git", "-C", root] + args, input=stdin, capture_output=True, check=False, env=env)
    except OSError:
        return None
    if out.returncode not in ok:
        return None
    return out.stdout.decode("utf-8", errors="replace")


class GitInfo:
    def __init__(self, root):
        self.root = root
        self.ok = False
        self.top = None
        self.tracked = set()
        self.tracked_sorted = []
        self.ignored = set()
        self.tracked_ignored = []
        top = git(root, ["rev-parse", "--show-toplevel"])
        if top is None:
            return
        listing = git(root, ["ls-files", "-z"])
        if listing is None:
            return
        self.ok = True
        self.top = os.path.realpath(top.strip())
        self.tracked = {nfc(p) for p in listing.split("\0") if p}
        self.tracked_sorted = sorted(self.tracked)
        ignored = git(root, ["ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory"]) or ""
        self.ignored = {nfc(p) for p in ignored.split("\0") if p}
        ti = git(root, ["ls-files", "-z", "-c", "-i", "--exclude-standard"]) or ""
        self.tracked_ignored = sorted({nfc(p) for p in ti.split("\0") if p})

    def tracked_under(self, key):
        prefix = key + "/"
        i = bisect.bisect_left(self.tracked_sorted, prefix)
        n = 0
        while i < len(self.tracked_sorted) and self.tracked_sorted[i].startswith(prefix):
            n += 1
            i += 1
        return n + (1 if key in self.tracked else 0)  # a submodule is tracked as a single path

    def is_ignored(self, key, is_dir):
        if not self.ok:
            return False
        if (key + "/" if is_dir else key) in self.ignored:
            return True
        parts = key.split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) + "/" in self.ignored:
                return True
        return False

    def status(self, key, is_dir):
        if not self.ok:
            return "untracked", 0
        n = self.tracked_under(key) if is_dir else (1 if key in self.tracked else 0)
        if n:
            return "tracked", n
        if self.is_ignored(key, is_dir):
            return "ignored", 0
        return "untracked", 0

    def covered(self, probes):
        """For each probe path: is it ignored by a .gitignore inside the repository (not by
        global excludes or .git/info/exclude, which are not published)?"""
        result = {p: False for p in probes}
        if not probes:
            return result
        if self.ok:
            data = "\0".join(probes).encode("utf-8") + b"\0"
            out = git(self.root, ["check-ignore", "-v", "-z", "--no-index", "--non-matching", "--stdin"], stdin=data, ok=(0, 1))
            if out is not None:
                fields = out.split("\0")
                for i in range(0, len(fields) - 3, 4):
                    source, _, pattern, path = fields[i:i + 4]
                    if not source or pattern.startswith("!") or os.path.basename(source) != ".gitignore":
                        continue
                    src = os.path.realpath(source if os.path.isabs(source) else os.path.join(self.root, source))
                    if src.startswith(self.top + os.sep) and (os.sep + ".git" + os.sep) not in src:
                        result[nfc(path)] = True
                return result
        patterns = read_gitignore(self.root)
        for p in probes:
            result[p] = text_ignored(p, patterns)
        return result


def read_gitignore(root):
    path = os.path.join(root, ".gitignore")
    patterns = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith(("#", "!")):
                    patterns.append(line)
    except OSError:
        pass
    return patterns


def text_ignored(probe, patterns):
    # Approximate .gitignore matching for directories that are not git repositories.
    parts = probe.split("/")
    for pat in patterns:
        anchored = pat.startswith("/") or "/" in pat.rstrip("/")
        dir_only = pat.endswith("/")
        pat = pat.strip("/")
        for i in range(len(parts)):
            is_dir = i < len(parts) - 1
            if dir_only and not is_dir:
                continue
            target = "/".join(parts[:i + 1]) if anchored else parts[i]
            if fnmatch.fnmatchcase(target, pat):
                return True
    return False


# --- scanning --------------------------------------------------------------------------------

def dir_stats(path):
    size, files, has_git = 0, 0, False
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        if ".git" in dirnames or ".git" in filenames:
            has_git = True
            if ".git" in dirnames:
                dirnames.remove(".git")
        for name in filenames:
            try:
                size += os.lstat(os.path.join(dirpath, name)).st_size
                files += 1
            except OSError:
                pass
    return size, files, has_git


def in_fixture_dir(key):
    return any(part.lower() in FIXTURE_DIRS for part in key.split("/")[:-1])


class Plan:
    def __init__(self, root, include_ignored=False, large_mb=10.0):
        self.root = root
        self.real_root = os.path.realpath(root)
        self.include_ignored = include_ignored
        self.large_bytes = int(large_mb * 1024 * 1024)
        self.git = GitInfo(root)
        self.items = []
        self.published = []  # (key, rel, size) of files that are not junk
        self.stacks = {}
        self.stats = {"symlinks_skipped": 0, "symlinks_outside": 0, "nested_repos": [], "unreadable": [],
                      "ignored_dirs_skipped": 0}

    # item helpers
    def add(self, rel, kind, category, rule, entry, size, note="", generic=False, report_only=False):
        key = nfc(rel)
        status, tracked_files = self.git.status(key, kind == "dir")
        item = {"path": rel + ("/" if kind == "dir" else ""), "kind": kind, "category": category, "rule": rule,
                "size": size, "status": status, "tracked_files": tracked_files, "gitignore": entry,
                "note": note, "generic": generic, "report_only": report_only}
        self.items.append(item)
        return item

    def scan(self):
        self.walk("")
        self.add_tracked_ignored()
        self.add_large_and_duplicates()
        for item in self.items:
            self.decide(item)
        order = {c: i for i, (c, _) in enumerate(CATEGORIES)}
        self.items.sort(key=lambda i: (order[i["category"]], i["path"]))
        self.gaps = self.gitignore_gaps()
        return self

    def walk(self, rel_dir):
        stack = [rel_dir]
        while stack:
            rel = stack.pop()
            abs_dir = os.path.join(self.root, rel) if rel else self.root
            try:
                entries = sorted(os.scandir(abs_dir), key=lambda e: e.name)
            except OSError as exc:
                self.stats["unreadable"].append({"path": rel or ".", "error": type(exc).__name__})
                continue
            names = {e.name for e in entries}
            if rel and ".git" in names:
                self.stats["nested_repos"].append(rel + "/")
                continue
            if rel and not entries:
                self.add(rel, "dir", "empty", "empty directory", "", 0)
                continue
            in_vscode = os.path.basename(rel) == ".vscode"
            for entry in entries:
                name = entry.name
                if name == ".git":
                    continue  # never look inside or touch the repository itself
                child = rel + "/" + name if rel else name
                try:
                    if entry.is_symlink():
                        self.stats["symlinks_skipped"] += 1
                        target = os.path.realpath(entry.path)
                        if target != self.real_root and not target.startswith(self.real_root + os.sep):
                            self.stats["symlinks_outside"] += 1
                        continue
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    self.visit_dir(child, entry.path, name, names, in_vscode, stack)
                else:
                    self.visit_file(child, entry, name, in_vscode)

    def visit_dir(self, rel, abs_path, name, siblings, in_vscode, stack):
        key = nfc(rel)
        if in_vscode:
            size, _, has_git = dir_stats(abs_path)
            self.add(rel, "dir", "editor", ".vscode/*", "", size,
                     note="contains a nested git repository" if has_git else "", report_only=has_git)
            return
        hit = match_dir(name, abs_path, siblings)
        if hit:
            category, rule, entry, generic = hit
            size, _, has_git = dir_stats(abs_path)
            note = "contains a nested git repository; not moved" if has_git else ""
            if generic and name == "dist" and ({"action.yml", "action.yaml"} & siblings):
                note = "GitHub Action dist/ is usually committed on purpose"
                self.add(rel, "dir", category, rule, entry, size, note=note, generic=True, report_only=True)
                return
            self.add(rel, "dir", category, rule, entry, size, note=note, generic=generic, report_only=has_git)
            return
        if not self.include_ignored and self.git.is_ignored(key, True):
            self.stats["ignored_dirs_skipped"] += 1
            return
        stack.append(rel)

    def visit_file(self, rel, entry, name, in_vscode):
        key = nfc(rel)
        try:
            size = entry.stat(follow_symlinks=False).st_size
        except OSError:
            size = 0
        stack = stack_of(name)
        if stack and not self.git.is_ignored(key, False):
            base = os.path.dirname(key)
            if stack not in self.stacks or len(base) < len(self.stacks[stack]):
                self.stacks[stack] = base
        if in_vscode:
            if name in VSCODE_SHARED or name.endswith(".code-snippets"):
                note = "shared editor config: keep unless it is personal"
                item = self.add(rel, "file", "editor", ".vscode shared", "", size, note=note, report_only=True)
                if name == "settings.json" and item["status"] != "ignored":
                    try:
                        with open(entry.path, encoding="utf-8", errors="replace") as fh:
                            if LOCAL_PATH.search(fh.read(200000)):
                                item["note"] = "contains a local user path; looks personal"
                                item["personal"] = True
                    except OSError:
                        pass
            else:
                self.add(rel, "file", "editor", ".vscode/*", "", size)
            return
        hit = match_file(name, entry.path)
        if hit:
            category, rule, gi = hit
            fixture = category in ("logs", "editor") and in_fixture_dir(key)
            note = "inside a test/fixture directory; may be intentional" if fixture else ""
            self.add(rel, "file", category, rule, gi, size, note=note, report_only=fixture)
            return
        if self.git.is_ignored(key, False):
            return
        self.published.append((key, rel, size))

    def add_tracked_ignored(self):
        covered = [i["path"].rstrip("/") for i in self.items]
        covered_set = set(nfc(c) for c in covered)
        dirs = [nfc(c) + "/" for c, i in zip(covered, self.items) if i["kind"] == "dir"]
        for key in self.git.tracked_ignored:
            if key in covered_set or any(key.startswith(d) for d in dirs):
                continue
            path = os.path.join(self.root, key)
            try:
                size = os.lstat(path).st_size
            except OSError:
                continue  # deleted from the working tree
            self.add(key, "file", "tracked-ignored", "matches .gitignore", "", size,
                     note="still published although .gitignore matches it")
            self.published = [p for p in self.published if p[0] != key]
        ti = set(self.git.tracked_ignored)
        for item in self.items:
            key = nfc(item["path"].rstrip("/"))
            if item["status"] == "tracked" and (key in ti or any(t.startswith(key + "/") for t in ti)):
                item["in_gitignore"] = True

    def add_large_and_duplicates(self):
        for key, rel, size in self.published:
            if size > self.large_bytes:
                self.add(rel, "file", "large", "> {:g} MB".format(self.large_bytes / 1048576), "", size,
                         note="large file; consider Git LFS, a release asset or .gitignore", report_only=True)
        by_size = {}
        for key, rel, size in self.published:
            if size >= DUP_MIN_BYTES:
                by_size.setdefault(size, []).append(rel)
        for size, rels in sorted(by_size.items()):
            if len(rels) < 2:
                continue
            by_hash = {}
            for rel in rels:
                digest = file_hash(os.path.join(self.root, rel))
                if digest:
                    by_hash.setdefault(digest, []).append(rel)
            for digest, same in by_hash.items():
                if len(same) > 1:
                    same.sort()
                    item = self.add(same[0], "file", "duplicates", "same sha256", "", size * (len(same) - 1),
                                    note="same content as: " + ", ".join(same[1:6]) + (" ..." if len(same) > 6 else ""),
                                    report_only=True)
                    item["copies"] = same

    def decide(self, item):
        status, category = item["status"], item["category"]
        if category == "duplicates":
            item["action"], item["level"] = REPORT, INFO
        elif category == "tracked-ignored":
            item["action"], item["level"] = GIT_RM, WARN
        elif category == "large":
            item["action"], item["level"] = REPORT, (INFO if status == "ignored" else WARN)
        elif status == "tracked":
            item["action"] = GIT_RM if not item["report_only"] else REPORT
            if item["report_only"]:
                item["level"] = WARN if item.get("personal") else INFO
            elif category in BLOCKING and (not item["generic"] or item.get("in_gitignore")):
                item["level"] = BLOCK
            else:
                item["level"] = WARN
                if item["generic"]:
                    item["note"] = (item["note"] + "; " if item["note"] else "") + \
                        "common folder name, sometimes committed on purpose: confirm it is build output"
        elif status == "ignored":
            item["action"] = MOVE if (self.include_ignored and not item["report_only"]) else KEEP
            item["level"] = INFO
        else:  # untracked, or no git
            if item["report_only"]:
                item["action"] = REPORT
                item["level"] = WARN if item.get("personal") else INFO
            else:
                item["action"] = MOVE
                item["level"] = INFO if (category == "empty" and self.git.ok) else WARN
            if category == "empty" and self.git.ok:
                item["note"] = "git does not publish empty directories"

    def gitignore_gaps(self):
        candidates = {}  # entry -> [probe, reason, required]

        def want(entry, probe, reason, required):
            if not entry:
                return
            cur = candidates.get(entry)
            if cur is None:
                candidates[entry] = [probe, reason, required]
            elif required and not cur[2]:
                candidates[entry] = [probe, reason, required]

        for item in self.items:
            if item["status"] in ("tracked", "untracked") and item["action"] in (MOVE, GIT_RM) and \
                    item["category"] in CLEANABLE - {"empty"}:
                rel = nfc(item["path"].rstrip("/"))
                probe = rel + "/dircleaner-probe" if item["kind"] == "dir" else rel
                want(item["gitignore"], probe, "found " + item["path"], True)
        if "python-package" in self.stacks:
            self.stacks.setdefault("python", self.stacks["python-package"])
        for stack in sorted(set(self.stacks) | {"os"}):
            base = self.stacks.get(stack, "")
            required, recommended = STACKS[stack]
            for entries, req in ((required, True), (recommended, False)):
                for entry in entries:
                    want(entry, probe_for(entry, base), stack + " project" if stack != "os" else "common OS junk", req)
        covered = self.git.covered(sorted({c[0] for c in candidates.values()}))
        gaps = []
        for entry, (probe, reason, required) in candidates.items():
            if not covered.get(probe):
                gaps.append({"entry": entry, "reason": reason, "required": required})
        gaps.sort(key=lambda g: (not g["required"], g["entry"]))
        return gaps

    # summary
    def counted(self):
        return [i for i in self.items if i["level"] in (BLOCK, WARN)]

    def verdict(self):
        if any(i["level"] == BLOCK for i in self.items):
            return "BLOCK"
        if self.counted() or any(g["required"] for g in self.gaps):
            return "WARN"
        return "CLEAN"

    def summary(self):
        counted = self.counted()
        return {"items": len(counted), "size_mb": round(sum(i["size"] for i in counted) / 1048576, 1),
                "tracked_junk": sum(1 for i in self.items if i["action"] == GIT_RM),
                "movable": sum(1 for i in self.items if i["action"] == MOVE),
                "ignored": sum(1 for i in self.items if i["status"] == "ignored"),
                "gitignore_required": sum(1 for g in self.gaps if g["required"]),
                "gitignore_recommended": sum(1 for g in self.gaps if not g["required"])}

    def commands(self):
        cmds = []
        for item in self.items:
            if item["action"] == GIT_RM:
                path = item["path"].rstrip("/")
                flag = "-r " if item["kind"] == "dir" else ""
                cmds.append("git rm {}--cached -- {}".format(flag, quote(path)))
        return cmds


def probe_for(entry, base):
    probe = re.sub(r"\[(.)[^\]]*\]", r"\1", entry.lstrip("/"))
    probe = re.sub(r"\*$", "", probe).replace("*", "x").replace("?", "x")
    if probe.endswith("/"):
        probe += "dircleaner-probe"
    return nfc(base + "/" + probe if base else probe)


def file_hash(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def quote(path):
    if os.name == "nt":
        return '"{}"'.format(path) if re.search(r"[\s&()^%!'$]", path) else path
    return shlex.quote(path)


def human(size):
    if size >= 1048576:
        return "{:.1f} MB".format(size / 1048576)
    if size >= 1024:
        return "{:.1f} KB".format(size / 1024)
    return "{} B".format(size)


# --- apply and restore -----------------------------------------------------------------------

def safe_target(root, real_root, rel):
    """Return the absolute path for rel if it is safe to move, else a reason string."""
    rel = rel.rstrip("/")
    parts = rel.replace("\\", "/").split("/")
    if not rel or os.path.isabs(rel) or any(p in ("", ".", "..") for p in parts):
        return None, "unsafe path"
    if ".git" in parts:
        return None, "inside .git"
    path = os.path.join(root, *parts)
    if not os.path.lexists(path):
        return None, "no longer exists"
    if os.path.islink(path):
        return None, "is a symlink"
    parent = os.path.realpath(os.path.dirname(path))
    expected = os.path.join(real_root, *parts[:-1]) if len(parts) > 1 else real_root
    if os.path.normcase(parent) != os.path.normcase(expected):
        return None, "parent directory resolves outside the expected path"
    return path, None


def apply_plan(plan, categories):
    targets = [i for i in plan.items if i["action"] == MOVE and i["category"] in categories]
    result = {"trash_dir": None, "moved": [], "skipped": []}
    if not targets:
        return result
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(plan.real_root)) or "repo"
    trash = tempfile.mkdtemp(prefix="dircleaner-{}-{}-".format(base, stamp), dir=tempfile.gettempdir())
    result["trash_dir"] = trash
    files_dir = os.path.join(trash, "files")
    os.makedirs(files_dir)
    for item in targets:
        rel = item["path"].rstrip("/")
        path, reason = safe_target(plan.root, plan.real_root, rel)
        if path is None:
            result["skipped"].append({"path": item["path"], "reason": reason})
            continue
        if item["kind"] == "dir" and dir_stats(path)[2]:
            result["skipped"].append({"path": item["path"], "reason": "contains a git repository"})
            continue
        if plan.git.ok and plan.git.status(nfc(rel), item["kind"] == "dir")[0] == "tracked":
            result["skipped"].append({"path": item["path"], "reason": "tracked by git"})
            continue
        dest = os.path.join(files_dir, *rel.split("/"))
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(path, dest)
        except (OSError, shutil.Error) as exc:
            result["skipped"].append({"path": item["path"], "reason": "{}: {}".format(type(exc).__name__, exc)})
            continue
        result["moved"].append({"path": item["path"], "kind": item["kind"], "category": item["category"],
                                "size": item["size"]})
    manifest = {"tool": "dircleaner", "root": plan.real_root, "created": stamp, "items": result["moved"]}
    with open(os.path.join(trash, MANIFEST_NAME), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2, ensure_ascii=False)
    return result


def restore(trash):
    path = os.path.join(trash, MANIFEST_NAME)
    try:
        with open(path, encoding="utf-8") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError) as exc:
        print("dircleaner: cannot read {}: {}".format(path, exc), file=sys.stderr)
        return 3
    root = manifest["root"]
    restored, skipped = 0, 0
    for item in manifest.get("items", []):
        rel = item["path"].rstrip("/")
        parts = rel.split("/")
        if any(p in ("", ".", "..", ".git") for p in parts):
            skipped += 1
            continue
        src = os.path.join(trash, "files", *parts)
        dest = os.path.join(root, *parts)
        if not os.path.lexists(src) or os.path.lexists(dest):
            print("skipped {} ({})".format(item["path"], "already exists" if os.path.lexists(dest) else "missing in trash"))
            skipped += 1
            continue
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(src, dest)
        restored += 1
    print("restored {} item(s) to {}, skipped {}".format(restored, root, skipped))
    return 0 if skipped == 0 else 1


# --- output ----------------------------------------------------------------------------------

def print_text(plan, show_gitignore, applied):
    git_state = "yes" if plan.git.ok else "no (not a git repository; everything counts as untracked)"
    print("dircleaner plan for {}  (git: {})".format(plan.root, git_state))
    if applied is not None:
        if applied["trash_dir"]:
            moved = sum(m["size"] for m in applied["moved"])
            print("moved {} item(s), {} to {}".format(len(applied["moved"]), human(moved), applied["trash_dir"]))
            print("restore with: python3 {} --restore {}".format(quote(os.path.abspath(__file__)), quote(applied["trash_dir"])))
        else:
            print("nothing to move for the selected categories")
        for s in applied["skipped"]:
            print("  skipped {}: {}".format(s["path"], s["reason"]))
        print("remaining:")
    by_cat = {}
    for item in plan.items:
        by_cat.setdefault(item["category"], []).append(item)
    for category, title in CATEGORIES:
        items = by_cat.get(category)
        if not items:
            continue
        total = sum(i["size"] for i in items)
        print("\n== {} [{}]  {} item(s), {}".format(title, category, len(items), human(total)))
        shown = sorted(items, key=lambda i: (i["level"] != BLOCK, i["level"] != WARN, -i["size"], i["path"]))
        for item in shown[:MAX_LIST]:
            status = item["status"] + ("({})".format(item["tracked_files"]) if item["tracked_files"] > 1 else "")
            note = "  -- " + item["note"] if item["note"] else ""
            print("  {:<5} {:<13} {:>9}  {}  [{}]{}".format(item["level"].upper(), status, human(item["size"]),
                                                          item["path"], item["action"], note))
        if len(shown) > MAX_LIST:
            print("  ... and {} more (use --json for the full list)".format(len(shown) - MAX_LIST))
    if not plan.items:
        print("\nno junk found")
    cmds = plan.commands()
    if cmds:
        print("\ntracked junk is published; untrack it (files stay on disk), then add .gitignore entries:")
        for c in cmds[:MAX_LIST]:
            print("  " + c)
        if len(cmds) > MAX_LIST:
            print("  ... and {} more (use --json)".format(len(cmds) - MAX_LIST))
    required = [g for g in plan.gaps if g["required"]]
    if show_gitignore and plan.gaps:
        print("\nsuggested .gitignore additions (not written; add them after review):")
        for g in plan.gaps:
            print("  {:<22} # {}{}".format(g["entry"], g["reason"], "" if g["required"] else " (recommended)"))
    elif required:
        print("\n.gitignore gaps: " + ", ".join(g["entry"] for g in required) + "  (see --gitignore)")
    st = plan.stats
    extra = []
    if st["nested_repos"]:
        extra.append("nested git repositories skipped: {}".format(len(st["nested_repos"])))
    if st["symlinks_skipped"]:
        extra.append("symlinks not followed: {} ({} point outside)".format(st["symlinks_skipped"], st["symlinks_outside"]))
    if st["ignored_dirs_skipped"]:
        extra.append("ignored directories not scanned: {}".format(st["ignored_dirs_skipped"]))
    if st["unreadable"]:
        extra.append("unreadable directories: {}".format(len(st["unreadable"])))
    if extra:
        print("\n" + "; ".join(extra))
    s = plan.summary()
    print("DIRCLEANER: {} items={} size={:.1f} tracked_junk={}".format(plan.verdict(), s["items"], s["size_mb"], s["tracked_junk"]))


def parse_only(value):
    cats = {c.strip().lower() for c in value.split(",") if c.strip()}
    if "all" in cats:
        return set(CLEANABLE)
    known = {c for c, _ in CATEGORIES}
    unknown = cats - known
    if unknown:
        raise ValueError("unknown category: {} (known: {})".format(", ".join(sorted(unknown)), ", ".join(c for c, _ in CATEGORIES)))
    report_only = cats - CLEANABLE
    if report_only:
        raise ValueError("report-only category, nothing to move: {}".format(", ".join(sorted(report_only))))
    return cats


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find junk in a repository and move it out safely (dry run by default).")
    parser.add_argument("path", nargs="?", default=".")
    parser.add_argument("--json", action="store_true", help="print the plan as JSON")
    parser.add_argument("--gitignore", action="store_true", help="print suggested .gitignore additions (never writes)")
    parser.add_argument("--apply", action="store_true", help="move the plan's safe items to a temp folder")
    parser.add_argument("--yes", action="store_true", help="confirm --apply for every cleanable category")
    parser.add_argument("--only", help="comma-separated categories for --apply, e.g. caches,os")
    parser.add_argument("--include-ignored", action="store_true",
                        help="also scan ignored directories and let --apply move git-ignored junk")
    parser.add_argument("--large-mb", type=float, default=10.0, help="report published files above this size")
    parser.add_argument("--restore", metavar="TRASH_DIR", help="move the items in a dircleaner temp folder back")
    args = parser.parse_args(argv)

    if args.restore:
        return restore(args.restore)

    root = os.path.abspath(args.path)
    if not os.path.isdir(root):
        print("dircleaner: not a directory: {}".format(root), file=sys.stderr)
        return 3
    categories = set(CLEANABLE)
    if args.only:
        try:
            categories = parse_only(args.only)
        except ValueError as exc:
            print("dircleaner: {}".format(exc), file=sys.stderr)
            return 3
    if args.apply and not (args.yes or args.only):
        print("dircleaner: --apply needs --yes or --only <categories>; nothing was moved", file=sys.stderr)
        return 3

    try:
        plan = Plan(root, args.include_ignored, args.large_mb).scan()
        applied = None
        if args.apply:
            applied = apply_plan(plan, categories)
            plan = Plan(root, args.include_ignored, args.large_mb).scan()
    except OSError as exc:
        print("dircleaner: {}: {}".format(type(exc).__name__, exc), file=sys.stderr)
        return 3

    result = plan.verdict()
    if args.json:
        out = {"verdict": result, "root": root, "git": plan.git.ok, "summary": plan.summary(), "items": plan.items,
               "gitignore": {"stacks": sorted(plan.stacks), "missing": plan.gaps}, "commands": plan.commands(),
               "stats": plan.stats}
        if applied is not None:
            out["applied"] = applied
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print_text(plan, args.gitignore, applied)
    return {"CLEAN": 0, "WARN": 1, "BLOCK": 2}[result]


if __name__ == "__main__":
    sys.exit(main())
