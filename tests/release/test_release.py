"""Offline tests. Every Git command runs inside a throwaway repository."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2]
MARK = "Fixture-Only-敏感"
EMAIL = "nmdphone" + "@users.noreply.github.com"


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="release check ")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.repo = self.base / "project"
        self.repo.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_") and k != "NMD_PRIVATE_MARKERS"}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="nmdphone", GIT_AUTHOR_EMAIL=EMAIL,
            GIT_COMMITTER_NAME="nmdphone", GIT_COMMITTER_EMAIL=EMAIL,
            LOCALAPPDATA=str(self.base), PYTHONUTF8="1",
        )
        self.marker_file = self.base / "nmdphone" / "private-markers.txt"
        self.marker_file.parent.mkdir()
        self.marker_file.write_text(MARK + "\n", encoding="utf-8-sig")
        self.git("init", "-q", "-b", "main")
        for file in (".gitignore", "tools/audit.py", ".githooks/pre-commit", ".githooks/pre-push"):
            target = self.repo / file
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(SOURCE / file, target)
            if file.startswith(".githooks"):
                target.chmod(0o755)
        self.commit("base")

    def invoke(self, *args, status=0, input_text="", **env):
        result = subprocess.run(args, cwd=self.repo, env={**self.env, **env},
                                input=input_text.encode(), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, timeout=30)
        output = result.stdout.decode("utf-8", errors="replace")
        self.assertEqual(result.returncode, status, output)
        return output

    def git(self, *args, **options):
        return self.invoke("git", *args, **options)

    def audit(self, *args, **options):
        return self.invoke(sys.executable, "-B", "tools/audit.py", *args, **options)

    def commit(self, message, **identity):
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, **identity)
        return self.git("rev-parse", "HEAD").strip()

    def hook(self, name, updates="", **options):
        args = ["-c", "core.hooksPath=.githooks", "-c",
                "nmdphone.python=" + Path(sys.executable).as_posix(), "hook", "run"]
        if name == "pre-push":
            path = self.base / "updates"
            path.write_bytes(updates.encode())
            args.append("--to-stdin=" + path.as_posix())
        return self.git(*args, name, **options)

    def test_markers_required_for_release_only(self):
        self.marker_file.write_text(" \n", encoding="utf-8")
        for mode in ((), ("--head",)):
            result = self.audit(*mode)
            self.assertIn("private_markers=0", result)
            self.assertIn("non-release", result)
        for mode in (("--index",), ("--push", "HEAD"), ("--pre-push",)):
            self.assertIn("private_markers=0", self.audit(*mode, status=2))
        self.marker_file.unlink()
        self.assertIn("private_markers=0", self.hook("pre-commit", status=2))
        self.assertIn("private_markers=0", self.hook("pre-push", status=2))
        self.audit("--index", LOCALAPPDATA=str(self.repo), status=2)
        result = self.audit("--index", NMD_PRIVATE_MARKERS="alphaFixture| betaFixture\ngammaFixture")
        self.assertIn("private_markers=3", result)

    def test_index_scans_staged_bytes_and_hook(self):
        file = self.repo / "file.txt"
        file.write_text(MARK.lower(), encoding="utf-8")
        self.git("add", "file.txt")
        file.write_text("safe", encoding="utf-8")
        self.audit("--head")
        result = self.hook("pre-commit", status=1)
        self.assertIn("private marker", result)
        self.assertNotIn(MARK.lower(), result)
        self.git("add", "file.txt")
        file.write_text(MARK, encoding="utf-8")
        self.hook("pre-commit")
        self.assertIn("private marker", self.audit(status=1))

    def test_ignored_locals_are_never_allowed_in_index(self):
        (self.repo / "build").mkdir()
        (self.repo / "build/classes.dex").write_bytes(b"\0")
        (self.repo / "build/notes.txt").write_text("safe", encoding="utf-8")
        (self.repo / "config.local.ps1").write_text(MARK, encoding="utf-8")
        self.audit("--head")
        self.git("add", "-f", "build/notes.txt", "config.local.ps1")
        self.assertIn("local", self.audit("--index", status=1))
        self.assertIn("private marker", self.audit(status=1))
        self.git("commit", "-qm", "fixture")
        self.assertIn("private marker", self.audit("--push", "HEAD", status=1))

    def test_deleted_history_and_multiple_push_updates(self):
        base = self.git("rev-parse", "HEAD").strip()
        file = self.repo / "removed.txt"
        file.write_text(MARK, encoding="utf-8")
        interim = self.commit("intermediate")
        file.unlink()
        tip = self.commit("clean again")
        self.audit("--head")
        self.assertIn("commits=3", self.audit("--push", "HEAD", status=1))
        zero = "0" * len(base)
        clean = f"refs/heads/old {base} refs/heads/main {zero}\n"
        delete = f"(delete) {zero} refs/heads/old {base}\n"
        self.hook("pre-push", clean + delete)
        # A local replacement must not hide the actual pushed ancestry.
        self.git("replace", interim, base)
        update = f"HEAD {tip} refs/heads/feature {base}\n"
        result = self.hook("pre-push", clean + update, status=1)
        self.assertIn("commits=3", result)
        self.assertIn("private marker", result)
        self.assertNotIn(MARK, result)

    def test_second_merge_parent_is_checked(self):
        self.git("checkout", "-qb", "side")
        self.commit(MARK)
        self.git("checkout", "-q", "main")
        self.commit("main line")
        self.git("merge", "-q", "--no-ff", "side", "-m", "merge side")
        self.audit("--head")
        output = self.audit("--push", "main", status=1)
        self.assertIn("commits=4", output)
        self.assertEqual(output.count("private marker"), 1)

    def test_all_names_are_scanned_for_a_reused_blob(self):
        (self.repo / "safe").write_text("shared", encoding="utf-8")
        self.commit("ordinary file")
        file = self.repo / MARK
        file.write_text("shared", encoding="utf-8")
        self.git("add", "-A")
        self.assertIn("private marker", self.audit("--index", status=1))
        self.commit("alias")
        file.unlink()
        self.commit("remove alias")
        result = self.audit("--push", "main", status=1)
        self.assertIn("private marker", result)
        self.assertNotIn(MARK, result)

    def test_author_committer_and_messages(self):
        for role in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
            identity = {role: "other-fixture"}
            self.assertIn("unexpected identity", self.audit("--index", status=1, **identity))
            self.commit("other name", **identity)
            self.assertIn("unexpected identity", self.audit("--head", status=1))
        self.commit(MARK)
        self.commit("clean")
        self.audit("--head")
        output = self.audit("--push", "HEAD", status=1)
        self.assertEqual(output.count("unexpected identity"), 2)
        self.assertIn("private marker", output)
        self.assertNotIn(MARK, output)

    def test_tag_and_destination_ref(self):
        self.git("tag", "-a", "version", "-m", MARK)
        self.audit("--push", "HEAD")
        output = self.audit("--push", "version", status=1)
        self.assertIn("tags=1", output)
        self.assertIn("private marker", output)
        tip = self.git("rev-parse", "HEAD").strip()
        update = f"HEAD {tip} refs/heads/{MARK} {'0' * len(tip)}\n"
        self.assertIn("private marker", self.audit("--pre-push", input_text=update, status=1))
        self.audit("--pre-push", input_text="incomplete\n", status=2)
        self.audit("--pre-push", input_text=update.replace(tip, "f" * len(tip)), status=2)

    def test_binary_links_and_generic_rules(self):
        (self.repo / "binary").write_bytes(b"test\x00fixture")
        email = "invalid-fixture" + "@" + "example.invalid"
        (self.repo / "address").write_text(email, encoding="utf-8")
        self.git("add", "binary", "address")
        oid = self.git("rev-parse", ":address").strip()
        self.git("update-index", "--add", "--cacheinfo", "120000", oid, "link")
        output = self.audit("--index", status=1)
        self.assertIn("non-regular", output)
        self.assertIn("binary/size", output)
        self.assertIn("social", output)
        self.assertNotIn(email, output)

    def test_oversized_object_and_unreadable_markers(self):
        (self.repo / "large").write_bytes(b"x" * (1024 * 1024))
        self.git("add", "large")
        self.assertIn("size limit", self.audit("--index", status=2))
        for bad in (b"\xff", b"a\0b\0"):
            self.marker_file.write_bytes(bad)
            self.audit("--push", "HEAD", status=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
