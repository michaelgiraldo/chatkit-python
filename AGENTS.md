# Maintaining Turnspan

Turnspan is a public fork of `openai/chatkit-python`. Own the requested
outcome through verification and cleanup. Choose the simplest approach
that fits the evidence. Investigate unexpected results, resolve what you
can within the authorized scope, and explain any remaining risk.

## Before starting work

Check which repository, branch and commit you are working on. Compare the
checkout with the intended base. Inspect local changes and linked worktrees
for work in progress or an interrupted release. Account for discrepancies
before building on them. Preserve unrelated work.

- For Turnspan maintenance, start a `codex/` branch from the latest
  `origin/main`. Follow [CONTRIBUTING.md](CONTRIBUTING.md) for checks and
  the PR destination.
- For a fix intended for OpenAI, start a separate branch from the fetched
  `upstream/main`. Follow the
  [upstream contribution guide](docs/maintainers/upstream.md#prepare-an-upstream-contribution).
  Review upstream changes before integrating them into Turnspan. If a fix
  is needed before release, pin a reviewed version or commit.

## Verify and share changes

Check for existing issues and PRs. Extend the evidence for an existing
report when appropriate. Reproduce bugs with synthetic inputs and include
a focused regression test. Verify affected apps in their own repositories
when authorized. Preserve licenses and notices and credit community patches.

A push to this fork is public. Keep app code, business workflows, prompts
and app-specific tests in their own repositories. Exclude credentials,
real conversations, customer data, configuration exports, proprietary
source, private logs and screenshots, private addresses and private
repository names. Use synthetic examples in public reports.

Review each outgoing commit and the combined diff against the intended
base before every push. Check filenames, commit messages, PR text and
attachments too. Push only the intended branch to `origin` when authorized.

## Finish the work

Check the result independently. Report what changed, which checks ran,
what they proved and any gaps. Respect the requested stopping point.
If asked to commit locally, stop before pushing or opening a PR.

For a release, follow the [release guide](docs/maintainers/releasing.md)
through [workspace verification](docs/maintainers/releasing.md#finish-the-release).
Report publication, live documentation and workspace readiness separately.
Verify the public tag and wheel against the approved commit. Confirm the
live install and migration links. Retire only verified, authorized resources
from this task. Protect active contributions, local instructions, databases,
unique files and any workspace needed for recovery. Explain what remains
and why.
