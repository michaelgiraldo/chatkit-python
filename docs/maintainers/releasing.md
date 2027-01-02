# Verify and publish a release

Turnspan ships a Python wheel on GitHub. Prepare one pull request, verify
the merged commit, and approve the resulting draft. Publication starts
the manual deployment. [Finish the release](#finish-the-release) by
checking the public package, live manual and local workspace separately.

| What you want to check | Command | Source |
| --- | --- | --- |
| Working tree | `make check` and `make candidate-check` | Local files, including edits |
| Python API | `make api-check` | Public declarations compared with the previous wheel |
| Committed candidate | `make preview-docs` and `make release-check` | Local `HEAD` |
| Public release | `make stable-docs` | Latest published manifest, wheel and tagged source |
| Live installation | `make rehearse-release EXPECTED_SHA=COMMIT_SHA` | Public package and deployed pages, read only |

## Choose a version

Use `turnspan` for the Python distribution and import. The historical
`openai-chatkit 1.6.6+turnspan.19` wheel remains available under its
original name. Track the [upstream baseline](upstream.md#integration-boundaries)
separately. [Moving an application from Turnspan 19](../migrations/19-to-20.md)
requires replacing the dependency.

| Change | Example after 20.0.0 |
| --- | --- |
| Fix that keeps the public contract | `20.0.1` |
| Compatible capability | `20.1.0` |
| Breaking contract or migration | `21.0.0` |

Use a full Git commit SHA to identify a routine candidate. Python recognizes
`20.0.0rc1` as a prerelease. Text after `+` is a local version label.
Turnspan allows canonical `rcN` checkout builds for testing and promotes
only final `X.Y.Z` versions. The tag for 20.0.0 is `v20.0.0`.

## Prepare the candidate locally

1. Write a `## Unreleased` section at the top of the [changelog](../release.md).
   Describe app impact and name new public symbols. Keep subheadings at level
   three or lower. The release tool pins relative links to the verified commit.
2. For a major version, write `docs/migrations/PREVIOUS-to-NEXT.md` using
   major numbers. Link it from the release notes, `docs/_edition.md` and
   `zensical.toml`. Name changed and removed symbols such as `Server.__init__`.
   Minor and patch releases keep the current major upgrade guide.
3. Run `make prepare-release TURNSPAN_VERSION=24.0.0`, substituting the
   intended version. It verifies the latest public release, stages the version and
   `uv.lock` in a temporary directory, promotes the authored heading and
   records the migration writer in `release/previous.json`. It applies the
   files after validation. A second run accepts an already prepared section.
4. Inspect the diff. Run `make release-readiness` to repeat validation without
   writing changes. Run `make check`, `make candidate-check` and
   `make sdk-min-check`. Repeat the suite and SDK minimum check with
   `TURNSPAN_PYTHON=3.15`. Check [SQLite upgrades](#verify-sqlite-upgrades).
5. Commit the candidate. Install Chromium with `make browser-install`.
   Use a new directory each time to keep prior evidence intact.

```sh
make release-check RELEASE_OUTPUT_DIR=build/local-release
make candidate-docs RELEASE_BUNDLE=build/local-release
```

Inspect the generated notes, install command and migration in
`build/candidate/stable-docs/`. The URL names a future asset. Only a
published release supplies the public manual.

In browser checks, use `send_message` from `tests/helpers/browser.py` for
consecutive messages. ChatKit can render the reply while the input still
ignores Enter. The helper listens for `chatkit.response.end` before
submitting and waits for that event before returning. Use `start_message`
when the check needs an active stream, such as stopping or superseding a
turn. The live input check waits for a visible draft, sends a correction
through a second server and verifies that only the replacement survives
a browser reload.

### Reproduce the wheel

`make wheel-check`, `make candidate-check` and `make release-check` build
the wheel twice with the `uv_build` version pinned in `pyproject.toml`.
The first build uses the source distribution. The second builds directly
from a fresh copy of the package inputs with different file timestamps,
time zone and, on Unix, file creation permissions. A SHA-256 mismatch
stops verification before installation. Only the first wheel goes on to
consumer tests and publication.

For a release built with `uv_build`, check out its exact commit in a clean
directory, run `make build` and compare the SHA-256 of the wheel in
`dist/` with `wheel.sha256` in the published `turnspan-release.json`.
If they differ, check the source bytes and pinned backend version before
comparing the ZIP contents and metadata.

### Review the Python API

The checker reads source declarations from the previous verified wheel
without importing it. It compares functions, methods, constructors, model
fields, aliases and explicit re-exports in public modules. It ignores bodies
and private helpers. The release build also compares the wheel to the
checkout. A removed or changed declaration requires a major release and
migration coverage. Additions need at least a minor release and an explanation.

This is a conservative check. Even a compatible signature edit can be
flagged. Review behavior, generated fields, error handling, database
formats and the browser protocol separately. A wording match alone cannot
establish that a migration is correct.

### GitHub rate limits

In GitHub Actions, each read-only job fetches the latest public release
once with its job token. The isolated checks receive the path to that
record. Only the metadata step needs the token. The draft and publish
jobs use their existing GitHub CLI access to check the approval rule.

Locally, the checker retries the latest release lookup through the GitHub
CLI if GitHub reports that the anonymous API quota is exhausted. Sign in
with `gh auth login` or wait for the quota to reset. In both environments,
the wheel and manifest must be publicly downloadable and match the
verified tag and digests.

### Review dependency changes

Review [new upstream changes](upstream.md#review-new-upstream-changes).
Run `make dependency-check` with the version of uv used in CI. It checks
direct minimums against `uv.lock`, previews compatible upgrades, shows newer
direct releases and checks for known vulnerabilities without changing the lockfile.

The wheel checks compare the base requirements in `pyproject.toml` with the
wheel metadata. Each clean install must resolve an Agents SDK from the
declared version range on the package index. For a Git requirement,
verify the exact commit instead. Check both Python rows in the release notes.
Include any special installation steps in the
[changelog](../release.md) so they appear in the generated notes.

Review the changelog and test the candidate before adopting an upgrade.
Set each direct dependency's minimum in `pyproject.toml` to the tested
version. Update every declaration, including extras and development
groups, and regenerate `uv.lock` in the same commit. Keep the upper bound
unless you have tested the next series. Review the Python minimum separately.

`make sdk-min-check` exercises all runtime extras and turns deprecation
warnings into errors. Use `make sdk-check AGENTS_VERSION=VERSION` for a
published Agents SDK or `AGENTS_REVISION=FULL_SHA` for a reviewed Git
commit. Set `OPENAI_VERSION` to test the OpenAI client.
Add `FULL=1` for the full suite. [Review SDK behavior](upstream.md#sdk-checks)
before changing the supported ranges.

### Preview the release manual

The preview builds the public layout from committed `HEAD` in a temporary
checkout. Commit any [artwork](brand.md), theme or documentation changes
before running it. The preview label distinguishes this build from the
public site. The wheel command and tag checkout instructions appear only
in the verified manual.

```sh
make preview-docs
python3 -m http.server 8001 --bind 127.0.0.1 --directory build/preview-docs
```

Open [the preview](http://127.0.0.1:8001/) on a desktop and at phone width.
Switch between light and dark mode. Check the Fold behind the overview
title, the split T on articles, the mobile drawer and keyboard search.
Compare **Copy install command** against **Show command**. Previews use
the local checkout. For a release, verify the entire wheel URL and hash
against the release notes. Check the quickstart and a nested API page.
Check the migration destination for this version. Stop the server with
Ctrl+C. Only the separate `build/stable-docs/` directory goes to Pages.

### Verify SQLite upgrades

Test one upgrade path from the current stable wheel to the candidate.
The verifier checks the writer’s SHA-256 before installation. On each
supported Python version, one process writes disposable databases and
another opens them with the installed candidate.

| Fixture | What the candidate must prove |
| --- | --- |
| Conversation | Check integrity and caller isolation. Retry a message with private tool history. |
| Approvals | Resume matching waiting and accepted reviews from Turnspan 23 in both delivery modes. Verify one execution per decision and block a missing tool before execution. |
| Hosted MCP | Reject a changed destination before claiming a decision. Check both delivery modes and refuse checkpoints written without destination verification. |
| Browser tools | Resume waiting and accepted callbacks with all four memory and continuation combinations. Replay each result once. |

Check `version` and both `consumers` entries in `release/previous.json`
after running `make prepare-release`. Each writer installs the SDKs recorded
for its Python interpreter. A Git-based Agents SDK entry includes the
version and full commit SHA. The verifier checks the wheel requirement,
then checks the installed source when that release becomes the writer.

Keep this fixture pinned until preparing the next release. Add regression
cases for changes to saved data and run the [custom store checks](../guides/custom-store.md).

## Verify the merged commit

Review the branch and its commits before pushing. Open one PR to `main`.
The branch rule requires **CI** and **Tests (Python 3.15)** on an up-to-date
branch. When authorized to merge, enable auto-merge for that specific PR
using its reviewed head SHA.

```sh
gh pr merge PR_NUMBER --repo michaelgiraldo/chatkit-python \
  --auto --merge --match-head-commit REVIEWED_HEAD_SHA
```

[Verify Turnspan release](https://github.com/michaelgiraldo/chatkit-python/actions/workflows/turnspan-release.yml)
starts after a successful push CI on `main`. A final version change relative
to the merge commit’s first parent selects a release. The workflow checks
the latest eligible CI run and requires the exact commit at the tip of
`main`. A PR run cannot authorize a release.

The read-only job [reproduces the wheel](#reproduce-the-wheel), tests
both Python versions, exercises Chromium, renders the proposed manual and
uploads the wheel, generated notes and `turnspan-release.json`. The manifest
records the commit, CI URL, wheel and notes digests, SDK versions and browser
result. The write jobs download that artifact by ID and check the manifest
digest separately.

The [model retirement check](../guides/let-users-pick-tools-and-models.md#monitor-model-retirements-in-github-actions)
runs when a version bump lands on `main`. Review the summary for warnings
even if the job passes. Monitoring never blocks staging or publication.

A separate job restricted to `main` maintains the [public picker issue](../guides/let-users-pick-tools-and-models.md#follow-the-picker-issue).
It uses a temporary `GITHUB_TOKEN` with `contents: read` and `issues: write`
and has no OpenAI access. Leave the bot’s HTML markers intact. It preserves
comments and any notes outside those markers.

If the issue job warns, check for an existing issue before retrying.
A timed-out write may have succeeded. Start a new **Check model retirements**
run on the latest `main`. The job checks open and closed issues before
writing and skips stale commits. If it finds duplicate or damaged markers,
it warns instead of choosing an issue to edit.

## Publish the verified wheel

The draft job uploads the wheel and manifest and uses the generated notes
as the release description. Review the draft’s tag, commit, hash-pinned
command, migration link and two Python rows. Approve the
`turnspan-publish` environment for this run when ready. The publication
job compares the draft again before making it public. Keep `main` at the
verified SHA until publication.

GitHub locks published tags and assets for new releases. If a published
wheel needs correction, prepare a new version. GitHub keeps the historical
Turnspan 19 release under the earlier policy.

## Update the stable install links

Publication builds the manual from the public tag. The builder checks the
latest stable release, manifest, tag target, wheel bytes, package metadata
and notes. It installs the public wheel in a clean Python environment and
imports `Server`. It uses the tagged documentation and theme with the shared
README introduction. It generates the install command, migration link and
quickstart checkout in a temporary directory. No follow-up PR is needed.

The Pages job deploys only after those checks. The live check compares the
overview, quickstart, migration, changelog and API page to the rendered
files. A failure here can leave a published wheel with an older manual.

## Finish the release

GitHub Actions verifies the public release and the deployed manual.
The maintainer who runs the release also checks the local workspace.
If you resume an interrupted release, inspect the existing run, public
tag and local changes first. Continue from the last verified step.

Report each outcome with evidence. If a check failed or could not run,
say which part is incomplete and what would resolve it.

| Outcome | Evidence to report |
| --- | --- |
| Publication | Link the release and passing CI and verification runs. Confirm the tag and manifest identify the approved merge commit and the downloaded wheel matches the verified SHA-256. |
| Live manual | Link the deployment and live check. Confirm the install command points to that wheel and digest, the quickstart uses the published tag and the migration link opens the correct guide. |
| Workspace | Identify the permanent checkout's branch and commit, the checks that passed, what you retired and the reason for any exceptions. |

For example, if the wheel is public but Pages failed, report the release
as published and the manual as pending. Keep the workspace for
[recovery](#recover-a-failed-run). Resume deployment without republishing.

### Leave the workspace ready

Before removing a release worktree or branch, confirm its changes landed
on the intended base and check for open PRs on both the fork and upstream.
Inspect uncommitted work, untracked files and ignored outputs. A clean Git
status can hide a local database or the only copy of a build. Preserve
anything unique or still in use. Limit cleanup to the authorized release
resources and verify the result.

When safe, fast-forward the permanent checkout's `main` to `origin/main`.
After updating it, run `make sync` and `make check` to verify the development
environment. If another task owns that checkout or the histories have
diverged, leave it intact and report the discrepancy. If `main` has advanced
since publication, verify the tag against the original release commit.

## Recover a failed run

| Failure | Next action |
| --- | --- |
| CI or verification | Fix the cause and check the exact merged SHA again. Use `verify` for a read-only run. |
| Draft upload interrupted | Rerun failed jobs in the same run. Matching assets are retained and only missing files are uploaded. |
| Draft, tag, latest release or SHA disagrees | Stop and inspect the conflicting record. A stale draft needs explicit review. Never overwrite an asset. |
| Approval pending | Review the existing draft. Keep the same verified artifact. |
| Publication succeeded but Pages failed | Dispatch `docs` with the published SHA. The workflow requires it to still be latest. |
| Only the live check failed | Retry the failed job after the new files have propagated. |

Use a manual `release` dispatch for a corrected candidate on `main` whose
version did not change again. This rebuilds and checks the candidate and
still requires approval. Prefer the original run for a partial draft.

```sh
gh workflow run turnspan-release.yml --repo michaelgiraldo/chatkit-python \
  --ref main -f mode=docs -f sha=FULL_PUBLISHED_SHA
```

To rehearse locally, supply the latest published commit. Optionally set
`RELEASE_BUNDLE` to the directory downloaded from its verification run.
The command installs the public wheel in an isolated interpreter and
checks live pages without publishing or deploying. When a bundle is supplied,
it also compares the wheel, manifest and notes byte for byte.

```sh
make rehearse-release EXPECTED_SHA=FULL_PUBLISHED_SHA RELEASE_BUNDLE=verified
```

## Repository settings

Keep required checks associated with GitHub Actions. Require a pull
request with zero mandatory peer approvals for this solo-maintained fork.
Enable auto-merge and immutable releases. Restrict `turnspan-publish` to
`main` with the repository owner as required reviewer and allow the owner to
review their own run. Keep Pages on GitHub Actions and restrict
`github-pages` to `main`. Only the draft and publish jobs need repository
write access. The deployment job uses Pages and identity token permissions.
