# k3s preview

[`k3s-preview.yml`](../.github/workflows/k3s-preview.yml) runs a copy of each app a pull request changes, and links it there.

1. **Pick** the opted-in apps the change reaches
2. **Build** their images: [image build](image-build.md)
3. **Push** them as `previews/<repository>:pr-<number>`
4. **Render** the manifests as [k3s deploy](k3s-deploy.md) does
5. **Post** each app to k3s-hq, OIDC-signed
6. **Link** the copies in **one comment**, updated in place

Address: `https://<host>--pr-<number>-<repository>.rsi.nz`, **sample data** only.
Route: `https://k3s.rsi.nz/api/previews`, LAN, unless `engine` is `staging`.

With `engine: staging` the address is `https://<app>--pr-<number>-staging--staging.rsi.nz`, and HQ's Staging copy runs the preview.

## Caller

Give previews **their own workflow**, so no check waits on one.

```yaml
name: previews
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review, closed]
  schedule:
    - cron: "17 * * * *"

concurrency:
  group: previews-${{ github.event.pull_request.number || 'sweep' }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}

jobs:
  preview:
    permissions:
      contents: read
      id-token: write
      pull-requests: write
    uses: RSI-Software/.github/.github/workflows/k3s-preview.yml@<full SHA>
    with:
      apps: |
        [{
          "app": "shop",
          "images": [{"repository": "shop", "dockerfile": "deploy/Dockerfile", "build-args": "COMMIT=${{ github.sha }}"}],
          "manifests": "cp deploy/k3s/*.yaml \"$K3S_DEPLOY_OUT\""
        }]
```

- `app` is a **k3s-hq record** the caller owns
- `host` is the record's **`<host>.rsi.nz`**, default `app`
- `host` has no effect with `engine: staging`
- `images` and `manifests` are as in **k3s deploy**
- **`K3S_DEPLOY_REVISION`** is `pr-<number>` in manifests
- `engine` is **`live`** (default) or `staging`
- `reached` names the **changed apps**; empty is all
- `closed` and `schedule` **remove** previews; keep both
- **Never require** its checks for a merge

**`concurrency` is required**, on the whole workflow as above.
Without it, a run still going when a pull request closes **brings its preview back**, and two runs at once make **two comments**.

## Who gets one

- A **fork never does**: its code gets no token
- **Drafts wait** until ready
- A merge conflict **starts no run**

The **caller decides** the rest, such as skipping pull requests into some branches.

## Failure

- The comment **says why**, in k3s-hq's own words
- A failed preview **stays green**
- A call that **never connected** is tried again
- A **dropped reply** is not: k3s-hq would start over
- At most **ten** run; the next is **refused**

## Removal

- **Closing or merging** to `main` removes it
- The **sweep** removes what a close event missed
- It asks GitHub about **each preview** k3s-hq lists
- Either way, the comment **says it is removed**
- **No answer** from GitHub removes nothing

## Limits on its token

- k3s-hq takes it on **`/api/previews`** only
- **No job** can write contents, so none can tag
- The **author's code** cannot write the comment
- The comment links only **the app's own address**
