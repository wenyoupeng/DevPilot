"""Offline integration tests against disposable local Git repositories."""

import subprocess
import tempfile
import unittest
from pathlib import Path

_FIXTURES = tempfile.TemporaryDirectory(prefix="devpilot-sync-tests-")
ROOT = Path(_FIXTURES.name)
from devpilot.sync import engine as sync

REAL_GIT = sync.git


def command(repo, *args, data=None):
    p = subprocess.run(
        ["git", "-C", str(repo), *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    if p.returncode:
        raise AssertionError((args[0], p.stderr.decode(errors="replace")))
    return p.stdout.decode().strip()


class Integration(unittest.TestCase):
    def setUp(self):
        # Keep fixtures for review. No user directories are removed.
        self.root = Path(tempfile.mkdtemp(prefix="case-", dir=ROOT)).resolve()
        self.remote = self.root / "remote.git"
        self.repo = self.root / "local"
        self.state = self.root / "state"
        self.state.mkdir()
        subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(self.remote)],
            check=True,
            capture_output=True,
        )
        self.repo.mkdir()
        command(self.repo, "init", "-b", "main")
        self.identity(self.repo)
        command(self.repo, "remote", "add", "origin", str(self.remote))
        (self.repo / ".gitignore").write_text(
            "账号管理/\n.obsidian/\nTemp/\n*.tmp\n", encoding="utf-8"
        )
        (self.repo / "note.txt").write_text("base\n", encoding="utf-8")
        (self.repo / "acme-travel").mkdir()
        (self.repo / "acme-travel" / ".keep").write_text("", encoding="utf-8")
        self.mutate_during_merge = False

        def fixture_git(repo, *args, **kwargs):
            # Only the allowlisted-origin check is adapted. All Git I/O,
            # commits, fetches, merges and pushes use real local repositories.
            if args[:2] == ("remote", "get-url"):
                return subprocess.CompletedProcess(
                    [], 0, b"https://example.com/acme/knowledge-base.git\n", b""
                )
            result = REAL_GIT(repo, *args, **kwargs)
            if self.mutate_during_merge and Path(repo) != self.repo and args and args[0] == "merge":
                (self.repo / "note.txt").write_text(
                    "editor change during merge\n", encoding="utf-8"
                )
                self.mutate_during_merge = False
            return result

        sync.git = fixture_git

    def tearDown(self):
        sync.git = REAL_GIT

    def identity(self, repo):
        command(repo, "config", "user.name", "Offline sync test")
        command(repo, "config", "user.email", "sync-test@example.invalid")

    def run_sync(self):
        return sync.synchronize(self.repo, "main", self.state, "test")

    def peer(self):
        peer = self.root / "peer"
        subprocess.run(
            ["git", "clone", str(self.remote), str(peer)], check=True, capture_output=True
        )
        self.identity(peer)
        return peer

    def publish(self, peer):
        command(peer, "add", "--all")
        command(peer, "commit", "-m", "peer change")
        command(peer, "push", "origin", "main")

    def test_common_credentials_never_reach_remote(self):
        for value in [
            "Authorization: Bearer abcdefghijklmnop",
            "api_token: abcdefghijklmnop",
            "ASIAABCDEFGHIJKLMNOP",
            "AWS_SECRET_ACCESS_KEY=abcdefghijklmnopqrstuvwxyz1234567890",
        ]:
            with self.subTest(kind=value.split(":")[0].split("=")[0]):
                (self.repo / "note.txt").write_text(value, encoding="utf-8")
                with self.assertRaises(sync.SyncError):
                    self.run_sync()
                self.assertNotEqual(
                    subprocess.run(
                        ["git", "-C", str(self.remote), "rev-parse", "--verify", "main"],
                        capture_output=True,
                    ).returncode,
                    0,
                )

    def test_empty_remote_bootstrap_and_unchanged_repeat(self):
        first = self.run_sync()
        second = self.run_sync()
        self.assertEqual(first, second)
        self.assertEqual(command(self.remote, "rev-parse", "main"), second)

    def test_divergent_nonconflicting_changes_merge(self):
        self.run_sync()
        peer = self.peer()
        (peer / "remote.txt").write_text("remote\n")
        self.publish(peer)
        (self.repo / "local.txt").write_text("local\n")
        self.run_sync()
        self.assertEqual((self.repo / "remote.txt").read_text(), "remote\n")
        self.assertEqual((self.repo / "local.txt").read_text(), "local\n")
        self.assertEqual(len(command(self.repo, "show", "-s", "--format=%P").split()), 2)

    def test_conflict_retains_live_document_and_both_histories(self):
        self.run_sync()
        peer = self.peer()
        (peer / "note.txt").write_text("remote replacement\n")
        self.publish(peer)
        remote_head = command(self.remote, "rev-parse", "main")
        (self.repo / "note.txt").write_text("local replacement\n")
        with self.assertRaisesRegex(sync.SyncError, "Merge stopped"):
            self.run_sync()
        self.assertEqual((self.repo / "note.txt").read_text(), "local replacement\n")
        self.assertEqual(command(self.repo, "ls-files", "-u"), "")
        self.assertEqual(command(self.remote, "rev-parse", "main"), remote_head)
        self.assertTrue((self.state / "test-merge").is_dir())
        with self.assertRaisesRegex(sync.SyncError, "Previous merge workspace"):
            self.run_sync()

    def test_resolved_conflict_can_be_adopted_and_pushed(self):
        self.run_sync()
        peer = self.peer()
        (peer / "note.txt").write_text("remote replacement\n")
        self.publish(peer)
        (self.repo / "note.txt").write_text("local replacement\n")
        with self.assertRaises(sync.SyncError):
            self.run_sync()
        scratch = self.state / "test-merge"
        (scratch / "note.txt").write_text("reviewed local and remote resolution\n")
        command(scratch, "add", "note.txt")
        command(scratch, "commit", "-m", "resolve fixture conflict")
        result = sync.synchronize(self.repo, "main", self.state, "test", resume_merge=True)
        self.assertEqual(
            (self.repo / "note.txt").read_text(), "reviewed local and remote resolution\n"
        )
        self.assertEqual(command(self.remote, "rev-parse", "main"), result)
        self.assertFalse(scratch.exists())

    def test_case_variant_sensitive_path_blocked(self):
        self.run_sync()
        (self.repo / ".Obsidian").mkdir()
        (self.repo / ".Obsidian" / "state.json").write_text("{}")
        command(self.repo, "add", "-f", ".Obsidian/state.json")
        with self.assertRaisesRegex(sync.SyncError, "Excluded path"):
            self.run_sync()

    def test_remote_excluded_path_blocked_before_checkout(self):
        self.run_sync()
        peer = self.peer()
        (peer / ".obsidian").mkdir()
        (peer / ".obsidian" / "private.json").write_text("{}")
        command(peer, "add", "-f", ".obsidian/private.json")
        command(peer, "commit", "-m", "forbidden fixture")
        command(peer, "push", "origin", "main")
        with self.assertRaisesRegex(sync.SyncError, "Excluded path"):
            self.run_sync()
        self.assertFalse((self.repo / ".obsidian").exists())

    def test_tracked_symlink_blocked(self):
        self.run_sync()
        oid = command(self.repo, "hash-object", "-w", "--stdin", data=b"../outside.txt")
        command(self.repo, "update-index", "--add", "--cacheinfo", "120000," + oid + ",link")
        with self.assertRaisesRegex(sync.SyncError, "Only regular files"):
            self.run_sync()

    def test_extensionless_secret_blocked(self):
        self.run_sync()
        (self.repo / "deploy").write_text("-----BEGIN " + "OPENSSH PRIVATE KEY-----\nfixture\n")
        with self.assertRaisesRegex(sync.SyncError, "Potential credential"):
            self.run_sync()
        self.assertIn("PRIVATE KEY", (self.repo / "deploy").read_text())

    def test_navigation_preserves_custom_notes(self):
        self.run_sync()
        nav = self.repo / "acme-travel" / "知识导航.md"
        nav.write_text(
            nav.read_text(encoding="utf-8") + "\nMy custom navigation note.\n", encoding="utf-8"
        )
        (self.repo / "acme-travel" / "new.md").write_text("# New note\n", encoding="utf-8")
        self.run_sync()
        self.assertIn("My custom navigation note.", nav.read_text(encoding="utf-8"))
        self.assertIn("new.md", nav.read_text(encoding="utf-8"))

    def test_legacy_navigation_block_is_replaced_in_place(self):
        self.run_sync()
        nav = self.repo / "acme-travel" / "知识导航.md"
        legacy = (
            nav.read_text(encoding="utf-8")
            .replace("DEVPILOT_NAV_BEGIN", "WEN_KB_NAV_BEGIN")
            .replace("DEVPILOT_NAV_END", "WEN_KB_NAV_END")
        )
        nav.write_text("custom before\n" + legacy + "custom after\n", encoding="utf-8")
        self.run_sync()
        text = nav.read_text(encoding="utf-8")
        assert text.count("DEVPILOT_NAV_BEGIN") == 1 and "WEN_KB_NAV" not in text
        assert text.startswith("custom before\n") and text.endswith("custom after\n")

    def test_organization_namespace_navigation(self):
        self.run_sync()
        company = self.repo / "acme-travel"
        (company / "模板").mkdir(parents=True)
        (company / "模板" / "经验模板.md").write_text("# Template\n", encoding="utf-8")
        (company / "开发规范").mkdir()
        (company / "开发规范" / "AI规范.md").write_text("# AI rules\n", encoding="utf-8")
        self.run_sync()
        text = (company / "知识导航.md").read_text(encoding="utf-8")
        self.assertIn("开发与 AI 规范（1）", text)
        self.assertIn("工作模板（1）", text)
        self.assertIn("](%E6%A8%A1%E6%9D%BF/", text)
        self.assertNotIn("note.txt", text)

    def test_managed_navigation_edit_stops_without_overwrite(self):
        self.run_sync()
        nav = self.repo / "acme-travel" / "知识导航.md"
        text = nav.read_text(encoding="utf-8").replace(
            "# DevPilot知识库", "# User-modified DevPilot知识库"
        )
        nav.write_text(text, encoding="utf-8")
        with self.assertRaisesRegex(sync.SyncError, "manually edited"):
            self.run_sync()
        self.assertEqual(nav.read_text(encoding="utf-8"), text)

    def test_windows_reserved_name_blocked(self):
        self.run_sync()
        oid = command(self.repo, "hash-object", "-w", "--stdin", data=b"fixture")
        command(
            self.repo,
            "-c",
            "core.protectNTFS=false",
            "update-index",
            "--add",
            "--cacheinfo",
            "100644," + oid + ",CON.md",
        )
        with self.assertRaisesRegex(sync.SyncError, "not safe for Windows"):
            sync.check_secrets(self.repo)

    def test_missing_organization_stops_before_committing_deletions(self):
        self.run_sync()
        before = command(self.repo, "rev-parse", "HEAD")
        source = self.repo / "acme-travel"
        destination = self.repo / "company-withheld"
        self.assertEqual(source.resolve().parent, self.repo.resolve())
        self.assertEqual(destination.resolve().parent, self.repo.resolve())
        command(self.repo, "mv", "acme-travel", "company-withheld")
        with self.assertRaisesRegex(sync.SyncError, "real directory"):
            self.run_sync()
        self.assertEqual(command(self.repo, "rev-parse", "HEAD"), before)

    def test_concurrent_editor_changes_retained(self):
        self.run_sync()
        peer = self.peer()
        (peer / "remote.txt").write_text("remote\n")
        self.publish(peer)
        before = command(self.repo, "rev-parse", "HEAD")
        self.mutate_during_merge = True
        with self.assertRaisesRegex(sync.SyncError, "Documents changed"):
            self.run_sync()
        self.assertEqual((self.repo / "note.txt").read_text(), "editor change during merge\n")
        self.assertEqual(command(self.repo, "rev-parse", "HEAD"), before)
        self.assertFalse((self.repo / "remote.txt").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
