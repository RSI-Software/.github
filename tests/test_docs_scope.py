"""Run the docs-scope action's script against throwaway git repositories."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ACTION = (ROOT / "actions/docs-scope/action.yml").read_text()
SCRIPT = "\n".join(line[8:] for line in ACTION.split("      run: |\n", 1)[1].splitlines())


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def run_scope(repo, **env):
    output = repo / "output"
    output.write_text("")
    result = subprocess.run(["bash", "-eo", "pipefail", "-c", SCRIPT], cwd=repo, capture_output=True, text=True,
                            env={**os.environ, "DOCS": "docs/ *.md", "GITHUB_OUTPUT": str(output), **env})
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def scope(files, base=None, docs="docs/ *.md"):
    """Commit files on top of a base commit; return the action's `code` output."""
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory)
        git(repo, "init", "-q")
        (repo / "app.ts").write_text("base\n")
        (repo / "README.md").write_text("base\n")  # a root match would expand an unquoted *.md
        git(repo, "add", "."), git(repo, "commit", "-qm", "base")
        sha = git(repo, "rev-parse", "HEAD")
        for name in files:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text("change\n")
        git(repo, "add", "."), git(repo, "commit", "-qm", "change")
        return run_scope(repo, BASE=sha if base is None else base, DOCS=docs).get("code", "")


class DocsScope(unittest.TestCase):
    def test_pr_uses_the_tested_merge_even_when_the_event_base_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-q", "-b", "main")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            old = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-qc", "topic")
            (repo / "README.md").write_text("docs")
            git(repo, "add", "."), git(repo, "commit", "-qm", "docs")
            head = git(repo, "rev-parse", "HEAD")
            git(repo, "switch", "-q", "main")
            (repo / "app.ts").write_text("unrelated")
            git(repo, "add", "."), git(repo, "commit", "-qm", "main moved")
            parent = git(repo, "rev-parse", "HEAD")
            git(repo, "merge", "-q", "--no-edit", "topic")
            merge = git(repo, "rev-parse", "HEAD")
            event = dict(GITHUB_EVENT_NAME="pull_request", GITHUB_SHA=merge, PR_MERGE="true", PR_HEAD=head, BASE=old)
            shallow = repo / "shallow"
            git(repo, "clone", "-q", "--depth=2", repo.as_uri(), str(shallow))
            git(shallow, "remote", "remove", "origin")
            self.assertEqual(run_scope(shallow, **event), {"base": parent})
            # A stack includes earlier layers. A mismatch or an incomplete checkout must never skip.
            self.assertEqual(run_scope(repo, **event, IS_STACK="true", STACK_BASE=old), {"base": old, "code": "true"})
            self.assertEqual(run_scope(repo, **event, IS_STACK="true"), {"code": "true"})
            for overrides in ({"PR_HEAD": parent}, {"GITHUB_SHA": head}, {"PR_MERGE": "false"}):
                self.assertEqual(run_scope(shallow, **(event | overrides)), {"code": "true"})
            git(shallow, "checkout", "-q", head)
            self.assertEqual(run_scope(shallow, **(event | {"GITHUB_SHA": head})), {"code": "true"})

    def test_push_keeps_its_previous_head(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-q")
            git(repo, "commit", "--allow-empty", "-qm", "base")
            base = git(repo, "rev-parse", "HEAD")
            (repo / "app.ts").write_text("code")
            git(repo, "add", "."), git(repo, "commit", "-qm", "code")
            git(repo, "commit", "--allow-empty", "-qm", "tip")
            self.assertEqual(run_scope(repo, GITHUB_EVENT_NAME="push", PR_MERGE="true", BASE=base),
                             {"base": base, "code": "true"})

    def test_docs_only_skips_code(self):
        self.assertEqual(scope(["docs/guide.md", "README.md", "docs/img.png"]), "")

    def test_mixed_change_runs_code(self):
        self.assertEqual(scope(["docs/guide.md", "app.ts"]), "true")

    def test_nested_markdown_is_docs(self):
        self.assertEqual(scope(["apps/web/README.md"]), "")

    def test_narrowed_docs_input(self):
        self.assertEqual(scope(["docs/tested.md"], docs="README.md"), "true")

    def test_unknown_scope_fails_open(self):
        for base in ["", "0" * 40, "f" * 40]:
            with self.subTest(base=base):
                self.assertEqual(scope(["docs/guide.md"], base=base), "true")


if __name__ == "__main__":
    unittest.main()
