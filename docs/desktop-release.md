# Desktop release

[`desktop-release.yml`](../.github/workflows/desktop-release.yml) builds one Electron app for **Linux, Windows and macOS**, **all on Linux**, on the caller's CI runner.

| OS | Ships | Made with |
| --- | --- | --- |
| Linux x64 | AppImage | electron-builder |
| Windows x64 | NSIS installer | electron-builder under Wine |
| macOS arm64 | `.app` in a zip | electron-builder, then `rcodesign` |

Given a **tag**, it **attaches the builds** to that release; a missing release is **created with generated notes**.

## Caller

```yaml
on:
  push:
    tags: ["v*"]

jobs:
  desktop:
    uses: RSI-Software/.github/.github/workflows/desktop-release.yml@<full SHA>
    permissions:
      contents: write
    with:
      tag: ${{ github.ref_name }}
```

- Repo variable **`RSI_CI_RUNNER=ci`**, per [CI](ci.md#checklist)
- `tag` **empty builds only**
- Artifacts `desktop-<os>`, kept **1 day**
- `working-directory`: the app's **`package.json`**
- **Bun** installs, from `packageManager`
- Output stays in electron-builder's **`dist/`**
- The app's config **sets name and id**

## Unsigned

Builds are **unsigned**, for team apps.

- Windows **SmartScreen warns**
- macOS gets an **ad-hoc** signature only
- macOS users **run `xattr -cr`** on a downloaded app
- **No auto-update** metadata ships
- macOS **auto-update needs** a Developer ID

## Footguns

- **Native modules** need Windows and macOS prebuilds
- Windows builds **only on `ci`**: Kata lacks 32-bit
- **Wine installs** each run: **1.4 GB**, too big to bake
