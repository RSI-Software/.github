# k3s deploy

[`k3s-deploy.yml`](../.github/workflows/k3s-deploy.yml) releases one app from `main` or `staging` through k3s-hq.

1. **Tag** the commit `<prefix><N>`, its own job
2. **Build** each image, one leg each: [image build](image-build.md)
3. **Push** it to zot as `<repository>:<commit>`
4. **Render** the manifests with the pushed digests
5. **Post** them to k3s-hq, OIDC-signed
6. **Red** on any result but `released`

A **pull request only builds**: no tag, push, or release.

Route: `https://k3s.rsi.nz/api/releases`, LAN, unless `engine` is `staging`.
k3s-hq then pins, migrates, rolls out, checks and undoes: [Releases](https://github.com/RSI-Software/rsi/blob/main/apps/k3s-hq/README.md#releases).

## Caller

```yaml
  deploy:
    needs: verify
    if: github.event_name == 'pull_request' || contains(fromJSON('["refs/heads/main", "refs/heads/staging"]'), github.ref)
    permissions:
      contents: write
      actions: write
      id-token: write
    uses: RSI-Software/.github/.github/workflows/k3s-deploy.yml@<full SHA>
    with:
      app: ${{ github.ref == 'refs/heads/staging' && 'shop-staging' || 'shop' }}
      prefix: ${{ github.ref == 'refs/heads/staging' && 'shop-staging/r' || 'shop/r' }}
      images: '[{"repository": "shop", "dockerfile": "deploy/Dockerfile", "build-args": "COMMIT=${{ github.sha }}"}]'
      manifests: cp deploy/k3s/${{ github.ref == 'refs/heads/staging' && 'staging' || 'prod' }}/*.yaml "$K3S_DEPLOY_OUT"
```

- Staging's manifests name **its own namespace, host and database**
- `app` is a **k3s-hq record** the caller owns
- k3s-hq refuses a branch other than **the one its environment names**
- A `staging` run needs a prefix with **`-staging/`**, so its tags never match Production's
- `prefix` sets the **tag namespace**, default `r`
- `engine` is `live` (default) or `staging`, for an App **made on HQ's Staging copy**; any other value fails the run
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

## Lost connection

The release runs in the cluster, so it **outlives a dropped reply**.
The release job tries again up to **9 times**, 7 minutes of waits in all, each with a **fresh token**.

- A call that **never connected** is the same `POST`
- Any later drop sends a `PUT`, which **only attaches**
- A `released` or `failed` result is **final**
- Any `4xx` is **final**

The job **never sends a second `POST`** once one may have arrived: k3s-hq would start a failed release again, or replace a rollback or a newer release.
An engine without `PUT` answers `405`, and the job **fails with "rerun to attach"**.
Before a rerun, check in HQ that the release **did not fail** and **nothing replaced it**.

## Overtaken commits

`GITHUB_TOKEN` cannot tag a commit whose workflow files its branch has since changed: the tag call gets a 403.

- If the branch has a **newer commit**, this run starts the caller's workflow again on that branch, with the **same inputs**
- **That run** releases the branch's head and this change
- **This run** ends green with no `revision`
- **Any other 403** fails red

A caller's path filters may never start a run for the newer commit, so skipping alone would strand the change.
