# Stack lint drift

**`actions/stack-lint` checks root lint rules** against [`stack.oxlintrc.json`](../actions/stack-lint/stack.oxlintrc.json) beside it.
That file is **the one home** for RSI's stack rules; `@main` callers read it at run time.
A repository's **own copy is a caller's copy**: this action checks it.

Run it inside the existing checks job, **after checkout and `bun install`**:

```yaml
- uses: RSI-Software/.github/actions/stack-lint@main
```

It needs **no caller token or secret**; this repository is public.

**Bun loads a static `vite.config.ts`** by default; `config:` selects another Vite+ or Oxlint JSON config.
Inline and relative JSON `extends` are resolved in order, then root rules override them.
Unsupported dynamic configs and unreadable files fail the job.

**Every authoritative rule must match severity and contain its options.**
Rule aliases, option order, diagnostic messages and additional local restrictions do not cause drift.
Existing per-file overrides remain local: this checks the shared root rules, not baseline exemptions.

**Local verification:** `python3 -m unittest discover -s tests -v` runs the action's comparison script with passing and drifted copies of the shipped rules.
