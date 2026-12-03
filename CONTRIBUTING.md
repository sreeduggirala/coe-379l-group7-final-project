# Contributing: stacked PR workflow

The build is a stack of small PRs; see [docs/PLAN.md](docs/PLAN.md#the-pr-stack) for the full list and dependency tree.

## Starting a PR

Branch from the PR you depend on, not from `main`:

```bash
git fetch origin
git switch -c feat/snapshots origin/feat/contracts
# ...work, commit...
git push -u origin feat/snapshots
gh pr create --base feat/contracts --title "PR 7: snapshots" --body "..."
```

Set the PR's base to its parent branch so the diff shows only your changes. Put `Depends on #<n>` in the description.

## Merging

- Merge bottom-up. A PR merges only after its parent has merged into `main`.
- Use **merge commits**, not squash or rebase merges. Squashing rewrites the parent's commits, which forces every PR above it to be rebased by hand.
- After a parent merges, GitHub retargets the child PR's base to `main` automatically. Then update your stack:

```bash
git fetch origin
git switch <top-of-your-stack>
git rebase --update-refs origin/main
git push --force-with-lease origin <each-branch-in-the-stack>
```

## Rules

- One teammate review per PR, ideally from outside your track (Q&A prep).
- CI must be green: `uv run pytest` (offline), plus `lake build` with no `sorry` once `lean/` exists.
- Keep PRs to roughly 15 minutes of review. Split if larger.
- Never commit `.env` or API keys. Snapshots must not contain keys (FRED URLs are stored without `api_key`).
