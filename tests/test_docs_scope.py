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


def scope(files, base=None, event="pull_request", docs="docs/ *.md"):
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
        output = repo / "output"
        output.touch()
        result = subprocess.run(["bash", "-eo", "pipefail", "-c", SCRIPT], cwd=repo, capture_output=True, text=True,
                                env={**os.environ, "BASE": sha if base is None else base, "DOCS": docs,
                                     "GITHUB_EVENT_NAME": event, "GITHUB_OUTPUT": str(output)})
        assert result.returncode == 0, result.stderr
        return output.read_text().strip()


class DocsScope(unittest.TestCase):
    def test_docs_only_skips_code(self):
        self.assertEqual(scope(["docs/guide.md", "README.md", "docs/img.png"]), "")

    def test_mixed_change_runs_code(self):
        self.assertEqual(scope(["docs/guide.md", "app.ts"]), "code=true")

    def test_nested_markdown_is_docs(self):
        self.assertEqual(scope(["apps/web/README.md"]), "")

    def test_narrowed_docs_input(self):
        self.assertEqual(scope(["docs/tested.md"], docs="README.md"), "code=true")

    def test_unknown_scope_fails_open(self):
        for base, event in [("", "pull_request"), ("0" * 40, "push"), ("f" * 40, "pull_request"), (None, "workflow_dispatch")]:
            with self.subTest(base=base, event=event):
                self.assertEqual(scope(["docs/guide.md"], base=base, event=event), "code=true")


if __name__ == "__main__":
    unittest.main()
