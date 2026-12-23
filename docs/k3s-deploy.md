# k3s deploy

[`k3s-deploy.yml`](../.github/workflows/k3s-deploy.yml) releases one app from `main` through k3s-hq.

1. **Tag** the commit `<prefix><N>`, its own job
2. **Build** each image, one leg each: [image build](image-build.md)
3. **Push** it to zot as `<repository>:<commit>`
4. **Render** the manifests with the pushed digests
5. **Post** them to k3s-hq, OIDC-signed
6. **Red** on any result but `released`

A **pull request only builds**: no tag, push, or release.

Route: `https://k3s.rsi.nz/api/releases`, LAN.
k3s-hq then pins, migrates, rolls out, checks and undoes: [Releases](https://github.com/RSI-Software/rsi/blob/main/apps/k3s-hq/README.md#releases).

## Caller

```yaml
  deploy:
    needs: verify
    if: github.event_name == 'pull_request' || github.ref == 'refs/heads/main'
    permissions:
      contents: write
      actions: write
      id-token: write
    uses: RSI-Software/.github/.github/workflows/k3s-deploy.yml@<full SHA>
    with:
      app: shop
      images: '[{"repository": "shop", "dockerfile": "deploy/Dockerfile", "build-args": "COMMIT=${{ github.sha }}"}]'
      manifests: cp deploy/k3s/*.yaml "$K3S_DEPLOY_OUT"
```

- `app` is a **k3s-hq record** the caller owns
- `prefix` sets the **tag namespace**, default `r`
- Each `images` item takes optional **`cache-export`** and **`cache-from`**, defaulting per [image build](image-build.md)
- `revision` **output**: the tag, e.g. `r12`
- **`K3S_DEPLOY_REVISION`** holds the **full tag**
- It reaches the **build-arg** and **manifests env**
- **Write grants** reach only the tag job
- A **PR run** builds each image, **pushes nothing**
- The caller takes **`workflow_dispatch`**
- **Pin a full SHA**; k3s-hq admits SHA or main
- **Pins** container `image` and OCI volume `image.reference`
- **Other images by digest**, or k3s-hq refuses

## Promote

A `source` input releases what **another record tested**, with **no build**.

```yaml
  production:
    needs: staging
    permissions:
      contents: write
      actions: write
      id-token: write
    uses: RSI-Software/.github/.github/workflows/k3s-deploy.yml@<full SHA>
    with:
      app: shop-prod
      source: shop-staging
      images: '[{"repository": "shop"}]'
      manifests: cp deploy/k3s/prod/*.yaml "$K3S_DEPLOY_OUT"
```

- `source` is a **record of the same repository**
- `images` **resolve** to zot's `<repository>:<commit>`
- k3s-hq admits **what the source's pass ran**
- **Any other digest** fails red
- **Run it at the commit** the source released

## Revisions

- A **rerun reuses** the commit's tag and reposts
- A **new commit takes** the highest number plus one
- A **taken number** rereads the tags and **retries**
- A **rolled-back number** is **never reused**

## Overtaken commits

`GITHUB_TOKEN` cannot tag a commit whose workflow files differ from main's head: the tag call gets a 403.

- **Main past the commit** dispatches the caller on main, with the **same inputs**
- **That run** releases main's head and this change
- **This run** ends green with no `revision`
- **Any other 403** fails red

A caller's path filters may never start a run for the newer commit, so skipping alone would strand the change.
