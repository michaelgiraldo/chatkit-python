# Pin an app to the fork

For releases with a wheel, use the wheel URL and SHA-256 from the release
notes. The release manifest identifies the source commit that produced the
wheel. For development checkouts and older releases, pin the full source
commit.

## Lock the fork as an app dependency

Choose a version from the [published releases](https://github.com/michaelgiraldo/chatkit-python/releases).
In your app's `pyproject.toml`, keep `openai-chatkit` in the
`dependencies` list. If you specify an exact version there, use the
version declared by the chosen release. Copy the wheel URL from its release
notes up to the `#sha256` fragment. The `tool.uv.sources` URL uses the address
without the fragment.

```toml
[tool.uv.sources]
openai-chatkit = { url = "VERIFIED_WHEEL_URL" }
```

For a development build or an older release without a wheel, use the full
SHA of the reviewed commit and its matching guides. Set the source URL to
that archive.

```toml
[tool.uv.sources]
openai-chatkit = { url = "https://github.com/michaelgiraldo/chatkit-python/archive/COMMIT_SHA.tar.gz" }
```

For the released Turnspan 14 wheel, add `agents`, `fastapi`, or `sqlite` to your dependency extras as needed. In the development
checkout, Agents SDK is a core dependency. Use `fastapi` for the HTTP adapter,
`sqlite` for the packaged store and `templates` for exported widget files.

Refresh the lock and install it with Python 3.14.

```sh
uv lock --python 3.14
uv sync --locked --python 3.14
```

The lockfile records the source URL and its SHA-256 hash. For a release
wheel, compare the wheel entry in `uv.lock` with the digest in the release
manifest before committing the lockfile. Commit both
`pyproject.toml` and `uv.lock` in the app repository. Use `uv sync --locked` in
your build so it installs the reviewed dependency graph.

## Upgrade from Turnspan 14

When testing the Turnspan 15 candidate, follow the [migration from Turnspan
14](../release.md#upgrading-from-turnspan-14) to port the Python imports,
construct the native agent server and rehearse the database cutover.

## Upgrade from Turnspan 13

Review the [published Turnspan 14 migration notes](https://github.com/michaelgiraldo/chatkit-python/blob/2da166e6c7d1390d88765b5fe3e9eab1d93977ea/docs/release.md#upgrading-from-turnspan-13)
for the new message preparation callback and approval IDs. Resolve
pending reviews on Turnspan 13 before switching to the new checkpoint
format. Change your app's wheel pin, allow Agents SDK 0.27, and regenerate
the lockfile before testing the upgrade.

## Upgrade from Turnspan 12

Review the [published Turnspan 13 migration notes](https://github.com/michaelgiraldo/chatkit-python/blob/b2dc632e7e5a4e741d52c9f885a8ba5431a3d2df/docs/release.md#upgrading-from-turnspan-12)
for breaking changes that affect your app. Update the version and wheel pin,
refresh the lockfile, and run your app's tests. Exercise your app's route
and store with the
[signed thread-list and stream-disconnect checks](prepare-your-app-for-production.md#check-thread-history-with-a-signed-visitor-session).

## Upgrade from Turnspan 11

Review the [published Turnspan 12 migration notes](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/release.md#upgrading-from-turnspan-11)
for the APIs your app uses. Try the upgrade against your existing lock,
then run [signed thread-list and stream-disconnect checks](prepare-your-app-for-production.md#check-thread-history-with-a-signed-visitor-session)
through your app's actual route and store factory.

## Try a local Turnspan candidate

Review the [changelog](../release.md) in the checkout you want to test. Run
these commands in your app directory to install its locked dependencies in
a temporary environment and replace Turnspan with the local checkout.

```sh
turnspan_checkout=/absolute/path/to/turnspan
candidate_env="$(mktemp -d)/venv"
UV_PROJECT_ENVIRONMENT="$candidate_env" uv sync --locked
uv pip install --python "$candidate_env/bin/python" --no-deps --reinstall --editable "$turnspan_checkout"
"$candidate_env/bin/python" -c 'import turnspan; print(turnspan.__file__)'
"$candidate_env/bin/python" -m pytest
```

Confirm the printed path points to your Turnspan checkout. Use the same
interpreter for your app's checks to keep the candidate override in use.
Run `uv pip check --python "$candidate_env/bin/python"` to inspect the candidate's
dependency requirements. An exact app pin to a released version may report
a mismatch because the temporary environment uses the candidate. Investigate
missing packages or incompatible runtime dependencies reported by the check.
The temporary environment tests the candidate with your existing dependency
graph. Before adopting a release, update the version and source pin, regenerate
the lockfile, and verify it with a fresh `uv sync --locked`.

## Verify the installed build

Use the Python interpreter that runs your app. Replace `EXPECTED_SOURCE_URL`
with the pinned archive or wheel URL before its hash fragment. The installed
metadata records the source URL. For a locked uv install, verify the wheel
digest against `uv.lock` and the manifest.

```sh
python - <<'PY'
import json
from importlib.metadata import distribution

expected = "EXPECTED_SOURCE_URL"
package = distribution("openai-chatkit")
metadata = package.read_text("direct_url.json")
if metadata is None:
    raise SystemExit("The installed package has no recorded direct source URL.")

installed = json.loads(metadata)["url"]
if installed != expected:
    raise SystemExit(f"Expected {expected}, found {installed}.")

print(f"openai-chatkit {package.version} installed from {installed}")
PY
```

## Verify what serves live traffic

1. Follow the live route or alias to each serving revision. Record the
   resolved artifact, such as the image digest.
2. Run the verification snippet with the app's Python interpreter inside
   that exact artifact. You can inspect a matching container image offline
   without starting the service. Compare the installed version and recorded
   source URL with the release you intended to deploy. If the package was
   installed from a wheel or an index, look for the source commit in the
   build provenance tied to the resolved artifact.
3. Record the revision, artifact digest, package version, and source commit
   together. A lockfile records the intended build input. An image tag can
   move. The resolved artifact and its installed metadata establish what is
   serving traffic.
4. Use a fresh visitor session to check that the deployed route can read from
   the app's store. [Signed thread-list check](prepare-your-app-for-production.md#check-thread-history-with-a-signed-visitor-session)

[uv URL dependencies](https://docs.astral.sh/uv/concepts/projects/dependencies/#url) ·
[Python direct URL metadata](https://packaging.python.org/en/latest/specifications/direct-url-data-structure/)
