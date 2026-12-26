# Verify and publish a release

The working tree, the committed candidate and the published release can
differ. Check which one you are testing.

| Source | What it determines | Local check |
| --- | --- | --- |
| Working tree | Candidate code, lockfile, examples and API docs | `make check` and `make candidate-check` |
| Committed `HEAD` | Candidate manual, wheel and generated release notes for a rehearsal | `make preview-docs` and `make release-check` |
| `stable-release.toml` | Published wheel, install command and manual | `make stable-docs` |

## Prepare the candidate locally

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

Bump the `+turnspan.N` suffix in `pyproject.toml` and run `uv lock`.
Update the checkout migration link in `docs/_edition.md` and the manual
navigation in `zensical.toml`. Add one [changelog section](../release.md)
with the exact package version.
Follow the existing level-two heading format. Use level-three headings
within the release and link to the migration guide for breaking changes.
The release tool stops at the next level-two heading and pins relative
links to the verified commit.

1. Run `make check` for formatting, lint, type checks, tests and docs.
   Run `make stable-docs` separately to check the existing public manual.
2. Run `make candidate-check` to exercise a wheel built from the working
   tree on Python 3.14 and 3.15. PR and main CI run the same check.
3. Install Chromium with `make browser-install` and commit the candidate.
   Run `make release-check` to build from that commit and exercise the ChatKit
   web component in Chromium. Set `RELEASE_OUTPUT_DIR` to a new directory to
   keep the local wheel, manifest and notes. Uncommitted edits are excluded.
4. Read the generated notes. Check the install command, migration link and
   test matrix. [Preview the release manual](#preview-the-release-manual).
   Repeat the rehearsal after any fixes.

Python 3.14 is the library minimum. Hosted CI and release verification ask
`actions/setup-python` for the latest available patch in each tested Python
series and tell `uv` to use those interpreters. For a local rehearsal, check
the Python versions printed in the wheel verification table. They reflect
the interpreters `uv` found on your machine.

CI runs `make sdk-min-check` on both Python versions. It checks each direct
requirement against the lockfile independently, even when multiple extras
use the same package. It then tests the runtime minimums with all extras
together and treats deprecation warnings as errors.

Use `make sdk-check AGENTS_VERSION=VERSION` to test a published SDK against
streaming, handoffs, model history, retries and approvals. Add `FULL=1`
for the complete suite. To keep the locked Agents revision while testing
the OpenAI client, pass only `OPENAI_VERSION=VERSION`.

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

Candidate and release checks verify the SHA-256 of each historical wheel
before installing it. On each supported Python version, separate processes
create disposable SQLite databases with the published wheels. The installed
candidate then opens each database.

| Writer | What the candidate must prove |
| --- | --- |
| Turnspan 15 | Upgrade schema 2 to 3, check integrity and user isolation, retry a message with private tool history and resume waiting and accepted approvals. |
| Turnspan 16 approvals | Restore guarded reviews on schema 3, block incomplete checks, preserve receipts when a local tool is missing and run the approved tool once after restoration. |
| Turnspan 17 approvals | Resume waiting and accepted reviews with the published Agents SDK after a restart. Verify each approved tool runs once. |
| Turnspan 18 approvals | Resume pending and accepted reviews written by Agents SDK 0.28.0 in both delivery modes. |
| Turnspan 16 through 18 browser tools | Resume waiting and accepted callbacks in all four memory combinations. Verify that the browser and server results each appear once in the next local replay. |

The Turnspan 16 writer uses the released Agents SDK 0.27.0 and OpenAI
Python 3.68.0. This reproduces checkpoints saved after a cancelled parallel
check. Eight cases cover both delivery modes, waiting and accepted reviews,
and successful and cancelled checks. The candidate uses the opposite default
delivery mode to verify that the saved policy wins.

The Turnspan 17 writer uses OpenAI Python 3.72.0 and the
[Agents SDK commit in the published wheel](../guides/pin-the-fork.md#verify-the-turnspan-17-sdk).
Git and GitHub access are required to reproduce this historical environment.
The release check verifies the commit because the Turnspan 16 and 17
writers both report SDK version `0.27.0`. Turnspan 17 cannot save an
approval after a cancelled input check, so its four cases cover both
delivery modes and both review states.

The Turnspan 18 writer uses the versions in the
[public release manifest](https://github.com/michaelgiraldo/chatkit-python/releases/download/v1.6.6%2Bturnspan.18/turnspan-release.json),
Agents SDK 0.28.0 and OpenAI Python 3.74.1. The lockfile used OpenAI
Python 3.74.0. Test the pair installed by consumers of the wheel.

For Turnspan 16 through 18, eight callback cases per writer switch the worker's default,
check the original response ID or local history, and repeat the same
submission to verify that the model runs only once.

Keep all writers, their digests and the historical SDK pins in
`scripts/check-release.py` when updating `stable-release.toml`.
Add a migration case when persisted behavior changes, even if the database
schema stays the same. Check [custom approval stores](../migrations/16-to-17.md#port-a-custom-approval-store)
separately. Rehearse each app's [database upgrade](../migrations/15-to-16.md#upgrade-a-sqlite-database)
on a backup before deploying.

## Verify the merged commit

Open a PR to `main`, wait for CI and merge it. Record the resulting commit
on `main`. The workflow checks that this commit is reachable from `main` and
that its most recent push or manually triggered CI run on `main` passed.
A passing PR run alone cannot satisfy that check.

Run **Verify Turnspan release** using the merged commit's full 40-character
lowercase SHA in place of `COMMIT_SHA`.

```sh
gh workflow run turnspan-release.yml --repo michaelgiraldo/chatkit-python \
  --ref main -f sha=COMMIT_SHA
```

The workflow builds one wheel from the verified commit and tests it on both
Python versions. Checks include imports, app routes, attachments, browser
tools, saved approvals and recovery after a restart. The test
consumer also installs the `opentelemetry` extra to test span events and
simulates failures in storage, agent execution and HTTP delivery. The
public install command enables FastAPI and SQLite. The Chromium tests
also match the error reference shown to a visitor with the response header
and application report. If the release tag already points to a different
commit, prepare a new version and verify its merged commit.

## Publish the verified wheel

Publish the bundle from the successful GitHub Actions verification run.
Use its run ID in place of `RUN_ID`. Download the bundle into a fresh
directory, then verify it against the same SHA. The manifest records the
source commit, passing CI run, wheel digest and SDK versions used by
each Python consumer.

```sh
gh run download RUN_ID --repo michaelgiraldo/chatkit-python \
  -n turnspan-release-COMMIT_SHA -D verified
uv --no-config run --no-project --isolated --python 3.14 python scripts/check-release.py \
  --bundle verified --expected-sha COMMIT_SHA
```

Use the manifest's `tag` in place of `vPACKAGE_VERSION`. If the tag already
exists, confirm that it points to the verified commit. Attach the tested
wheel and manifest, and use the generated release notes. Those notes include
the hash-pinned install command and documentation links for the release.

```sh
gh release create vPACKAGE_VERSION verified/*.whl verified/turnspan-release.json \
  --repo michaelgiraldo/chatkit-python --target COMMIT_SHA \
  --notes-file verified/turnspan-release-notes.md --draft
```

Review the GitHub draft and publish it when ready.

## Update the stable install links

After publication, the latest release link can lead to a newer wheel than
the manual describes. Open a separate PR to advance the stable record.
Use the manifest's package version
(without the tag's leading `v`) in place of `PACKAGE_VERSION`.

```sh
make stable-install-write TURNSPAN_VERSION=PACKAGE_VERSION EXPECTED_SHA=COMMIT_SHA
make stable-install-check EXPECTED_SHA=COMMIT_SHA
```

Both commands check the public tag and wheel digest. Commit the updated
`stable-release.toml`. Run `make stable-docs` to build the public manual
into `build/stable-docs/`. The guides, examples, API reference and theme come
from the pinned commit. Advancing the record brings in the artwork from that
release automatically. The build shares the current README introduction,
generates the install command from the stable record and adds the matching
checkout instructions to the quickstart. Keep the shared introduction
accurate for the published version.

Follow the generated quickstart and install command. Check that the server
reference matches the installed wheel and that the changelog links to the
right migration. After the stable-record PR merges and its Pages deploy
passes, confirm the public manual shows the same version and wheel hash.
