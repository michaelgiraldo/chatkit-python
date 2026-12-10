# Verify and publish a release

## Prepare the candidate locally

Review [new upstream changes](upstream.md#review-new-upstream-changes).
Bump the fork suffix in `pyproject.toml`, run `uv lock`, and add a changelog
section in [the changelog](../release.md) for the exact version. For a breaking
release, link from that section to the app's migration guide. The release tool
uses the section to generate the GitHub release notes and pins its local links
to the verified commit.

1. Run `make check` for formatting, lint, type checks, tests, and docs.
2. Run `make candidate-check` to exercise a wheel built from the working
   tree on Python 3.14 and 3.15.
3. Install Chromium with `make browser-install` and commit the candidate.
   Run `make release-check` to build from that commit and exercise the official
   ChatKit browser. Set `RELEASE_OUTPUT_DIR` to a new directory to keep the
   local wheel, manifest, and notes.

Python 3.14 is the library minimum. Hosted CI and release verification ask
`actions/setup-python` for the latest available patch in each tested Python
series and tell `uv` to use those interpreters. For a local rehearsal, check
the Python versions printed in the wheel verification table. They reflect
the interpreters `uv` found on your machine.

When changing the Agents SDK range, test the supported minimum and the newest
supported release. CI exercises the lockfile and the declared SDK minimums.
Use `make sdk-check AGENTS_VERSION=VERSION` for the integration tests or add
`FULL=1` for the complete suite.

## Verify the merged commit

Open a PR to `main`, wait for CI, and merge it. When CI passes on the
resulting commit on `main`, run **Verify Turnspan release** using its full
40-character SHA in place of `COMMIT_SHA`.

```sh
gh workflow run turnspan-release.yml --repo michaelgiraldo/chatkit-python \
  --ref main -f sha=COMMIT_SHA
```

The workflow builds one wheel from the verified commit and tests it on both
Python versions. Checks include imports, app routes, attachments, browser
tools, saved approvals, and restart and retry in the official browser. If the
release tag already points to a different commit, bump the version first.

## Publish the verified wheel

After verification passes, use its GitHub Actions run ID in place of
`RUN_ID`. Download the bundle into a fresh directory, then verify it against
the same SHA. The manifest records the source commit, passing CI run, wheel
digest, and SDK versions used by each Python consumer.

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

After publication, open a separate PR. Use the manifest's package version
(without the tag's leading `v`) in place of `PACKAGE_VERSION`.

```sh
make stable-install-write TURNSPAN_VERSION=PACKAGE_VERSION EXPECTED_SHA=COMMIT_SHA
make stable-install-check EXPECTED_SHA=COMMIT_SHA
```

Both commands check the public tag and wheel digest. Commit the updated
`stable-release.toml`. Run `make stable-docs` to build the public manual
into `build/stable-docs/` from the pinned commit. The manual generates its
install command from the stable record, while the README links to the
latest GitHub release.

Follow the generated quickstart and install command. Check that the server
reference matches the installed wheel and that the changelog links to the
right migration. After the stable-record PR merges and its Pages deploy
passes, confirm the public manual shows the same version and wheel hash.
