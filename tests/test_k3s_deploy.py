"""Execute the workflow's and image build's real Bash, jq and Bun with fixture docker and curl."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import textwrap
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/k3s-deploy.yml"
ACTION = ROOT / "actions/image-build/action.yml"
RENDER = ROOT / "actions/k3s-render/action.yml"
POST = ROOT / "actions/k3s-post/action.yml"
REGISTRY = "192.168.1.231:5002"
SHA = "a" * 40
DIGEST = "sha256:" + "d" * 64


def script(name, path=WORKFLOW):
    lines = path.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.lstrip(" -") == "name: " + name)
    start = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    indent = " " * (len(lines[start]) - len(lines[start].lstrip()) + 2)
    body = []
    for line in lines[start + 1:]:
        if line and not line.startswith(indent):
            break
        body.append(line[len(indent):])
    return "\n".join(body)


MOCK = '''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
tool = pathlib.Path(sys.argv[0]).name
p = pathlib.Path(os.environ["FIXTURE"])
s = json.loads(p.read_text())
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
s["calls"].append({"tool": tool, "args": args, "stdin": stdin})
def finish(code=0):
    p.write_text(json.dumps(s))
    sys.exit(code)
if tool == "git":
    for sha, ref in s["refs"]:
        print(f"{sha}\t{ref}")
    finish()
if tool == "docker":
    if args[:2] == ["buildx", "inspect"]:
        finish(1)
    if args[:2] == ["buildx", "build"]:
        meta = args[args.index("--metadata-file") + 1]
        pathlib.Path(meta).write_text(json.dumps({"containerimage.digest": s["digest"]}))
    finish()
if args[-1].endswith("/git/refs"):
    ref = json.loads(args[args.index("--data") + 1])["ref"]
    if s["main"]:
        pathlib.Path(args[args.index("-o") + 1]).write_text('{"message": "Resource not accessible by integration"}')
        print(403, end="")
        finish()
    pathlib.Path(args[args.index("-o") + 1]).write_text('{"message": "Reference already exists"}')
    if s["steal"]:
        s["steal"] -= 1
        s["refs"].append(["b" * 40, ref])
    if ref in [r for _, r in s["refs"]]:
        print(422, end="")
        finish()
    s["refs"].append([json.loads(args[args.index("--data") + 1])["sha"], ref])
    print(201, end="")
    finish()
if "/compare/" in args[-1]:
    print(json.dumps({"status": s["main"]}))
    finish()
if args[-1].endswith("/dispatches"):
    finish()
if "/manifests/" in args[-1]:
    if s.get("missing"):
        finish(22)
    print(f"HTTP/1.1 200 OK\\r\\nDocker-Content-Digest: {s['digest']}\\r\\n\\r\\n", end="")
    finish()
if "&audience=" in args[-1]:
    print(json.dumps({"value": "oidc-token"}))
    finish()
pathlib.Path(args[args.index("-D") + 1]).write_text(f"HTTP/1.1 100 Continue\\r\\n\\r\\nHTTP/1.1 {s['status']} X\\r\\n")
for line in s["reply"]:
    print(json.dumps(line))
finish(s.get("exit", 0))
'''


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="k3s-test-")
        self.dir = Path(self.tmp.name)
        self.fixture = self.dir / "fixture.json"
        self.state = {"calls": [], "digest": DIGEST, "status": 200, "reply": [], "refs": [], "steal": 0, "main": None}
        mock = self.dir / "docker"
        mock.write_text(MOCK)
        mock.chmod(0o755)
        (self.dir / "curl").symlink_to(mock)
        (self.dir / "git").symlink_to(mock)
        (self.dir / "registry").mkdir()
        (self.dir / "registry/config.json").write_text("{}")
        self.env = dict(os.environ, PATH=str(self.dir) + ":" + os.environ["PATH"], FIXTURE=str(self.fixture),
                        RUNNER_TEMP=str(self.dir), REGISTRY=REGISTRY, APP="shop", SHA=SHA, K3S_DEPLOY_REVISION="r5",
                        GITHUB_REF="refs/heads/main", GITHUB_STEP_SUMMARY=str(self.dir / "summary"),
                        RSI_REGISTRY_CONFIG=str(self.dir / "registry"), ENGINE="live", ROUTE="releases",
                        ACTIONS_ID_TOKEN_REQUEST_URL="https://token.example/?v=1",
                        ACTIONS_ID_TOKEN_REQUEST_TOKEN="request-token", PREFIX="r", GITHUB_TOKEN="gh-token",
                        GITHUB_SERVER_URL="https://github.example", GITHUB_API_URL="https://api.example",
                        GITHUB_REPOSITORY="o/shop", GITHUB_OUTPUT=str(self.dir / "output"), INPUTS="null")

    def tearDown(self):
        self.tmp.cleanup()

    def run_step(self, name, expected=0, path=WORKFLOW):
        self.fixture.write_text(json.dumps(self.state))
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", script(name, path)], env=self.env,
                                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.state = json.loads(self.fixture.read_text())
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def check(self, images, expected=0):
        self.env["IMAGES"] = json.dumps(images)
        out = self.run_step("Check the inputs", expected)
        return out if expected else json.loads((self.dir / "k3s-images.json").read_text())

    def test_inputs(self):
        for repo in ("shop", "docker.io/library/shop", f"{REGISTRY}/shop"):
            self.assertEqual(self.check([{"repository": repo}])[0]["repository"], "shop")
        self.assertIn("carries no tag", self.check([{"repository": "shop:latest"}], 2))
        self.env["ENGINE"] = "Staging"
        self.assertIn("engine is live or staging", self.check([{"repository": "shop"}], 2))

    def tag(self, refs, steal=0, expected=0):
        self.state.update(refs=[list(r) for r in refs], steal=steal)
        out = self.run_step("Tag the revision", expected)
        return out if expected else (self.dir / "output").read_text().strip().removeprefix("revision=")

    def test_tag_takes_the_next_number_with_the_token_off_argv(self):
        other = "c" * 40
        # Gaps from rolled-back releases stay burnt; other prefixes and names never count.
        self.assertEqual(self.tag([(other, "refs/tags/r2"), (other, "refs/tags/r9"), (other, "refs/tags/r10^{}"),
                                   (other, "refs/tags/rc1"), (other, "refs/tags/r10")]), "r11")
        ls, post = self.state["calls"]
        self.assertEqual(ls["args"][-1], "refs/tags/r*")
        self.assertEqual(json.loads(post["args"][post["args"].index("--data") + 1]),
                         {"ref": "refs/tags/r11", "sha": SHA})
        self.assertEqual(post["stdin"].strip(), "Authorization: Bearer gh-token")
        self.assertNotIn("gh-token", " ".join(ls["args"] + post["args"]))

    def test_tag_rerun_reuses_the_commits_tag(self):
        self.env["PREFIX"] = "shipped/r"
        self.assertEqual(self.tag([("c" * 40, "refs/tags/shipped/r8"), ("e" * 40, "refs/tags/shipped/r7"),
                                   (SHA, "refs/tags/shipped/r7^{}")]), "shipped/r7")
        self.assertEqual([c["tool"] for c in self.state["calls"]], ["git"])

    def test_tag_race_retries_past_a_taken_number(self):
        self.assertEqual(self.tag([("c" * 40, "refs/tags/r4")], steal=2), "r7")
        self.assertIn("no free r<N> tag after 5 tries", self.tag([], steal=5, expected=1))

    # GITHUB_TOKEN may not tag a commit whose workflow files its branch has since changed.
    def test_tag_refused_once_main_moves_on_reruns_the_caller_on_main(self):
        self.env["WORKFLOW_REF"] = "o/shop/.github/workflows/shop.yml@refs/heads/main"
        self.state["main"] = "ahead"
        self.assertIn("shop.yml re-runs on main", self.run_step("Tag the revision"))
        self.assertFalse((self.dir / "output").exists())
        compare, dispatch = self.state["calls"][-2:]
        self.assertEqual(compare["args"][-1], f"https://api.example/repos/o/shop/compare/{SHA}...main")
        self.assertEqual(dispatch["args"][-1], "https://api.example/repos/o/shop/actions/workflows/shop.yml/dispatches")
        self.assertEqual(json.loads(dispatch["args"][dispatch["args"].index("--data") + 1]), {"ref": "main"})
        self.assertEqual(dispatch["stdin"].strip(), "Authorization: Bearer gh-token")
        self.assertNotIn("gh-token", " ".join(compare["args"] + dispatch["args"]))
        # A run started by hand keeps its inputs: without them, a Staging release restarts as a live one.
        self.env["INPUTS"] = '{"staging": "true"}'
        self.run_step("Tag the revision")
        args = self.state["calls"][-1]["args"]
        self.assertEqual(json.loads(args[args.index("--data") + 1]), {"ref": "main", "inputs": {"staging": "true"}})

    def test_a_staging_release_tags_apart_and_reruns_on_staging(self):
        self.env.update(GITHUB_REF="refs/heads/staging", PREFIX="shop-staging/r",
                        WORKFLOW_REF="o/shop/.github/workflows/shop.yml@refs/heads/staging")
        self.assertEqual(self.tag([("c" * 40, "refs/tags/shop/r9")]), "shop-staging/r1")
        self.state.update(main="ahead", refs=[])
        self.assertIn("shop.yml re-runs on staging", self.run_step("Tag the revision"))
        compare, dispatch = [c["args"] for c in self.state["calls"][-2:]]
        self.assertTrue(compare[-1].endswith(f"/compare/{SHA}...staging"))
        self.assertEqual(json.loads(dispatch[dispatch.index("--data") + 1]), {"ref": "staging"})
        self.env["PREFIX"] = "shop/r"
        self.assertIn("takes a prefix such as shop-staging/r", self.run_step("Tag the revision", 2))

    def test_tag_refused_while_main_is_the_commit_is_red(self):
        self.env["WORKFLOW_REF"] = "o/shop/.github/workflows/shop.yml@refs/heads/main"
        for main in ("identical", "diverged"):
            self.state.update(main=main, calls=[])
            self.assertIn("HTTP 403", self.tag([], expected=1))
            self.assertNotIn("/dispatches", " ".join(c["args"][-1] for c in self.state["calls"]))

    def test_tag_refuses_other_branches_and_bad_prefixes(self):
        self.env["PREFIX"] = "r*"
        self.assertIn("prefix takes", self.tag([], expected=2))
        for ref in ("refs/heads/feature", "refs/heads/staging-2", "refs/tags/staging"):
            self.env["GITHUB_REF"] = ref
            self.assertIn("only refs/heads/main and refs/heads/staging", self.tag([], expected=2))

    def build(self, push, no_cache="false", cache_export="", cache_from=""):
        self.env.update(IMAGE="shop", PUSH=push, TAG=SHA, CONTEXT="src", FILE="deploy/Dockerfile", TARGET="",
                        BUILD_ARGS="K3S_DEPLOY_REVISION=r5\n\nCOMMIT=x\nMODE=prod", NO_CACHE=no_cache,
                        CACHE_EXPORT=cache_export, CACHE_FROM=cache_from)
        self.run_step("Build the image", path=ACTION)
        create = next(c["args"] for c in self.state["calls"] if c["args"][:2] == ["buildx", "create"])
        build = next(c["args"] for c in self.state["calls"] if c["args"][:2] == ["buildx", "build"])
        self.assertEqual(build[2:15], ["src", "--builder", create[3], "--file", "deploy/Dockerfile", "--platform",
                                       "linux/amd64", "--provenance=false", "--build-arg", "K3S_DEPLOY_REVISION=r5",
                                       "--build-arg", "COMMIT=x", "--build-arg"])
        return create[-1], build

    def test_build_pushes_the_tag_without_routine_registry_cache_export(self):
        endpoint, build = self.build("true")
        ref = f"{REGISTRY}/shop"
        self.assertEqual(endpoint, "tcp://buildkitd-main.buildkit.svc.cluster.local:1234")
        self.assertIn(f"type=registry,ref={ref}:cache,registry.insecure=true", build)
        self.assertNotIn("--cache-to", build)
        self.assertIn(f"type=image,name={ref}:{SHA},push=true,registry.insecure=true", build)
        self.assertEqual((self.dir / "output").read_text().strip(), f"digest={DIGEST}")

    def test_build_exports_registry_cache_only_when_requested_or_no_cache(self):
        ref = f"{REGISTRY}/shop"
        cache_to = (f"type=registry,ref={ref}:cache,mode=min,image-manifest=true,oci-mediatypes=true,"
                    "registry.insecure=true,ignore-error=true")
        _, explicit = self.build("true", cache_export="true")
        self.assertIn(cache_to, explicit)
        self.assertIn(f"type=registry,ref={ref}:cache,registry.insecure=true", explicit)

        self.state["calls"] = []
        _, refresh = self.build("true", no_cache="true")
        self.assertIn("--no-cache", refresh)
        self.assertNotIn("--cache-from", refresh)
        self.assertIn(cache_to, refresh)

    def test_build_can_opt_out_of_registry_cache_from(self):
        _, build = self.build("true", cache_from="false")
        self.assertNotIn("--cache-from", build)
        self.assertNotIn("--cache-to", build)

    def test_build_without_push_writes_nothing_to_zot(self):
        endpoint, build = self.build("false", cache_export="true")
        self.assertEqual(endpoint, "tcp://buildkitd-pr.buildkit.svc.cluster.local:1234")
        self.assertEqual(build[build.index("--output") + 1], "type=cacheonly")
        self.assertNotIn("--cache-to", build)
        self.assertFalse((self.dir / "output").exists())

    def test_k3s_deploy_forwards_optional_cache_flags_from_matrix(self):
        workflow_text = WORKFLOW.read_text()
        self.assertIn("cache-export: ${{ matrix['cache-export'] }}", workflow_text)
        self.assertIn("cache-from: ${{ matrix['cache-from'] }}", workflow_text)
        # Omitted matrix keys arrive as empty strings and must resolve to action defaults (export=false, from=true).
        _, omitted = self.build("true", cache_export="", cache_from="")
        self.assertIn(f"type=registry,ref={REGISTRY}/shop:cache,registry.insecure=true", omitted)
        self.assertNotIn("--cache-to", omitted)
        self.state["calls"] = []
        _, explicit_false_true = self.build("true", cache_export="true", cache_from="false")
        self.assertNotIn("--cache-from", explicit_false_true)
        self.assertIn("--cache-to", explicit_false_true)

    def test_promote_resolves_the_commit_digest_without_a_build(self):
        (self.dir / "registry/config.json").write_text(json.dumps({"auths": {REGISTRY: {"auth": "Y2k6cHc="}}}))
        self.env["SOURCE"] = "shop-staging"
        self.check([{"repository": "shop", "dockerfile": "deploy/Dockerfile"}])
        self.run_step("Resolve the promoted images")
        (head,) = self.state["calls"]
        self.assertEqual(head["tool"], "curl")
        self.assertIn("-fsSI", head["args"])
        self.assertEqual(head["args"][-1], f"http://{REGISTRY}/v2/shop/manifests/{SHA}")
        self.assertEqual(head["stdin"].strip(), "Authorization: Basic Y2k6cHc=")
        self.assertNotIn("Y2k6cHc=", " ".join(head["args"]))
        self.assertEqual(json.loads((self.dir / "k3s-built/promoted.jsonl").read_text()),
                         {"repository": "shop", "digest": DIGEST})
        self.state["missing"] = True
        self.assertIn(f"zot has no shop:{SHA} to promote", self.run_step("Resolve the promoted images", 1))
        (self.dir / "registry/config.json").write_text("{}")
        self.assertIn("has no 192.168.1.231:5002 login", self.run_step("Resolve the promoted images", 1))

    def render(self, manifests, expected=0, built=None):
        self.env["MANIFESTS"] = textwrap.dedent(manifests)
        (self.dir / "k3s-built").mkdir(exist_ok=True)
        for existing in (self.dir / "k3s-built").glob("*.jsonl"):
            existing.unlink()
        items = [{"repository": "shop", "digest": DIGEST}] if built is None else built
        for idx, item in enumerate(items):
            (self.dir / f"k3s-built/{idx}.jsonl").write_text(json.dumps(item))
        return self.run_step("Render the manifests", expected, RENDER)

    def body(self):
        return json.loads((self.dir / "k3s-release.json").read_text())

    def test_render_pins_built_images_by_digest(self):
        pinned = "postgres@sha256:" + "e" * 64
        self.render(f"""
            cat > "$K3S_DEPLOY_OUT/web.yaml" <<YAML
            apiVersion: apps/v1
            kind: Deployment
            metadata: {{name: web}}
            spec:
              template:
                spec:
                  initContainers: [{{name: migrate, image: shop:old}}]
                  containers: [{{name: web, image: {REGISTRY}/shop}}, {{name: db, image: {pinned}}}]
            ---
            kind: List
            items: [{{kind: Service, metadata: {{name: web}}}}]
            YAML
            echo "{{\"kind\": \"ConfigMap\", \"metadata\": {{\"name\": \"$K3S_DEPLOY_SHA-$K3S_DEPLOY_REVISION\"}}}}" > "$K3S_DEPLOY_OUT/z.json"
        """)
        body = self.body()
        self.assertEqual(body["app"], "shop")
        self.assertNotIn("source", body)
        self.assertEqual([o["kind"] for o in body["objects"]], ["Deployment", "Service", "ConfigMap"])
        self.assertEqual(body["objects"][2]["metadata"]["name"], f"{SHA}-r5")
        spec = body["objects"][0]["spec"]["template"]["spec"]
        self.assertEqual([c["image"] for c in spec["initContainers"] + spec["containers"]],
                         [f"{REGISTRY}/shop@{DIGEST}", f"{REGISTRY}/shop@{DIGEST}", pinned])

    def test_render_pins_volume_image_references_by_digest(self):
        assets_digest = "sha256:" + "f" * 64
        pinned_volume = f"{REGISTRY}/rsi/cli@sha256:" + "e" * 64
        foreign = "ghcr.io/shop@sha256:" + "1" * 64
        zot_library = f"{REGISTRY}/library/shop@sha256:" + "2" * 64
        bare_library = "library/shop@sha256:" + "3" * 64
        out = self.render(f"""
            cat > "$K3S_DEPLOY_OUT/web.yaml" <<YAML
            apiVersion: apps/v1
            kind: Deployment
            metadata: {{name: web}}
            spec:
              template:
                spec:
                  containers:
                    - {{name: web, image: {REGISTRY}/shop}}
                    - {{name: ext, image: {foreign}}}
                    - {{name: lib, image: {zot_library}}}
                  volumes:
                    - name: tmp
                      emptyDir: {{}}
                    - name: desktop
                      image:
                        reference: {REGISTRY}/infra/rsibot-desktop:old
                        pullPolicy: IfNotPresent
                    - name: desktop-bare
                      image:
                        reference: infra/rsibot-desktop
                    - name: cli
                      image:
                        reference: {pinned_volume}
                    - name: foreign-vol
                      image:
                        reference: {foreign}
                    - name: zot-library-vol
                      image:
                        reference: {zot_library}
                    - name: bare-library-vol
                      image:
                        reference: {bare_library}
            YAML
        """, built=[
            {"repository": "shop", "digest": DIGEST},
            {"repository": "infra/rsibot-desktop", "digest": assets_digest},
        ])
        self.assertNotIn("::warning::no manifest runs", out)
        spec = self.body()["objects"][0]["spec"]["template"]["spec"]
        self.assertEqual(
            [c["image"] for c in spec["containers"]],
            [f"{REGISTRY}/shop@{DIGEST}", foreign, zot_library],
        )
        volumes = spec["volumes"]
        self.assertEqual(volumes[0], {"name": "tmp", "emptyDir": {}})
        self.assertEqual(volumes[1], {
            "name": "desktop",
            "image": {
                "reference": f"{REGISTRY}/infra/rsibot-desktop@{assets_digest}",
                "pullPolicy": "IfNotPresent",
            },
        })
        self.assertEqual(volumes[2], {
            "name": "desktop-bare",
            "image": {"reference": f"{REGISTRY}/infra/rsibot-desktop@{assets_digest}"},
        })
        self.assertEqual(volumes[3], {"name": "cli", "image": {"reference": pinned_volume}})
        self.assertEqual(volumes[4], {"name": "foreign-vol", "image": {"reference": foreign}})
        self.assertEqual(volumes[5], {"name": "zot-library-vol", "image": {"reference": zot_library}})
        self.assertEqual(volumes[6], {"name": "bare-library-vol", "image": {"reference": bare_library}})

    def test_render_pins_explicitly_configured_image_alias_without_touching_unconfigured_hosts(self):
        foreign = "ghcr.io/shop@sha256:" + "1" * 64
        zot_library = f"{REGISTRY}/library/shop@sha256:" + "2" * 64
        self.env["IMAGES"] = json.dumps([{"repository": "docker.io/library/shop"}])
        out = self.render(f"""
            cat > "$K3S_DEPLOY_OUT/web.yaml" <<YAML
            apiVersion: apps/v1
            kind: Deployment
            metadata: {{name: web}}
            spec:
              template:
                spec:
                  containers:
                    - {{name: aliased, image: docker.io/library/shop:v1}}
                    - {{name: ext, image: {foreign}}}
                    - {{name: lib, image: {zot_library}}}
            YAML
        """)
        self.assertNotIn("::warning::no manifest runs", out)
        containers = self.body()["objects"][0]["spec"]["template"]["spec"]["containers"]
        self.assertEqual(
            [c["image"] for c in containers],
            [f"{REGISTRY}/shop@{DIGEST}", foreign, zot_library],
        )

    def test_render_refuses_no_manifests_and_warns_on_unused_builds(self):
        self.assertIn("wrote no manifests", self.render("true", 1))
        out = self.render('echo "{kind: Service, metadata: {name: web}}" > "$K3S_DEPLOY_OUT/s.yaml"')
        self.assertIn(f"::warning::no manifest runs {REGISTRY}/shop@{DIGEST}", out)

    def test_render_names_a_promotions_source(self):
        self.env["SOURCE"] = "shop-staging"
        self.render('echo "{kind: Service, metadata: {name: web}}" > "$K3S_DEPLOY_OUT/s.yaml"')
        self.assertEqual(self.body()["source"], "shop-staging")

    def release(self, reply, status=200, exit=0, expected=1):
        (self.dir / "k3s-release.json").write_text('{"app": "shop", "objects": []}')
        self.state.update(reply=reply, status=status, exit=exit)
        return self.run_step("Post to k3s-hq", expected, POST)

    def test_release_success_sends_one_call_with_the_token_off_argv(self):
        running = {"app": "shop", "commit": SHA, "state": "running"}
        self.release([running] * 3 + [{"app": "shop", "commit": SHA, "state": "released", "stage": None,
                                       "undo": "none"}], expected=0)
        token, post = self.state["calls"]
        self.assertTrue(token["args"][-1].endswith("&audience=k3s-hq"))
        self.assertEqual(post["args"][-1], "https://k3s.rsi.nz/api/releases")
        self.assertEqual(post["stdin"].strip(), "Authorization: Bearer oidc-token")
        self.assertNotIn("oidc-token", " ".join(post["args"]))
        self.assertIn("Released shop", (self.dir / "summary").read_text())

    def test_a_staging_release_goes_to_the_staging_engine_with_a_token_only_it_accepts(self):
        self.env["ENGINE"] = "staging"
        self.release([{"app": "shop", "commit": SHA, "state": "released", "stage": None, "undo": "none"}], expected=0)
        token, post = self.state["calls"]
        self.assertTrue(token["args"][-1].endswith("&audience=hq-staging"))
        self.assertEqual(post["args"][-1], "http://releases.hq-staging.svc:8792/api/releases")

    def test_any_other_engine_is_refused_before_a_token_is_asked_for(self):
        for engine in ("", "Staging", "live ", "https://k3s.rsi.nz/api"):
            with self.subTest(engine=engine):
                self.env["ENGINE"] = engine
                self.assertIn("engine is live or staging", self.release([], expected=1))
                self.assertEqual(self.state["calls"], [])

    def test_the_caller_picks_the_engine_and_live_is_the_default(self):
        workflow = WORKFLOW.read_text()
        self.assertIn("engine: ${{ inputs.engine }}", workflow)
        for text in (workflow, POST.read_text()):
            self.assertEqual(re.findall(r"ENGINE: (.+)", text), ["${{ inputs.engine }}"])
        for text in (workflow, POST.read_text()):
            declared = text.split("      engine:\n" if text is workflow else "  engine:\n", 1)[1]
            self.assertRegex(declared, r"\A(?: +(?:description|required|type): .+\n)+ +default: live\n")

    def test_release_without_a_released_result_is_red(self):
        running = {"app": "shop", "commit": SHA, "state": "running"}
        cases = [
            ([running, {"state": "failed", "stage": "checks", "undo": "done", "error": "health"}], 200, 0,
             "failed at checks, undo done: health"),
            ([{"error": "token repository does not own this app"}], 403, 0, "refused (HTTP 403)"),
            ([{"error": "objects refused", "problems": ["Deployment/web: image x is no digest shop-staging passed"]}],
             400, 0, "no digest shop-staging passed"),
        ]
        for reply, status, code, why in cases:
            with self.subTest(why=why):
                self.state["calls"] = []
                self.assertIn(why, self.release(reply, status, code))
                self.assertEqual(len(self.state["calls"]), 2)

    def test_release_needs_an_oidc_grant(self):
        del self.env["ACTIONS_ID_TOKEN_REQUEST_URL"]
        self.assertIn("id-token: write", self.release([]))


RUNNING = {"app": "shop", "commit": SHA, "state": "running"}
RELEASED = {"app": "shop", "commit": SHA, "state": "released", "stage": None, "undo": "none"}
FAILED = {"app": "shop", "commit": SHA, "state": "failed", "stage": "rollout", "undo": "done", "error": "not ready"}
DROP = "drop"


class LostConnectionTests(unittest.TestCase):
    """The real curl against a local k3s-hq. Each reply is (status, lines); DROP cuts the connection there."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="k3s-lost-")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.calls, self.tokens, self.replies, self.grants = [], [], [], 99
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                test.tokens.append(f"oidc-{len(test.tokens) + 1}")
                self.answer(403 if len(test.tokens) > test.grants else 200, [{"value": test.tokens[-1]}])

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.calls.append((self.command, self.path, self.headers["Authorization"], body))
                self.answer(*(test.replies.pop(0) if len(test.replies) > 1 else test.replies[0]))

            do_PUT = do_POST

            def answer(self, status, lines):
                self.send_response(status)
                # Longer than any reply, so a cut one is curl exit 18 and never a clean end.
                self.send_header("Content-Length", str(10**6) if DROP in lines else str(len(self.text(lines))))
                self.end_headers()
                self.wfile.write(self.text(lines))
                self.close_connection = True

            @staticmethod
            def text(lines):
                return "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines if line != DROP).encode()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        # sleep records its wait and ends an outage after $OUTAGE of them; port 1 refuses.
        (self.dir / "sleep").write_text(
            '#!/bin/bash\necho "$1" >> "$RUNNER_TEMP/waits"\n'
            'if (( $(wc -l < "$RUNNER_TEMP/waits") >= OUTAGE )); then cp "$RUNNER_TEMP/up" "$RUNNER_TEMP/.curlrc"; fi\n')
        (self.dir / "sleep").chmod(0o755)
        (self.dir / "k3s-release.json").write_text('{"app": "shop", "objects": []}')

    def post(self, replies, expected, route="releases", outage=0):
        self.replies = replies
        hq = "connect-to = releases.hq-staging.svc:8792:127.0.0.1:{}\n"
        (self.dir / "up").write_text(hq.format(self.port))
        (self.dir / ".curlrc").write_text(hq.format(1 if outage else self.port))
        env = dict(os.environ, PATH=f"{self.dir}:{os.environ['PATH']}", CURL_HOME=str(self.dir), OUTAGE=str(outage),
                   RUNNER_TEMP=str(self.dir), APP="shop", ROUTE=route, SOURCE="", SHA=SHA, ENGINE="staging",
                   GITHUB_STEP_SUMMARY=str(self.dir / "summary"), ACTIONS_ID_TOKEN_REQUEST_TOKEN="request-token",
                   ACTIONS_ID_TOKEN_REQUEST_URL=f"http://127.0.0.1:{self.port}/?v=1")
        result = subprocess.run(["bash", "-euo", "pipefail", "-c", script("Post to k3s-hq", POST)], env=env,
                                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, out)
        return out

    def methods(self):
        return [method for method, *_ in self.calls]

    def waits(self):
        return [int(wait) for wait in (self.dir / "waits").read_text().split()]

    def test_a_dropped_release_reattaches_with_a_fresh_masked_token(self):
        out = self.post([(200, [RUNNING, DROP]), (502, []), (200, [RUNNING, {"error": "release status unavailable"}]),
                         (200, [RUNNING, RELEASED])], 0)
        self.assertEqual(self.methods(), ["POST", "PUT", "PUT", "PUT"])
        self.assertEqual({path for _, path, *_ in self.calls}, {"/api/releases"})
        self.assertEqual([auth for *_, auth, _ in self.calls], [f"Bearer {token}" for token in self.tokens])
        self.assertEqual(len(set(self.tokens)), 4)
        self.assertEqual([body for *_, body in self.calls], [{"app": "shop", "objects": []}] * 4)
        for token in self.tokens:
            self.assertEqual(out.count(token), 1)
            self.assertIn(f"::add-mask::{token}\n", out)
        self.assertIn("Released shop", (self.dir / "summary").read_text())

    def test_a_release_that_failed_while_the_connection_was_lost_is_red_and_never_posted_again(self):
        self.assertIn("failed at rollout, undo done: not ready", self.post([(200, [RUNNING, DROP]), (200, [FAILED])], 1))
        self.assertEqual(self.methods(), ["POST", "PUT"])

    def test_a_failed_result_is_final_even_when_the_connection_then_drops(self):
        self.assertIn("failed at rollout", self.post([(200, [FAILED, DROP])], 1))
        self.assertEqual(self.methods(), ["POST"])

    def test_an_engine_that_will_not_reattach_leaves_the_lost_connection_as_the_reason(self):
        for status in (404, 405, 409):
            with self.subTest(status=status):
                self.calls.clear()
                out = self.post([(200, [RUNNING, DROP]), (status, [{"error": "POST a release"}])], 1)
                self.assertIn("::error::shop release: the reply ended without a result (curl exit 18); rerun to attach", out)
                self.assertEqual(self.methods(), ["POST", "PUT"])

    # An admin may have rolled back during the outage, so even a release that never started is not posted late.
    def test_a_release_that_never_connected_is_not_posted_after_the_outage(self):
        self.assertIn("rerun to attach", self.post([(404, [{"error": "no such release"}])], 1, outage=8))
        self.assertEqual(self.methods(), ["PUT"])
        self.assertGreaterEqual(sum(self.waits()), 300)

    def test_a_refused_token_ends_the_tries(self):
        self.grants = 1
        self.assertIn("rerun to attach", self.post([(200, [RUNNING, DROP])], 1))
        self.assertEqual((self.methods(), len(self.tokens)), (["POST"], 2))

    def test_a_connection_that_never_holds_is_red_after_a_bounded_wait(self):
        self.assertIn("rerun to attach", self.post([(200, [RUNNING, DROP])], 1))
        self.assertEqual(self.methods(), ["POST"] + ["PUT"] * 9)
        self.assertEqual(sum(self.waits()), 420)

    # Every preview call makes the preview again, so one that connected and dropped has nothing to attach to.
    def test_a_preview_waits_for_a_connection_and_is_then_made_once(self):
        self.assertIn("curl exit 18", self.post([(200, [RUNNING, DROP])], 1, "previews", outage=8))
        self.assertEqual(self.methods(), ["POST"])
        self.assertEqual(json.loads((self.dir / "k3s-release.ndjson").read_text()), RUNNING)


if __name__ == "__main__":
    unittest.main()
