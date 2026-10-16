"""Tests for scripts/clean.py. Every test builds its own temporary directory or git repo."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import clean  # noqa: E402

GITIGNORE = "__pycache__/\n*.py[cod]\n"


def run(root, *extra):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = clean.main([root, "--json"] + list(extra))
    text = out.getvalue()
    return code, (json.loads(text) if text.strip() else None)


def run_text(root, *extra):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = clean.main([root] + list(extra))
    return code, out.getvalue(), err.getvalue()


def paths(report, category=None):
    return {i["path"] for i in report["items"] if category is None or i["category"] == category}


def item(report, path):
    for i in report["items"]:
        if i["path"] == path:
            return i
    raise AssertionError("{} not in plan: {}".format(path, sorted(paths(report))))


def snapshot(path):
    state = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            full = os.path.join(dirpath, name)
            st = os.lstat(full)
            state[os.path.relpath(full, path)] = (st.st_size, st.st_mtime_ns)
    return state


class Repo:
    def __init__(self, git=True):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.git = git
        if git:
            self.sh("init", "-q")
            self.sh("config", "user.email", "dev@example.com")
            self.sh("config", "user.name", "dev")
            self.sh("config", "core.excludesFile", os.devnull)  # ignore the machine's global excludes

    def sh(self, *args):
        return subprocess.run(["git", "-C", self.root] + list(args), check=True, capture_output=True)

    def path(self, rel):
        return os.path.join(self.root, *rel.split("/"))

    def write(self, rel, data=b"x"):
        path = self.path(rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def mkdir(self, rel):
        os.makedirs(self.path(rel), exist_ok=True)

    def commit(self, *rels):
        self.sh("add", "-f", "--", *(rels or ["."]))
        self.sh("commit", "-q", "-m", "c", "--allow-empty")

    def close(self):
        self.tmp.cleanup()


class Base(unittest.TestCase):
    git = True

    def setUp(self):
        self.repo = Repo(git=self.git)
        self.trash = []

    def tearDown(self):
        for t in self.trash:
            shutil.rmtree(t, ignore_errors=True)
        self.repo.close()

    def apply(self, *extra):
        code, report = run(self.repo.root, "--apply", *extra)
        if report and report.get("applied", {}).get("trash_dir"):
            self.trash.append(report["applied"]["trash_dir"])
        return code, report


class Baseline(Base):
    def test_clean_python_repo_is_clean(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("app/main.py", "print(1)\n")
        self.repo.commit()
        code, report = run(self.repo.root)
        self.assertEqual((code, report["verdict"]), (0, "CLEAN"), report)
        self.assertEqual(report["summary"]["items"], 0)

    def test_text_output_ends_with_verdict_line(self):
        self.repo.write(".DS_Store")
        code, out, _ = run_text(self.repo.root)
        last = out.strip().splitlines()[-1]
        self.assertRegex(last, r"^DIRCLEANER: (BLOCK|WARN|CLEAN) items=\d+ size=\d+\.\d tracked_junk=\d+$")
        self.assertEqual(code, 1)


class Categories(Base):
    # No ignore rules here, so every item is untracked and visible.

    def detected(self, category):
        _, report = run(self.repo.root)
        return paths(report, category)

    def test_os_junk(self):
        for rel in (".DS_Store", "a/._photo.jpg", "b/Thumbs.db", "c/Desktop.ini", "$RECYCLE.BIN/x"):
            self.repo.write(rel)
        self.assertEqual(self.detected("os"), {".DS_Store", "a/._photo.jpg", "b/Thumbs.db", "c/Desktop.ini", "$RECYCLE.BIN/"})

    def test_caches(self):
        for rel in ("p/__pycache__/m.cpython-39.pyc", "old.pyc", ".pytest_cache/v", ".mypy_cache/v", ".ruff_cache/v",
                    ".tox/v", "nb/.ipynb_checkpoints/a.ipynb", ".parcel-cache/v", ".eslintcache", ".cache/v"):
            self.repo.write(rel)
        self.assertEqual(self.detected("caches"), {
            "p/__pycache__/", "old.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", ".tox/",
            "nb/.ipynb_checkpoints/", ".parcel-cache/", ".eslintcache", ".cache/"})

    def test_dependencies_and_environments(self):
        self.repo.write("node_modules/left-pad/index.js")
        self.repo.write(".venv/pyvenv.cfg")
        self.repo.write("venv/bin/python")
        self.repo.write("env/pyvenv.cfg")
        self.repo.write("tools/myenv/pyvenv.cfg")
        self.repo.write("php/composer.json", "{}")
        self.repo.write("php/vendor/autoload.php")
        self.assertEqual(self.detected("deps"), {"node_modules/", ".venv/", "venv/", "env/", "tools/myenv/", "php/vendor/"})

    def test_build_output(self):
        self.repo.write("pyproject.toml", "")
        self.repo.write("dist/pkg-1.0.tar.gz")
        self.repo.write("build/lib/m.py")
        self.repo.write("src/pkg.egg-info/PKG-INFO")
        self.repo.write("web/package.json", "{}")
        self.repo.write("web/.next/x")
        self.repo.write("web/out/index.html")
        self.repo.write("web/coverage/lcov.info")
        self.repo.write("rs/Cargo.toml", "")
        self.repo.write("rs/target/debug/app")
        self.repo.write("htmlcov/index.html")
        self.repo.write(".coverage")
        self.assertEqual(self.detected("build"), {
            "dist/", "build/", "src/pkg.egg-info/", "web/.next/", "web/out/", "web/coverage/", "rs/target/",
            "htmlcov/", ".coverage"})

    def test_editor_and_temp_files(self):
        for rel in (".main.py.swp", ".main.py.swo", "notes.txt~", ".idea/workspace.xml", "x.tmp", "a.py.orig",
                    "a.py.rej", "db.bak"):
            self.repo.write(rel)
        self.assertEqual(self.detected("editor"), {".main.py.swp", ".main.py.swo", "notes.txt~", ".idea/", "x.tmp",
                                                    "a.py.orig", "a.py.rej", "db.bak"})

    def test_logs_and_core_dumps(self):
        self.repo.write("server.log")
        self.repo.write("npm-debug.log.12345")
        self.repo.write("core", b"\x7fELF\x02\x01\x01" + b"\x00" * 9 + b"\x04\x00" + b"\x00" * 40)
        self.assertEqual(self.detected("logs"), {"server.log", "npm-debug.log.12345", "core"})

    def test_empty_directories(self):
        self.repo.mkdir("a/b/empty")
        self.repo.write("a/keep.txt")
        _, report = run(self.repo.root)
        self.assertEqual(paths(report, "empty"), {"a/b/empty/"})
        self.assertEqual(item(report, "a/b/empty/")["level"], "info")  # git never publishes empty dirs

    def test_duplicates_are_report_only(self):
        data = os.urandom(4096)
        self.repo.write("a/one.bin", data)
        self.repo.write("b/two.bin", data)
        self.repo.write("tiny1.txt", "same")
        self.repo.write("tiny2.txt", "same")
        _, report = run(self.repo.root)
        dup = item(report, "a/one.bin")
        self.assertEqual((dup["category"], dup["action"], dup["level"]), ("duplicates", "report", "info"))
        self.assertEqual(dup["copies"], ["a/one.bin", "b/two.bin"])
        self.assertNotIn("tiny1.txt", paths(report))

    def test_large_files_are_report_only_and_warn(self):
        self.repo.write("data/big.bin", b"\0" * (2 * 1024 * 1024))
        code, report = run(self.repo.root, "--large-mb", "1")
        big = item(report, "data/big.bin")
        self.assertEqual((big["category"], big["action"], big["level"]), ("large", "report", "warn"))
        self.assertEqual(code, 1)

    def test_vscode_shared_files_are_reported_personal_files_movable(self):
        self.repo.write(".vscode/extensions.json", "{}")
        home = "/Us" + "ers/" + "someone"  # assembled so this file does not contain a local-path literal
        self.repo.write(".vscode/settings.json", '{"python.defaultInterpreterPath": "%s/.venv/bin/python"}' % home)
        self.repo.write(".vscode/.ropeproject/config.py")
        _, report = run(self.repo.root)
        self.assertEqual(item(report, ".vscode/extensions.json")["action"], "report")
        self.assertEqual(item(report, ".vscode/extensions.json")["level"], "info")
        settings = item(report, ".vscode/settings.json")
        self.assertEqual((settings["action"], settings["level"]), ("report", "warn"))
        self.assertEqual(item(report, ".vscode/.ropeproject/")["action"], "move")


class FalsePositives(Base):
    def setUp(self):
        super().setUp()
        self.repo.write(".gitignore", GITIGNORE)

    def test_env_without_pyvenv_cfg_is_not_flagged(self):
        self.repo.write("env/production.yaml", "a: 1\n")
        self.repo.write("config/env/dev.json", "{}")
        code, report = run(self.repo.root)
        self.assertEqual((code, report["items"]), (0, []))

    def test_generic_names_without_a_project_manifest_are_not_flagged(self):
        for rel in ("dist/README.md", "build/notes.md", "out/result.csv", "target/goal.md", "coverage/plan.md",
                    "vendor/modules.txt", "vendor/lib/x.go"):
            self.repo.write(rel)
        code, report = run(self.repo.root)
        self.assertEqual((code, report["items"]), (0, []))

    def test_file_named_core_that_is_not_a_dump(self):
        self.repo.write("core", "just text\n")
        code, report = run(self.repo.root)
        self.assertEqual(code, 0, report["items"])

    def test_logs_in_test_fixtures_are_report_only(self):
        self.repo.write("tests/fixtures/sample.log", "line\n")
        code, report = run(self.repo.root)
        fx = item(report, "tests/fixtures/sample.log")
        self.assertEqual((fx["action"], fx["level"]), ("report", "info"))
        self.assertEqual(code, 0)

    def test_github_action_dist_is_report_only(self):
        self.repo.write("package.json", "{}")
        self.repo.write("action.yml", "name: x\n")
        self.repo.write("dist/index.js", "x")
        self.repo.write(".gitignore", GITIGNORE + "node_modules/\n")
        self.repo.commit()
        code, report = run(self.repo.root)
        self.assertEqual(item(report, "dist/")["action"], "report")
        self.assertEqual(code, 0, report["items"])


class GitStatus(Base):
    def test_tracked_untracked_ignored(self):
        self.repo.write(".gitignore", GITIGNORE + "ignored.log\n")
        self.repo.write("tracked.log")
        self.repo.write("untracked.log")
        self.repo.write("ignored.log")
        self.repo.commit(".gitignore", "tracked.log")
        _, report = run(self.repo.root)
        self.assertEqual(item(report, "tracked.log")["status"], "tracked")
        self.assertEqual(item(report, "tracked.log")["action"], "git-rm-cached")
        self.assertEqual(item(report, "untracked.log")["status"], "untracked")
        self.assertEqual(item(report, "untracked.log")["action"], "move")
        self.assertEqual(item(report, "ignored.log")["status"], "ignored")
        self.assertEqual(item(report, "ignored.log")["action"], "keep")
        self.assertIn("git rm --cached -- tracked.log", report["commands"])

    def test_tracked_dependency_dir_blocks(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("package.json", "{}")
        self.repo.write("node_modules/a/index.js")
        self.repo.write("node_modules/b/index.js")
        self.repo.commit()
        code, report = run(self.repo.root)
        nm = item(report, "node_modules/")
        self.assertEqual((nm["status"], nm["tracked_files"], nm["level"]), ("tracked", 2, "block"))
        self.assertEqual(code, 2)
        self.assertEqual(report["summary"]["tracked_junk"], 1)
        self.assertIn("git rm -r --cached -- node_modules", report["commands"])

    def test_tracked_os_junk_blocks(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("docs/.DS_Store")
        self.repo.commit()
        code, _ = run(self.repo.root)
        self.assertEqual(code, 2)

    def test_tracked_generic_build_dir_warns_unless_gitignored(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("package.json", "{}")
        self.repo.write("build/icon.png")
        self.repo.write("node_modules/.keep")
        self.repo.write(".gitignore", GITIGNORE + "node_modules/\n")
        self.repo.commit(".gitignore", "package.json", "build")
        code, report = run(self.repo.root)
        self.assertEqual(item(report, "build/")["level"], "warn")
        self.assertEqual(code, 1)
        self.repo.write(".gitignore", GITIGNORE + "node_modules/\nbuild/\n")
        code, report = run(self.repo.root)
        self.assertEqual(item(report, "build/")["level"], "block")
        self.assertEqual(code, 2)

    def test_fully_ignored_directories_are_scanned_only_with_include_ignored(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("pkg/__pycache__/m.pyc")
        _, report = run(self.repo.root)
        self.assertNotIn("pkg/__pycache__/", paths(report))
        _, report = run(self.repo.root, "--include-ignored")
        self.assertEqual(item(report, "pkg/__pycache__/")["status"], "ignored")
        self.assertEqual(item(report, "pkg/__pycache__/")["action"], "move")

    def test_ignored_junk_alone_is_clean(self):
        self.repo.write(".gitignore", GITIGNORE + "node_modules/\n.DS_Store\n*.log\n")
        self.repo.write("package.json", "{}")
        self.repo.write("node_modules/a/index.js")
        self.repo.write(".DS_Store")
        self.repo.write("debug.log")
        self.repo.commit(".gitignore", "package.json")
        code, report = run(self.repo.root)
        self.assertEqual((code, report["verdict"]), (0, "CLEAN"), report["items"])
        self.assertEqual(report["summary"]["ignored"], 3)

    def test_tracked_file_matching_gitignore_is_reported(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("secrets/local.json", "{}")
        self.repo.commit()
        self.repo.write(".gitignore", GITIGNORE + "secrets/\n")
        code, report = run(self.repo.root)
        ti = item(report, "secrets/local.json")
        self.assertEqual((ti["category"], ti["action"]), ("tracked-ignored", "git-rm-cached"))
        self.assertEqual(code, 1)

    def test_gitignore_gap_for_detected_stack_warns(self):
        self.repo.write(".gitignore", "*.log\n")
        self.repo.write("main.py", "print(1)\n")
        self.repo.commit()
        code, report = run(self.repo.root)
        missing = {g["entry"] for g in report["gitignore"]["missing"] if g["required"]}
        self.assertEqual(missing, {"__pycache__/", "*.py[cod]"})
        self.assertIn("python", report["gitignore"]["stacks"])
        self.assertEqual(code, 1)
        _, out, _ = run_text(self.repo.root, "--gitignore")
        self.assertIn("__pycache__/", out)
        with open(self.repo.path(".gitignore")) as fh:
            self.assertEqual(fh.read(), "*.log\n")  # --gitignore never writes

    def test_excludes_outside_the_repository_do_not_close_a_gap(self):
        outside = tempfile.mkdtemp()
        try:
            excludes = os.path.join(outside, "ignore")
            with open(excludes, "w") as fh:
                fh.write("__pycache__/\n*.py[cod]\n")
            self.repo.sh("config", "core.excludesFile", excludes)
            self.repo.write("main.py", "print(1)\n")
            _, report = run(self.repo.root)
            missing = {g["entry"] for g in report["gitignore"]["missing"] if g["required"]}
            self.assertEqual(missing, {"__pycache__/", "*.py[cod]"})
        finally:
            shutil.rmtree(outside)


class Safety(Base):
    def test_apply_without_yes_or_only_refuses(self):
        self.repo.write(".DS_Store")
        before = snapshot(self.repo.root)
        code, out, err = run_text(self.repo.root, "--apply")
        self.assertEqual(code, 3)
        self.assertIn("--yes", err)
        self.assertEqual(snapshot(self.repo.root), before)

    def test_only_with_unknown_or_report_only_category_refuses(self):
        self.repo.write(".DS_Store")
        self.assertEqual(run_text(self.repo.root, "--apply", "--only", "caches,nope")[0], 3)
        self.assertEqual(run_text(self.repo.root, "--apply", "--only", "duplicates")[0], 3)
        self.assertTrue(os.path.exists(self.repo.path(".DS_Store")))

    def test_apply_moves_to_temp_and_restore_brings_it_back(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("pkg/__pycache__/m.pyc", b"cache")
        self.repo.write("logs/run.log", b"log")
        self.repo.write("keep.py", "x = 1\n")
        self.repo.commit(".gitignore", "keep.py")
        code, report = self.apply("--yes")
        trash = report["applied"]["trash_dir"]
        self.assertTrue(os.path.realpath(trash).startswith(os.path.realpath(tempfile.gettempdir())))
        self.assertFalse(os.path.exists(self.repo.path("logs/run.log")))
        with open(os.path.join(trash, "files", "logs", "run.log"), "rb") as fh:
            self.assertEqual(fh.read(), b"log")
        self.assertEqual({m["path"] for m in report["applied"]["moved"]}, {"logs/run.log"})
        # pkg/__pycache__ is git-ignored: kept unless --include-ignored
        self.assertTrue(os.path.exists(self.repo.path("pkg/__pycache__/m.pyc")))
        self.assertTrue(os.path.exists(self.repo.path("keep.py")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(clean.main(["--restore", trash]), 0)
        with open(self.repo.path("logs/run.log"), "rb") as fh:
            self.assertEqual(fh.read(), b"log")

    def test_apply_only_selected_categories(self):
        self.repo.write(".DS_Store")
        self.repo.write("debug.log")
        self.repo.write("x/__pycache__/a.pyc")
        _, report = self.apply("--only", "os")
        self.assertEqual({m["path"] for m in report["applied"]["moved"]}, {".DS_Store"})
        self.assertTrue(os.path.exists(self.repo.path("debug.log")))
        self.assertTrue(os.path.exists(self.repo.path("x/__pycache__/a.pyc")))

    def test_include_ignored_moves_ignored_junk(self):
        self.repo.write(".gitignore", ".DS_Store\n")
        self.repo.write(".DS_Store")
        _, report = self.apply("--yes")
        self.assertEqual(report["applied"]["moved"], [])
        self.assertTrue(os.path.exists(self.repo.path(".DS_Store")))
        _, report = self.apply("--yes", "--include-ignored")
        self.assertEqual({m["path"] for m in report["applied"]["moved"]}, {".DS_Store"})

    def test_tracked_junk_is_never_moved(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("node_modules/a.js")
        self.repo.write(".DS_Store")
        self.repo.commit()
        code, report = self.apply("--yes")
        self.assertEqual(report["applied"]["moved"], [])
        self.assertTrue(os.path.exists(self.repo.path("node_modules/a.js")))
        self.assertTrue(os.path.exists(self.repo.path(".DS_Store")))
        self.assertEqual(code, 2)
        self.assertEqual(self.repo.sh("status", "--porcelain").stdout, b"")

    def test_git_directory_is_never_touched(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.commit()
        # junk-looking files inside .git must be invisible to the scanner and to --apply
        for rel in (".git/.DS_Store", ".git/debug.log", ".git/node_modules/x.js", ".git/__pycache__/a.pyc"):
            self.repo.write(rel)
        self.repo.mkdir(".git/emptydir")
        self.repo.write("top.log")
        before = snapshot(self.repo.path(".git"))
        _, report = self.apply("--yes", "--include-ignored")
        self.assertFalse(any(p.startswith(".git/") for p in paths(report)))
        self.assertEqual({m["path"] for m in report["applied"]["moved"]}, {"top.log"})
        after = snapshot(self.repo.path(".git"))
        for rel in (".DS_Store", "debug.log", os.path.join("node_modules", "x.js"), "emptydir"):
            self.assertIn(rel, after)
            self.assertEqual(before[rel], after[rel])

    def test_safe_target_refuses_git_and_escaping_paths(self):
        root = self.repo.root
        real = os.path.realpath(root)
        for rel in (".git", ".git/config", "../x", "a/../../x", ""):
            self.assertIsNone(clean.safe_target(root, real, rel)[0], rel)

    def test_symlink_pointing_outside_is_not_followed(self):
        if not hasattr(os, "symlink"):
            self.skipTest("no symlinks")
        outside = tempfile.mkdtemp()
        try:
            for rel in ("node_modules/x.js", ".DS_Store", "cache/__pycache__/a.pyc", "debug.log"):
                path = os.path.join(outside, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").close()
            try:
                os.symlink(outside, self.repo.path("linked"))
                os.symlink(os.path.join(outside, "node_modules"), self.repo.path("node_modules"))
                os.symlink(os.path.join(outside, "debug.log"), self.repo.path("debug.log"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not permitted")
            before = snapshot(outside)
            _, report = self.apply("--yes")
            self.assertEqual(report["items"], [])
            self.assertEqual(report["applied"]["moved"], [])
            self.assertGreaterEqual(report["stats"]["symlinks_outside"], 3)
            self.assertEqual(snapshot(outside), before)
            self.assertTrue(os.path.islink(self.repo.path("node_modules")))
        finally:
            shutil.rmtree(outside)

    def test_nested_git_repository_is_not_entered(self):
        nested = Repo()
        try:
            shutil.rmtree(self.repo.path("sub"), ignore_errors=True)
            shutil.copytree(nested.root, self.repo.path("sub"))
            self.repo.write("sub/debug.log")
            _, report = run(self.repo.root)
            self.assertNotIn("sub/debug.log", paths(report))
            self.assertIn("sub/", report["stats"]["nested_repos"])
        finally:
            nested.close()


class Names(Base):
    def test_unicode_and_spaces_in_names(self):
        self.repo.write(".gitignore", GITIGNORE)
        self.repo.write("şirket dosyası/ağ ü.log", b"log")
        self.repo.write("my folder/.DS_Store")
        self.repo.write("İstanbul notları/eski kopya.bak")
        self.repo.write("tracked dir/çıktı.tmp")
        self.repo.commit(".gitignore", "tracked dir/çıktı.tmp")
        _, report = run(self.repo.root)
        self.assertEqual(item(report, "tracked dir/çıktı.tmp")["status"], "tracked")
        self.assertIn("git rm --cached -- 'tracked dir/çıktı.tmp'" if os.name != "nt" else
                      'git rm --cached -- "tracked dir/çıktı.tmp"', report["commands"])
        _, report = self.apply("--yes")
        moved = {m["path"] for m in report["applied"]["moved"]}
        self.assertEqual(moved, {"şirket dosyası/ağ ü.log", "my folder/.DS_Store", "İstanbul notları/eski kopya.bak"})
        trash = report["applied"]["trash_dir"]
        self.assertTrue(os.path.exists(os.path.join(trash, "files", "şirket dosyası", "ağ ü.log")))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(clean.main(["--restore", trash]), 0)
        self.assertTrue(os.path.exists(self.repo.path("şirket dosyası/ağ ü.log")))


class EdgeRepos(unittest.TestCase):
    def test_empty_repository_is_clean(self):
        repo = Repo()
        try:
            code, report = run(repo.root)
            self.assertEqual((code, report["verdict"], report["summary"]["items"]), (0, "CLEAN", 0))
            self.assertTrue(report["git"])
        finally:
            repo.close()

    def test_non_git_directory(self):
        repo = Repo(git=False)
        try:
            repo.write(".gitignore", "node_modules/\n")
            repo.write("package.json", "{}")
            repo.write("node_modules/a.js")
            repo.write(".DS_Store")
            repo.write("main.py", "x = 1\n")
            code, report = run(repo.root)
            self.assertFalse(report["git"])
            self.assertEqual(item(report, ".DS_Store")["status"], "untracked")
            self.assertEqual(item(report, "node_modules/")["action"], "move")
            missing = {g["entry"] for g in report["gitignore"]["missing"]}
            self.assertNotIn("node_modules/", missing)  # textual .gitignore match
            self.assertIn("__pycache__/", missing)
            self.assertEqual(code, 1)
        finally:
            repo.close()

    def test_missing_directory_is_a_usage_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(clean.main([os.path.join(tempfile.gettempdir(), "dircleaner-does-not-exist-x")]), 3)

    def test_restore_with_bad_folder_is_an_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(clean.main(["--restore", os.path.join(tempfile.gettempdir(), "dircleaner-nope-x")]), 3)


class SelfScan(unittest.TestCase):
    def test_this_repository_scans_clean(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        code, report = run(root)
        self.assertEqual(code, 0, report["items"])


if __name__ == "__main__":
    unittest.main()
