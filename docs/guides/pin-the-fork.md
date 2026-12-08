# Pin an app to the fork

Pin a full GitHub commit SHA to install the same tested Turnspan code whenever
you build your app. The installed package's source URL identifies the commit.

## Lock the fork as an app dependency

Choose a version from the [published releases](https://github.com/michaelgiraldo/chatkit-python/releases)
and copy the full source commit SHA shown in its release notes. For a
development build, use the full SHA of the reviewed commit and its matching
guides. In your app's `pyproject.toml`, keep `openai-chatkit` in
the `dependencies` list. If you specify an exact version there, use the
version declared by the chosen commit. Add this uv source, replacing
`COMMIT_SHA` with the full SHA.

```toml
[tool.uv.sources]
openai-chatkit = { url = "https://github.com/michaelgiraldo/chatkit-python/archive/COMMIT_SHA.tar.gz" }
```

Choose extras for the pinned version. On the maintained branch, add `agents`
for `chatkit.agents`, `fastapi` for the FastAPI adapter, and `templates` for
loading exported `.widget` files. For example, use `openai-chatkit[agents,fastapi]`
for an Agents integration served by FastAPI.

Refresh the lock and install it with Python 3.14.

```sh
uv lock --python 3.14
uv sync --locked --python 3.14
```

The lockfile records the archive URL and its SHA-256 hash. Commit both
`pyproject.toml` and `uv.lock` in the app repository. Use `uv sync --locked` in
your build so it installs the reviewed dependency graph.

## Upgrade from Turnspan 11

Review the [published Turnspan 12 migration notes](https://github.com/michaelgiraldo/chatkit-python/blob/0fa1d4181b1ade8a07420e6b4516f9179fb7abfc/docs/release.md#upgrading-from-turnspan-11)
for the APIs your app uses. Try the upgrade against your existing lock,
then run [signed thread-list and stream-disconnect checks](prepare-your-app-for-production.md#check-thread-history-with-a-signed-visitor-session)
through your app's actual route and store factory.

## Try a local Turnspan candidate

Run this in your app directory. It installs the app's locked dependencies
into a temporary environment and replaces only Turnspan with a local checkout.

```sh
turnspan_checkout=/absolute/path/to/turnspan
candidate_env="$(mktemp -d)/venv"
UV_PROJECT_ENVIRONMENT="$candidate_env" uv sync --locked
uv pip install --python "$candidate_env/bin/python" --no-deps --reinstall --editable "$turnspan_checkout"
"$candidate_env/bin/python" -c 'import chatkit; print(chatkit.__file__)'
"$candidate_env/bin/python" -m pytest
```

Confirm the printed path points to your Turnspan checkout. Use the same
interpreter for your app's checks to keep the candidate override in use.
Run `uv pip check --python "$candidate_env/bin/python"` to inspect the candidate's
dependency requirements. An exact app pin to Turnspan 11 may report a mismatch
because you deliberately installed a different Turnspan version. Investigate
missing packages or incompatible runtime dependencies reported by the check.
The temporary environment tests the candidate with your existing dependency
graph. Before adopting a release, update the version and source pin, regenerate
the lockfile, and verify it with a fresh `uv sync --locked`.

## Verify the installed build

Replace `COMMIT_SHA` with the SHA you pinned. Use the Python interpreter that
runs your app. If the app uses a virtual environment, activate it first or
replace `python` with the full path to that environment's interpreter.

```sh
python - <<'PY'
import json
from importlib.metadata import distribution

commit = "COMMIT_SHA"
expected = f"https://github.com/michaelgiraldo/chatkit-python/archive/{commit}.tar.gz"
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
