"""Run actionlint.yml's real CI policy script with Bun against in-memory caller repositories."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/actionlint.yml").read_text()
heredoc = lambda tag: "\n".join(line[10:] for line in WORKFLOW.split(f"<<'{tag}'\n", 1)[1].split(f"\n          {tag}\n", 1)[0].splitlines())
SCRIPT, STATE = heredoc("JS"), heredoc("STATE")
SHARED = "RSI-Software/.github/.github/workflows/"
EXCEPTIONS = ROOT / ".github/ci-policy-exceptions.yml"


def caller(name, reusable, on=None):
    return {"name": name, "on": on or {"pull_request": None}, "jobs": {"call": {"uses": SHARED + reusable + "@main"}}}


ALIGNED = {
    # The org starter, beside the callers it names, warns nothing.
    "ci.yml": (ROOT / "workflow-templates/ci.yml").read_text(),
    "pr-title.yml": caller("PR title", "pr-title.yml", {"pull_request": {"types": ["opened", "edited"]}}),
    "actionlint.yml": caller("actionlint", "actionlint.yml"),
}

DRIFTED = {
    "ci.yml": {
        "on": {"pull_request": {"types": ["opened", "edited"]}, "push": None},
        "concurrency": {"group": "ci", "cancel-in-progress": True},
        "jobs": {
            "lint": {"runs-on": "ci", "steps": [
                {"uses": "actions/checkout@v5", "with": {"fetch-depth": 0}},
                {"uses": "actions/setup-node@v6", "with": {"node-version": 24}},
                {"run": "npm ci && npx commitlint --from HEAD~1"}]},
            "test": {"if": "!github.event.pull_request.draft", "runs-on": "ci", "timeout-minutes": 5,
                     "steps": [{"uses": "oven-sh/setup-bun@v2"}, {"run": "bun install"}]},
            "mac": {"runs-on": "macos-15", "timeout-minutes": 5, "steps": [{"run": "true"}]},
            "box": {"runs-on": ["self-hosted", "box"], "timeout-minutes": 5, "steps": [{"run": "true"}]},
            "deploy": {"uses": SHARED + "k3s-deploy.yml@main"},
        },
    },
}
RULES = {"runner-var", "one-job", "lane", "hosted", "host", "timeout", "no-edited", "main-cancel",
         "skip-draft-stack", "shallow", "pr-title", "commitlint", "actionlint",
         "stack-lint", "k3s-pin"}
PROMOTED = {"timeout", "no-edited"}


def policy(workflows, runner="ci", exceptions=(), states=(), visibility="private", event="pull_request"):
    """Run the policy; states maps file to API state, and None serves an API error."""
    class Api(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"workflows": [{"path": f".github/workflows/{f}", "state": s} for f, s in dict(states or {}).items()]}).encode()
            self.send_response(200 if states is not None else 500)
            self.end_headers()
            self.wfile.write(body)
        log_message = lambda *_: None
    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with server, tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".github/workflows").mkdir(parents=True)
        for name, body in workflows.items():
            (root / ".github/workflows" / name).write_text(body if isinstance(body, str) else json.dumps(body))
        (root / "vite.config.ts").write_text("export default {}\n")
        # A rules copy never exempts a repo from stack-lint.
        (root / "stack.oxlintrc.json").write_text("{}\n")
        script = root / "ci-policy.js"
        script.write_text(SCRIPT)
        (root / "exceptions.yml").write_text(json.dumps(list(exceptions)))
        (root / "state.js").write_text(STATE)
        env = {"PATH": os.environ["PATH"], "RSI_CI_RUNNER": runner, "GITHUB_EVENT_NAME": event, "REPOSITORY_VISIBILITY": visibility, "GITHUB_REPOSITORY": "RSI-Software/example",
               "CI_POLICY_EXCEPTIONS": (root / "exceptions.yml").as_uri(), "RUNNER_TEMP": directory,
               "GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}"}
        state = subprocess.run(["bun", str(root / "state.js"), str(root / "disabled-workflows")], cwd=root, env=env, capture_output=True, text=True)
        run = subprocess.run(["bun", str(script)], cwd=root, env=env, capture_output=True, text=True)
        server.shutdown()
        return run.returncode, state.stdout + state.stderr + run.stdout + run.stderr


class CiPolicy(unittest.TestCase):
    def test_aligned_caller_warns_nothing(self):
        code, out = policy(ALIGNED)
        self.assertEqual((code, re.findall(r"^::\w+.*$", out, re.M)), (0, []), out)

    def test_each_rule_flags_drift_and_only_promoted_rules_fail(self):
        # actionlint.yml quotes each written exception in its hints; quotes never waive a rule.
        for event, promoted in (("pull_request", PROMOTED), ("push", PROMOTED), ("schedule", PROMOTED | {"runner-var"})):
            code, out = policy({**DRIFTED, "actionlint.yml": WORKFLOW}, runner="", event=event)
            found = lambda level: set(re.findall(rf"^::{level}.*title=ci-policy ([\w-]+)::", out, re.M))
            self.assertEqual((code, found("error")), (2, promoted), out)
            self.assertEqual(found("warning") | found("error"), RULES, out)

    def test_title_caller_on_push_warns(self):
        for types in (["opened", "synchronize"], None):
            on = {"pull_request": {"types": types} if types else None}
            code, out = policy({**ALIGNED, "pr-title.yml": caller("PR title", "pr-title.yml", on)})
            self.assertEqual((code, re.findall(r"^::warning.*title=ci-policy ([\w-]+)::", out, re.M)), (0, ["title-push"]), out)

    def test_only_the_org_list_waives_and_each_waiver_prints(self):
        job = lambda runs_on: {"runs-on": runs_on, "timeout-minutes": 5, "steps": [{"run": "true"}]}
        lan = {"on": {"workflow_call": None}, "jobs": {"build": job("ci"), "zot": job("ci"), "mac": job("macos-15")}}
        waive = lambda repo, rule, **job: {"repo": repo, "rule": rule, **job, "reason": "why", "issue": "RSI-1"}
        exceptions = [waive("example", "runner-var"), waive("example", "hosted"), waive("example", "lane", job="lan.yml/zot"),
                      waive("example", "shallow"), waive("other", "lane")]
        code, out = policy({**ALIGNED, "lan.yml": "# ci-policy: allow lane needs the LAN\n" + json.dumps(lan)}, runner="", exceptions=exceptions)
        # A job-scoped entry waives only its job; an entry that waives nothing warns as stale.
        self.assertEqual((code, re.findall(r"^::(\w+).*title=ci-policy ([\w -]+)::(\w*)", out, re.M)), (0, [
            ("notice", "runner-var", "repository"), ("warning", "allow-comment", "a"), ("warning", "lane", "build"),
            ("notice", "lane", "zot"), ("notice", "hosted", "mac"), ("notice", "waived runner-var", "1"),
            ("notice", "waived hosted", "1"), ("notice", "waived lane", "lan"), ("warning", "waived shallow", "0")]), out)

    def test_edited_needs_a_title_or_body_read_outside_comments(self):
        def body(read):
            job = {"if": "!github.event.pull_request.draft", "runs-on": "${{ vars.RSI_CI_RUNNER }}", "timeout-minutes": 5, "steps": [{"run": read}]}
            return "on:\n  pull_request:\n    types: [opened, edited]\n# reads pull_request.body\njobs:\n  body: " + json.dumps(job) + "\n"
        for read, flagged in (('echo "${{ github.event.pull_request.body }}"', False),
                              ('gh api "repos/x/pulls/${N}" --jq .body > body.md', False),
                              ('gh api "repos/x/pulls/${N}/comments" --jq ".[].body"', True),
                              ("echo \"PR #1 ${{ format('#{0}', github.event.pull_request.body) }}\"", False),
                              ("true;# pull_request.body", True), ("true&&# pull_request.body", True), ("true", True)):
            out = policy({**ALIGNED, "body.yml": body(read)})[1]
            self.assertEqual("ci-policy no-edited" in out, flagged, out)

    def test_edited_alone_may_rerun_ci_on_a_base_retarget(self):
        gate = "!github.event.pull_request.draft && github.event.changes.base != null"
        def retarget(types, cond):
            return {"on": {"pull_request": {"types": types}}, "jobs": {"ci": {"if": cond, "uses": "./.github/workflows/ci.yml"}}}
        for types, cond, flagged in ((["edited"], gate, False), (["edited"], "!github.event.pull_request.draft", True),
                                     (["edited"], "github.base_ref == 'main'", True), (["opened", "edited"], gate, True)):
            out = policy({**ALIGNED, "retarget.yml": retarget(types, cond)})[1]
            self.assertEqual("ci-policy no-edited" in out, flagged, (types, cond, out))

    def test_public_repository_skips_runner_variable_and_free_hosted_runners(self):
        # Standard GitHub-hosted runners are free on public repositories; other labels, such as larger runners, bill them anyway.
        job = lambda runs_on: {"runs-on": runs_on, "timeout-minutes": 5, "steps": [{"run": "true"}]}
        mix = {**job("${{ matrix.os }}"), "strategy": {"matrix": {"os": ["ubuntu-latest"], "include": [{"os": "macos-15-xlarge"}]}}}
        hosted = {"on": {"workflow_call": None}, "jobs": {"std": job("ubuntu-latest"), "big": job("ubuntu-24.04-16core"), "mix": mix}}
        found = lambda out: re.findall(r"^::(\w+).*title=ci-policy ([\w-]+)::(\w*)", out, re.M)
        code, out = policy({**ALIGNED, "hosted.yml": hosted}, runner="", visibility="public")
        self.assertEqual((code, found(out)), (0, [("notice", "runner-var", "a"), ("warning", "hosted", "big"), ("warning", "hosted", "mix"), ("notice", "hosted", "a")]), out)
        self.assertIn("a public repository; 1 job(s)", out)
        code, out = policy({**ALIGNED, "hosted.yml": hosted})
        self.assertEqual((code, found(out)), (0, [("warning", "hosted", "std"), ("warning", "hosted", "big"), ("warning", "hosted", "mix")]), out)

    def test_paths_filtered_pull_request_runs_every_stack_layer(self):
        # GitHub filters a stack's top layer against the layer below, so a paths-filtered workflow skips drafts only (RSI-870).
        job = {"if": "!github.event.pull_request.draft", "runs-on": "${{ vars.RSI_CI_RUNNER }}", "timeout-minutes": 5, "steps": [{"run": "true"}]}
        for key, warns in (("paths", []), ("paths-ignore", []), ("branches", ["skip-draft-stack"])):
            code, out = policy({**ALIGNED, "scoped.yml": {"on": {"pull_request": {key: ["src/**"]}}, "jobs": {"test": job}}})
            self.assertEqual(re.findall(r"^::warning.*title=ci-policy ([\w-]+)::", out, re.M), warns, out)

    def test_org_list_entries_are_complete_and_unique(self):
        entries = subprocess.run(["bun", "-e", "console.log(JSON.stringify(Bun.YAML.parse(await Bun.file(process.argv[1]).text())))", str(EXCEPTIONS)],
                                 capture_output=True, text=True, check=True).stdout
        pairs = []
        for e in json.loads(entries):
            self.assertIn(set(e) - {"job"}, [{"repo", "rule", "reason", "issue"}], e)
            if "job" in e: self.assertRegex(e["job"], r"^[\w.-]+\.ya?ml/[\w-]+$", e)
            self.assertIn(e["rule"], set(re.findall(r'report\("([\w-]+)"', SCRIPT)), e)
            self.assertRegex(e["issue"], r"^(RSI|VONE|FIX)-\d+$", e)
            self.assertTrue(e["reason"].strip(), e)
            pairs.append((e["repo"], e["rule"], e.get("job")))
        self.assertEqual(len(pairs), len(set(pairs)), pairs)

    def test_disabled_workflows_skip_until_enabled_and_an_unread_state_checks_all(self):
        bare = {"on": {"push": None}, "jobs": {"build": {"runs-on": "${{ vars.RSI_CI_RUNNER }}", "steps": [{"run": "true"}]}}}
        workflows = {**ALIGNED, "upstream.yml": bare, "fork.yml": bare}
        timeouts = lambda out: re.findall(r"^::error file=\.github/workflows/([\w.]+),.*title=ci-policy timeout::", out, re.M)
        for states, checked, notice in (({"upstream.yml": "disabled_manually", "fork.yml": "active"}, ["fork.yml"], "upstream.yml,title=workflow skipped::disabled_manually"),
                                        ({"upstream.yml": "active", "fork.yml": "active"}, ["fork.yml", "upstream.yml"], None),
                                        (None, ["fork.yml", "upstream.yml"], "title=workflow state::unreadable (HTTP 500)")):
            code, out = policy(workflows, states=states)
            self.assertEqual((code, timeouts(out)), (2, checked), out)
            if notice: self.assertIn(notice, out)

    def test_lane_without_its_route_fails(self):
        route = "fromJSON(vars.RSI_CI_RUNNER == 'ci' && vars.RSI_CI_ROUTE || '{}')"
        job = lambda runs_on, **extra: {"runs-on": runs_on, "timeout-minutes": 5, "steps": [{"run": "true"}], **extra}
        workflows = {**ALIGNED, "lanes.yml": {"on": {"schedule": [{"cron": "0 0 * * *"}]}, "jobs": {
            "routed": job("${{ " + route + "['ci-heavy'] || vars.RSI_CI_RUNNER == 'ci' && 'ci-heavy' || vars.RSI_CI_RUNNER || 'blacksmith-4vcpu-ubuntu-2404' }}"),
            "unrouted": job("${{ vars.RSI_CI_RUNNER == 'ci' && 'ci-heavy' || vars.RSI_CI_RUNNER || 'blacksmith-4vcpu-ubuntu-2404' }}"),
            "other-lane": job("${{ " + route + "['ci'] || vars.RSI_CI_RUNNER == 'ci' && 'ci-docker' || vars.RSI_CI_RUNNER || 'blacksmith-4vcpu-ubuntu-2404' }}"),
            "ignores-hatch": job("${{ fromJSON(vars.RSI_CI_ROUTE || '{}')['ci'] || vars.RSI_CI_RUNNER || 'blacksmith-4vcpu-ubuntu-2404' }}"),
            "matrix": job("${{ matrix.runner }}", strategy={"matrix": {"include": [{"runner": "${{ vars.RSI_CI_RUNNER || 'blacksmith-4vcpu-ubuntu-2404' }}"}]}}),
        }}}
        code, out = policy(workflows)
        self.assertEqual(code, 2, out)
        self.assertEqual(re.findall(r"^::error.*title=ci-policy route::(\S+):", out, re.M),
                         ["unrouted", "other-lane", "ignores-hatch", "matrix"], out)


if __name__ == "__main__":
    unittest.main()
