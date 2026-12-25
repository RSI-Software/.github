"""Run k3s-preview.yml's real scripts, in job order, against a stand-in for k3s-hq, GitHub and its OIDC issuer."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import unittest

from test_k3s_deploy import POST, REGISTRY, RENDER, ROOT, script

WORKFLOW = ROOT / ".github/workflows/k3s-preview.yml"
DOC = json.loads(subprocess.run(
    ["bun", "-e", "console.log(JSON.stringify(Bun.YAML.parse(await Bun.file(process.argv[1]).text())))", str(WORKFLOW)],
    check=True, capture_output=True, text=True).stdout)
REPO = "RSI-Software/shop"
MERGE = "a" * 40
MARKER = "<!-- k3s-preview -->"
BOT = {"login": "github-actions[bot]"}
STAGING_API = "http://releases.hq-staging.svc:8792/api"


def app(name, *repositories):
    image = f"{REGISTRY}/{repositories[0]}"
    objects = json.dumps({"kind": "Deployment", "metadata": {"name": name}, "spec": {"image": image}})
    return {"app": name, "images": [{"repository": r, "build-args": f"COMMIT={MERGE}"} for r in repositories],
            "manifests": f"echo '{objects}' > \"$K3S_DEPLOY_OUT/app.json\""}


class StandIn(BaseHTTPRequestHandler):
    """The preview contract: who may call what, one namespace per pull request, at most `limit` of them."""

    def log_message(self, *_):
        pass

    def answer(self, status, *lines):
        self.send_response(status)
        self.end_headers()
        for line in lines:
            self.wfile.write(json.dumps(line).encode() + b"\n")

    def handle_one(self):
        s = self.server.state
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        path, _, query = self.path.partition("?")
        if path == "/token":
            s["audiences"].append(re.search(r"\baudience=([^&]+)", query)[1])
            return self.answer(200, {"value": base64.urlsafe_b64encode(json.dumps(s["claims"]).encode()).decode()})
        s["calls"].append((self.command, path, body))
        if path.startswith("/github/"):
            return self.github(path.removeprefix("/github"), query, body)
        if not self.headers["authorization"]:
            return self.answer(401, {"error": "preview token missing"})
        claims = json.loads(base64.urlsafe_b64decode(self.headers["authorization"].removeprefix("Bearer ")))
        if path not in ("/api/previews", "/api/staging/previews") or "/k3s-preview.yml@" not in claims["job_workflow_ref"]:
            return self.answer(403, {"error": "release token is not from the shared k3s-deploy workflow"})
        number = re.fullmatch(r"refs/pull/(\d+)/merge", claims["ref"])
        if not number and claims["ref"] != "refs/heads/main":
            return self.answer(403, {"error": "preview token is from neither a pull request nor main"})
        return self.engine(s, int(number[1]) if number else None, body)

    def engine(self, s, number, body):
        previews = s["previews"]
        if self.command == "GET":
            return self.answer(200, {"previews": sorted(previews)}) if number is None else self.answer(403, {"error": "main only"})
        if self.command == "DELETE":
            gone = [number] if number else body["closed"]
            for each in gone:
                previews.pop(each, None)
            return self.answer(200, {"removed": gone})
        if number is None:
            return self.answer(403, {"error": "only a pull request's token makes a preview"})
        if number not in previews and len(previews) >= s["limit"]:
            return self.answer(409, {"error": f"{s['limit']} previews are up, the most at once; close a pull request that has one, then run this again"})
        if s.get("lost"):
            return self.answer(200, {"error": "gone"})
        name = body["app"]
        running = {"app": name, "state": "running"}
        if name in s["broken"]:
            return self.answer(200, running, {"app": name, "state": "failed", "stage": "checks", "undo": "done", "error": s["broken"][name]})
        previews.setdefault(number, {})[name] = body["objects"]
        return self.answer(200, running, running, {
            "app": name, "state": "released", "url": f"https://{name}--pr-{number}-{'staging--staging' if '/staging/' in self.path else 'shop'}.rsi.nz"})

    def github(self, path, query, body):
        s = self.server.state
        if s["github_down"]:
            return self.answer(502, {"message": "Server Error"})
        if pull := re.fullmatch(rf"/repos/{REPO}/pulls/(\d+)", path):
            return self.answer(200, {"state": s["pulls"][int(pull[1])]})
        if path.endswith("/comments") and self.command == "GET":
            page = int(re.search(r"\bpage=(\d+)", query)[1])
            own = [c for c in s["comments"] if "pr" not in c or f"/issues/{c['pr']}/" in path]
            return self.answer(200, own[(page - 1) * 100:page * 100])
        if path.endswith("/comments"):
            s["comments"].append({"id": 9000 + len(s["comments"]), "user": BOT, "body": body["body"]})
            return self.answer(201, {})
        comment = next(c for c in s["comments"] if c["id"] == int(path.rsplit("/", 1)[1]))
        comment["body"] = body["body"]
        return self.answer(200, {})

    do_GET = do_POST = do_DELETE = do_PATCH = handle_one


def runs(job, *, event="pull_request", action="synchronize", ref="refs/pull/12/merge", draft=False, head=REPO, needs=None):
    """Whether GitHub would start the job: its real `if:`, read as JavaScript, which these few operators share."""
    github = {"event_name": event, "ref": ref, "repository": REPO, "event": {"action": action, "pull_request": {
        "draft": draft, "head": {"repo": {"full_name": head}}}} if event == "pull_request" else {"pull_request": {"head": {"repo": {}}}}}
    code = """const [cond, github, needs, inputs] = JSON.parse(process.argv[1]);
      const js = cond.trim().replace(/^\\$\\{\\{([\\s\\S]*)\\}\\}$/, "$1");
      const run = new Function("github", "needs", "inputs", "startsWith", "cancelled", `return (${js})`);
      console.log(Boolean(run(github, needs, inputs, (a, b) => String(a).startsWith(b), () => false)))"""
    out = subprocess.run(["bun", "-e", code, json.dumps([DOC["jobs"][job]["if"], github, needs or {}, {}])],
                         check=True, capture_output=True, text=True).stdout
    return out.strip() == "true"


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="k3s-preview-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.state = self.server.state = {"calls": [], "audiences": [], "previews": {}, "limit": 10, "broken": {}, "pulls": {},
                                          "comments": [], "github_down": False, "claims": {}}
        self.at("refs/pull/12/merge")
        self.engine_name = "live"
        self.jobs = 0

    def at(self, ref):
        self.ref = ref
        self.state["claims"] = {"ref": ref, "sha": MERGE, "repository": REPO,
                                "job_workflow_ref": f"RSI-Software/.github/.github/workflows/k3s-preview.yml@{'c' * 40}"}

    def job(self, event="pull_request", **env):
        """A fresh runner: its own temporary directory and environment."""
        self.jobs += 1
        temp = self.dir / f"job-{self.jobs}"
        temp.mkdir()
        base = f"http://127.0.0.1:{self.server.server_port}"
        return temp, dict(os.environ, RUNNER_TEMP=str(temp), GITHUB_OUTPUT=str(temp / "output"), GITHUB_STEP_SUMMARY=str(temp / "summary"),
                          GITHUB_REF=self.ref, GITHUB_EVENT_NAME=event, GITHUB_REPOSITORY=REPO, GITHUB_API_URL=f"{base}/github",
                          GITHUB_TOKEN="gh-token", ACTIONS_ID_TOKEN_REQUEST_URL=f"{base}/token?v=1", ACTIONS_ID_TOKEN_REQUEST_TOKEN="ask",
                          REGISTRY=REGISTRY, SHA=MERGE, NUMBER="12", HEAD="b" * 40, ENGINE=self.engine_name,
                          RUN="https://github.example/run/1", **env)

    def step(self, name, job, path=WORKFLOW, expected=0, **env):
        temp, base = job
        engine = f"http://127.0.0.1:{self.server.server_port}/api"
        body = script(name, path).replace("https://k3s.rsi.nz/api", engine).replace(STAGING_API, f"{engine}/staging")
        done = subprocess.run(["bash", "-euo", "pipefail", "-c", body], env={**base, **env}, cwd=temp,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        if expected is not None:
            self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
        return done

    def outputs(self, job):
        return dict(line.split("=", 1) for line in (job[0] / "output").read_text().splitlines())

    def pick(self, apps, reached=""):
        job = self.job()
        self.step("Pick the changed apps", job, APPS=json.dumps(apps), REACHED=reached)
        return {key: json.loads(value) for key, value in self.outputs(job).items()}

    def preview(self, apps, reached="", unbuilt=(), **post):
        """A pull request's run: plan, build, post and comment, with artifacts carried by hand."""
        picked = self.pick(apps, reached)
        built, results = self.dir / f"built-{self.jobs}", self.dir / f"results-{self.jobs}"
        built.mkdir()
        results.mkdir()
        for leg, image in enumerate(picked["images"]):
            if image["repository"] in unbuilt:
                continue
            job = self.job(APP=image["app"], REPOSITORY=image["repository"], DIGEST=f"sha256:{leg:064x}", LEG=str(leg))
            self.step("Keep the digest", job)
            (built / f"{leg}.jsonl").write_text((job[0] / f"k3s-preview-built/{leg}.jsonl").read_text())
        for leg, one in enumerate(picked["apps"]):
            job = self.job(APP=one["app"], IMAGES=json.dumps(one["images"]), LEG=str(leg), SOURCE="", IMAGE_PREFIX="previews/",
                           **{k: v.replace("${{ github.event.pull_request.number }}", "12") for k, v in DOC["jobs"]["post"].get("env", {}).items()})
            (job[0] / "k3s-preview-built").symlink_to(built)
            self.step("Collect the images", job)
            rendered = "skipped"
            if self.outputs(job).get("ready") == "true":
                done = self.step("Render the manifests", job, RENDER, expected=None, MANIFESTS=one["manifests"])
                rendered = "failure" if done.returncode else "success"
            if rendered == "success":
                self.step("Post to k3s-hq", job, POST, expected=None, ROUTE="previews", **post)
            self.step("Keep the result", job, RENDERED=rendered)
            (results / f"{leg}.json").write_text((job[0] / f"k3s-preview-result/{leg}.json").read_text())
        return self.link(picked["apps"], results)

    def link(self, apps, results):
        """The comment job, over whatever the post job left in its artifacts."""
        job = self.job(APPS=json.dumps(apps), CREATE="true")
        (job[0] / "k3s-preview-result").symlink_to(results)
        self.step("Write the comment", job)
        self.step("Show the comment", job)
        return self.comment()

    def remove(self, event="pull_request", expected=0):
        job = self.job(event, CREATE="false")
        done = self.step("Remove the previews", job, expected=expected)
        if not expected:
            self.step("Show the comment", job)
        return done.stdout + done.stderr

    def comment(self):
        (ours,) = [c["body"] for c in self.state["comments"] if c["user"] == BOT and (c["body"] or "").startswith(MARKER)]
        return ours

    def engine_calls(self):
        return [(method, body) for method, path, body in self.state["calls"] if path == "/api/previews"]

    # What it must refuse.
    def test_no_job_can_tag_release_or_promote(self):
        allowed = {"contents": "read", "id-token": "write", "pull-requests": "write"}
        self.assertEqual(DOC["permissions"], {"contents": "read"})
        for name, job in DOC["jobs"].items():
            for scope, level in job.get("permissions", {}).items():
                self.assertIn(level, ("read", allowed.get(scope)), f"{name}: {scope}")
            self.assertNotIn("uses", job)
            for step in job["steps"]:
                if "actions/image-build" in step.get("uses", ""):
                    self.assertTrue(step["with"]["image"].startswith("previews/"))
                    self.assertTrue(step["with"]["tag"].startswith("pr-"))
                if "actions/k3s-post" in step.get("uses", ""):
                    self.assertEqual(step["with"]["route"], "previews")
                    self.assertEqual(step["with"]["engine"], "${{ inputs.engine }}")
        self.assertNotIn("api/releases", WORKFLOW.read_text())
        self.assertNotIn("git/refs", WORKFLOW.read_text())

    def test_a_job_that_runs_the_authors_code_never_writes_to_the_pull_request(self):
        for name, job in DOC["jobs"].items():
            if any("actions/checkout" in step.get("uses", "") for step in job["steps"]):
                self.assertNotIn("pull-requests", job["permissions"], name)
                self.assertTrue(all(s["with"]["persist-credentials"] is False for s in job["steps"] if "actions/checkout" in s.get("uses", "")))

    def test_the_engine_refuses_a_preview_token_on_the_release_route(self):
        job = self.job(APP="shop")
        (job[0] / "k3s-release.json").write_text('{"app": "shop", "objects": []}')
        done = self.step("Post to k3s-hq", job, POST, expected=1, ROUTE="releases")
        self.assertIn("refused (HTTP 403)", done.stdout)

    def test_forks_drafts_and_other_events_start_nothing(self):
        self.assertTrue(runs("plan"))
        self.assertFalse(runs("plan", head="mallory/shop"))
        self.assertFalse(runs("plan", head=None))
        self.assertFalse(runs("plan", draft=True))
        self.assertFalse(runs("plan", action="closed"))
        self.assertFalse(runs("plan", event="schedule", ref="refs/heads/main"))
        self.assertFalse(runs("remove"))
        self.assertTrue(runs("remove", action="closed"))
        self.assertTrue(runs("remove", action="closed", ref="refs/heads/main"))
        self.assertFalse(runs("remove", action="closed", head="mallory/shop"))
        self.assertFalse(runs("remove", action="closed", ref="refs/heads/initiative/x"))
        self.assertTrue(runs("remove", event="schedule", ref="refs/heads/main"))
        self.assertFalse(runs("remove", event="workflow_dispatch", ref="refs/heads/topic"))
        for job in ("build", "post", "comment"):
            self.assertIn("plan", DOC["jobs"][job]["needs"])
            self.assertFalse(runs(job, needs={"plan": {"result": "skipped", "outputs": {}}}))
            self.assertFalse(runs(job, needs={"plan": {"result": "success", "outputs": {"apps": "[]"}}}))

    def test_the_sweep_removes_nothing_when_github_does_not_answer(self):
        self.at("refs/heads/main")
        self.state.update(previews={11: {}, 12: {}}, github_down=True)
        self.assertIn("removed nothing", self.remove("schedule", expected=1))
        self.assertEqual(self.engine_calls(), [("GET", None)])
        self.assertEqual(sorted(self.state["previews"]), [11, 12])

    def test_the_sweep_goes_red_when_the_engine_does_not_list(self):
        self.assertIn("main only", self.remove("schedule", expected=5))  # a pull request's token may not list
        self.assertEqual(self.engine_calls(), [("GET", None)])

    def test_the_sweep_goes_red_without_a_token_to_sign_with(self):
        job = self.job("schedule")
        del job[1]["ACTIONS_ID_TOKEN_REQUEST_URL"]
        self.assertIn("grants id-token: write", self.step("Remove the previews", job, expected=1).stdout)

    def test_an_image_name_carries_no_host_or_way_out_of_previews(self):
        for name in ("docker.io/shop", "zot:5002/shop", "localhost/shop", "../infra/shop", "a/../../infra/shop", "a//b", "shop/", "shop:1", "shop\n"):
            job = self.job(APPS=json.dumps([app("shop", name)]), REACHED="")
            self.assertIn("no host or tag", self.step("Pick the changed apps", job, expected=2).stdout, name)
        self.pick([app("shop", "infra/shop-web_2"), app("blog", "blog.v2")])

    def test_a_host_is_a_name(self):
        for host in (False, "", "a.b", "a--b", 7):
            job = self.job(APPS=json.dumps([{**app("shop", "shop"), "host": host}]), REACHED="")
            self.assertIn("host?", self.step("Pick the changed apps", job, expected=2).stdout, host)

    def test_the_comment_survives_any_result_and_links_only_the_apps_own_address(self):
        results = self.dir / "forged"
        results.mkdir()
        (results / "folder.json").mkdir()
        apps = [app("shop", "shop")]
        ours = "https://shop--pr-12-shop.rsi.nz"
        for text in ("{nope", "[1]", "null", "", '"x"', "\xff", json.dumps({"app": "shop", "error": "x" * 200_000}),
                     *(json.dumps({"app": "shop", "url": url}) for url in (
                         {"a": 1}, 7, "https://hub.rsi.nz", "https://shop--pr-13-shop.rsi.nz", "https://shop--pr-12-blog.rsi.nz",
                         "https://blog--pr-12-shop.rsi.nz", ours + ".evil.example", ours + "/x", ours + ") [y](https://evil.example")),
                     *(json.dumps({"app": "shop", "error": error}) for error in ("", " ", "\0", {"a": 1}, None))):
            (results / "0.json").write_text(text, encoding="latin-1")
            body = self.link(apps, results)
            self.assertRegex(body, r"\| shop \| Failed: `[^`|]*\w[^`|]*` \|", text[:80])
            self.assertLess(len(body), 1000)
        (results / "0.json").write_text(json.dumps({"app": "shop", "url": ours}))
        self.assertIn(f"| shop | {ours} |", self.link(apps, results))

    # What it does.
    def test_an_app_may_live_at_another_host_than_its_name(self):
        shop = {**app("shop-production", "shop"), "host": "shop"}
        results = self.dir / "results"
        results.mkdir()
        (results / "0.json").write_text(json.dumps({"app": "shop-production", "url": "https://shop--pr-12-shop.rsi.nz"}))
        self.assertIn("| shop-production | https://shop--pr-12-shop.rsi.nz |", self.link(self.pick([shop])["apps"], results))

    def test_a_blank_reached_previews_every_app(self):
        for reached in ("", " \n"):
            self.assertEqual(len(self.pick([app("shop", "shop"), app("blog", "blog")], reached)["apps"]), 2)

    def test_the_manifests_command_has_a_revision(self):
        shop = app("shop", "shop")
        shop["manifests"] = f"REVISION=$K3S_DEPLOY_REVISION; {shop['manifests']}; sed -i \"s/Deployment/$REVISION/\" \"$K3S_DEPLOY_OUT/app.json\""
        self.assertIn("https://shop--", self.preview([shop]))
        self.assertEqual(self.state["previews"][12]["shop"][0]["kind"], "pr-12")

    def test_a_failure_names_its_own_stage(self):
        broken = {**app("shop", "shop"), "manifests": "exit 3"}
        self.assertIn("Failed: `its manifests did not render`", self.preview([broken]))
        self.assertIn("Failed: `the post to k3s-hq ended without a result", self.preview([app("shop", "shop")], ACTIONS_ID_TOKEN_REQUEST_URL=""))
        self.state["broken"] = {"shop": ""}
        self.assertIn("Failed: `the post to k3s-hq ended without a result", self.preview([app("shop", "shop")]))

    def test_a_lost_reply_is_not_called_a_release(self):
        job = self.job(APP="shop")
        (job[0] / "k3s-release.json").write_text('{"app": "shop", "objects": []}')
        self.state["lost"] = True
        out = self.step("Post to k3s-hq", job, POST, expected=1, ROUTE="previews").stdout
        self.assertIn("k3s-hq lost the preview status: gone", out)

    def test_builds_and_posts_only_the_changed_apps(self):
        picked = self.pick([app("shop", "shop", "shop-worker"), app("blog", "blog")], '["shop"]')
        self.assertEqual([i["repository"] for i in picked["images"]], ["shop", "shop-worker"])
        self.assertEqual(self.pick([app("shop", "shop")], "[]"), {"apps": [], "images": []})
        body = self.preview([app("shop", "shop", "shop-worker"), app("blog", "blog")], '["shop"]')
        ((method, sent),) = self.engine_calls()
        self.assertEqual((method, sent["app"], sorted(sent)), ("POST", "shop", ["app", "objects"]))
        self.assertEqual(sent["objects"][0]["spec"]["image"], f"{REGISTRY}/previews/shop@sha256:{0:064x}")
        self.assertIn("| shop | https://shop--pr-12-shop.rsi.nz |", body)
        self.assertNotIn("blog", body)

    def test_live_is_the_default_engine(self):
        self.assertEqual(DOC["on"]["workflow_call"]["inputs"]["engine"]["default"], "live")
        for job, name in (("plan", "Pick the changed apps"), ("comment", "Write the comment"), ("remove", "Remove the previews")):
            (step,) = [s for s in DOC["jobs"][job]["steps"] if s.get("name") == name]
            self.assertEqual(step["env"]["ENGINE"], "${{ inputs.engine }}")
        self.preview([app("shop", "shop")])
        self.remove()
        self.assertEqual(self.state["audiences"], ["k3s-hq", "k3s-hq"])
        self.assertEqual({path for _, path, _ in self.state["calls"] if "previews" in path}, {"/api/previews"})

    def test_the_staging_engine_makes_links_and_removes_its_own_previews(self):
        self.engine_name = "staging"
        self.assertIn("| shop | https://shop--pr-12-staging--staging.rsi.nz |", self.preview([{**app("shop", "shop"), "host": "store"}]))
        self.remove()
        self.assertEqual(self.state["previews"], {})
        self.at("refs/heads/main")
        self.state.update(previews={11: {}}, pulls={11: "closed"})
        self.remove("schedule")
        self.assertEqual(self.state["previews"], {})
        self.assertEqual(self.state["audiences"], ["hq-staging"] * 3)
        self.assertEqual({path for _, path, _ in self.state["calls"] if "previews" in path}, {"/api/staging/previews"})

    def test_any_other_engine_is_refused_before_a_token_is_asked_for(self):
        for self.engine_name in ("", "Staging", "live ", "https://k3s.rsi.nz/api"):
            job = self.job(APPS=json.dumps([app("shop", "shop")]), REACHED="")
            self.assertIn("engine is live or staging", self.step("Pick the changed apps", job, expected=2).stdout)
            self.assertIn("engine is live or staging", self.remove(expected=1))
        self.assertEqual(self.state["audiences"], [])

    def test_one_comment_updated_in_place(self):
        self.state["comments"] = [{"id": n, "user": BOT if n == 4 else {"login": "sam"}, "body": MARKER if n == 3 else None} for n in range(120)]
        self.preview([app("shop", "shop")])
        self.state["broken"] = {"shop": "web never answered /health"}
        body = self.preview([app("shop", "shop"), app("blog", "blog")])
        self.assertEqual(len(self.state["comments"]), 121)
        self.assertIn("| shop | Failed: `web never answered /health` |", body)
        self.assertIn("| blog | https://blog--pr-12-shop.rsi.nz |", body)

    def test_the_comment_says_when_the_limit_is_full(self):
        self.state["previews"] = {n: {} for n in range(1, 11)}
        self.assertIn("10 previews are up, the most at once", self.preview([app("shop", "shop")]))

    def test_an_image_that_did_not_build_posts_nothing(self):
        body = self.preview([app("shop", "shop", "shop-worker")], unbuilt=["shop-worker"])
        self.assertIn("Failed: `did not build: shop-worker`", body)
        self.assertEqual(self.engine_calls(), [])

    def test_an_error_cannot_break_out_of_its_cell(self):
        self.state["broken"] = {"shop": "a`b | @everyone\n# c"}
        self.assertIn("| shop | Failed: `a b   @everyone # c` |", self.preview([app("shop", "shop")]))

    def test_closing_removes_the_preview_and_says_so(self):
        self.preview([app("shop", "shop")])
        self.remove()
        self.assertEqual(self.engine_calls()[-1], ("DELETE", None))
        self.assertEqual(self.state["previews"], {})
        self.assertIn("removed", self.comment())
        self.assertNotIn("https://shop--", self.comment())

    def test_merging_names_the_pull_request_since_its_token_is_mains(self):
        self.preview([app("shop", "shop")])
        self.state["previews"][13] = {}
        self.at("refs/heads/main")
        self.remove()
        self.assertEqual(self.engine_calls()[-1], ("DELETE", {"closed": [12]}))
        self.assertEqual(list(self.state["previews"]), [13])

    def test_closing_without_a_preview_adds_no_comment(self):
        self.remove()
        self.assertEqual(self.state["comments"], [])

    def test_the_sweep_removes_only_closed_pull_requests(self):
        self.at("refs/heads/main")
        self.state.update(previews={11: {}, 12: {}, 13: {}}, pulls={11: "closed", 12: "open", 13: "closed"},
                          comments=[{"id": 9100 + n, "pr": n, "user": BOT, "body": MARKER} for n in (11, 12, 13)])
        self.remove("schedule")
        self.assertEqual(self.engine_calls(), [("GET", None), ("DELETE", {"closed": [11, 13]})])
        edited = {path for method, path, body in self.state["calls"] if method == "PATCH" and "were removed" in body["body"]}
        self.assertEqual(edited, {f"/github/repos/{REPO}/issues/comments/{n}" for n in (9111, 9113)})
        self.state.update(calls=[], pulls={12: "open"})
        self.remove("schedule")
        self.assertEqual(self.engine_calls(), [("GET", None)])


if __name__ == "__main__":
    unittest.main()
