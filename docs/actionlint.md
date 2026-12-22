# actionlint

`actionlint.yml` lints a repository's workflows with [actionlint](https://github.com/rhysd/actionlint).

## Rules

- **Pinned, sha256-verified** actionlint and shellcheck
- **shellcheck** lints each **`run:` script**
- **SC2016 off**, as single quotes are intended
- Runs on the **`ci` [lane](ci.md#runs-on)**
- Lints the caller's **`.github/workflows/`**
- **Skips workflows** the repository **disabled**, with a notice each
- An **unread state checks all**, as in a **private** repository
- **Skips drafts** and lower native-stack layers

The pins live in [`actionlint.yml`](../.github/workflows/actionlint.yml).

## Caller

Each repository calls it from its own file, never a job in `ci.yml`.

- Lives at **`.github/workflows/actionlint.yml`**
- Triggers on **workflow file changes**
- Runs **daily**, so **new rules** reach it unedited
- **`ready_for_review`** runs a draft-skipped lint
- **Never** a **required check**
- Pushes on the **default branch**

```yaml
name: actionlint
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
    paths: [.github/workflows/**, .github/actionlint.yaml]
  push:
    branches: [main]
    paths: [.github/workflows/**, .github/actionlint.yaml]
  schedule:
    - cron: "17 19 * * *" # each morning, NZ time
permissions: {}
jobs:
  actionlint:
    uses: RSI-Software/.github/.github/workflows/actionlint.yml@main
    permissions:
      contents: read
```

This repository holds the reusable at that path, so its `ci.yml` is the caller.

## Self-hosted labels

actionlint refuses unknown runner labels.
List the repository's own labels in `.github/actionlint.yaml`:

```yaml
self-hosted-runner:
  labels: [ci, ci-heavy]
```

## Policy

After the lint, a Bun script **checks drift** from the [CI checklist](ci.md#checklist).
It reads parsed workflows and **evaluates job `if:` and `cancel-in-progress`** under a draft PR, a lower stack layer, and a `main` push.

| Rule | Item | Flags when |
| --- | --- | --- |
| `runner-var` | 1 | `RSI_CI_RUNNER` is not `ci`; public repos skip it |
| `one-job` | 2 | two jobs install on one lane |
| `lane` | 3 | a hard-coded lane |
| `route` | 3 | a lane skips its overflow route |
| `hosted` | 3 | GitHub-hosted; public repos skip standard runners |
| `host` | 3 | outside rsi-k3s |
| `timeout` | 4 | a job lacks `timeout-minutes` |
| `no-edited` | 5 | `edited` with other types, or a body edit runs a job |
| `main-cancel` | 5 | a `main` push cancels |
| `skip-draft-stack` | 5 | a draft, or unfiltered lower layer, starts a pod |
| `shallow` | 7 | `fetch-depth: 0` or `--unshallow` |
| `pr-title` | 8 | no shared PR title caller |
| `title-push` | 8 | PR title runs on `synchronize` |
| `commitlint` | 8 | a step, config, or dependency |
| `actionlint` | 9 | no shared actionlint caller |
| `stack-lint` | 10 | lint config, no stack-lint step |
| `k3s-pin` | | k3s-deploy below the minimum SHA |
| `allow-comment` | | a `# ci-policy: allow` comment |

A rule **warns** until **every caller passes it**, then **joins `FAIL`**.

- **Fails** only on a rule in `FAIL`
- `runner-var` fails **only the scheduled run**
- `k3s-pin` **never fails**: it reads the GitHub API
- `actionlint` **never fails**: a caller can't lack itself
- **A crash** never fails a caller
- The **script** holds **`FAIL`** and the k3s pin floor
- A **red scheduled run** alerts like a red `main` deploy

## Exceptions

[`ci-policy-exceptions.yml`](../.github/ci-policy-exceptions.yml) is the **only** exception list.
Each entry **waives one rule** for **one repository**, or for **one job** there:

```yaml
- repo: example
  rule: host
  job: deploy.yml/staging
  reason: deploys run on the staging host
  issue: RSI-123
```

- Needs **`repo`, `rule`, `reason`, `issue`**
- **`job`**: `<workflow file>/<job id>`; name it for job findings
- A waived finding prints as a **notice**, never fails
- Each run prints **one notice per entry**
- An entry that **waives nothing warns**: remove it
- A repo's own comment **waives nothing**: `allow-comment`
- Callers read the list on **`main`**; this repository reads its checkout
- An **unreadable list** warns and waives nothing
