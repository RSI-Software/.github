# Image build

[`actions/image-build`](../actions/image-build/action.yml) is the **one image build** for RSI CI: node BuildKit, zot as registry and cache.
[k3s deploy](k3s-deploy.md) runs it per image; any `ci` job can.

```yaml
      - id: image
        uses: RSI-Software/.github/actions/image-build@<full SHA>
        with:
          image: shop
          push: ${{ github.event_name == 'push' && github.ref == 'refs/heads/main' }}
          tag: ${{ github.sha }}
          file: deploy/Dockerfile
          build-args: |
            COMMIT=${{ github.sha }}
      # ${{ steps.image.outputs.digest }}: the pushed digest
```

| Input | Default |
| --- | --- |
| `image` | required, no host or tag |
| `push` | `false` |
| `tag` | required with `push` |
| `context` | `.` |
| `file` | `Dockerfile` |
| `target` | last stage |
| `build-args` | one `KEY=VALUE` per line |
| `no-cache` | `false` |
| `cache-export` | `false` |
| `cache-from` | `true` |

- **Push** builds on [`buildkitd-main`](https://github.com/RSI-Software/rsi/blob/main/infra/docs/rsi-k3s.md#buildkit)
- **No push** builds on `buildkitd-pr`, **writes nothing to zot**
- **Local BuildKit cache** serves routine builds; **`cache-from`** reads `<image>:cache` for cold fallback unless `false` or `no-cache`
- **Routine pushes skip** `--cache-to`; only `cache-export: true` or `no-cache: true` writes `<image>:cache` in **min mode**
- Zot retention keeps `:cache` only while it stays among recent tags; seed it on weekly `no-cache` refreshes or explicit `cache-export: true` when cold failover speed matters
- A **failed cache write** never fails the build
- `digest` **output**: the pushed digest, or empty
- **Push login** comes from ARC's `RSI_REGISTRY_CONFIG`
- **Pin a full SHA**, as for [k3s deploy](k3s-deploy.md#caller)
