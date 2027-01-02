<a id="pin-an-app-to-the-fork"></a>

# Install Turnspan in an app

From 20.0.0 onward the distribution and Python import are both `turnspan`.
Install from GitHub. A bare name does not identify a verified wheel.
[Moving from the old distribution?](../migrations/19-to-20.md)
Use the verified wheel URL and SHA-256 from the release notes.
The release manifest identifies the source commit that produced the wheel.
For development checkouts, pin the full source commit.

Turnspan 23 requires Git access to GitHub to install the pinned Agents SDK,
even when installing Turnspan from a wheel. [Verify the installed SDK revision](../migrations/22-to-23.md#verify-the-sdk-source).
The published SDK wheel with the same version lacks the required changes.

## Choose install extras

The brackets in `turnspan[fastapi,sqlite]` list optional dependencies
that Python installs alongside Turnspan. Each extra supplies a different
part of the app.

| Extra | Choose it when |
| --- | --- |
| `fastapi` | Your web app uses FastAPI and you want Turnspan’s adapter to handle ChatKit requests and stream replies. With another web framework, wire the [ChatKit protocol into your own route](http-delivery.md#own-custom-http-delivery). |
| `sqlite` | You want the included store to save conversations in a local SQLite file. If your app owns storage, use the [custom-store guide](custom-store.md). |
| `opentelemetry` | You want to [add Turnspan events to your app's recording span](../api/turnspan/observability.md#attach-events-to-an-existing-span). Plain text and JSON logging work with the base package. |
| `templates` | You load exported `.widget` files and fill in their layout with your app’s data. You can also [build cards and forms directly in Python](build-interactive-responses-with-widgets.md#build-widgets-in-python) using the base package. |

Choose `turnspan[fastapi,sqlite]` for a FastAPI app with a local
conversation database. The base package includes the OpenAI Agents SDK and
OpenAI Python SDK. Add `templates` within the same brackets to load widget
templates.

<a id="lock-the-fork-as-an-app-dependency"></a>

## Pin Turnspan as a dependency

Before changing an existing app’s pin, follow the [upgrade guide for Turnspan 23](../migrations/22-to-23.md).
Finish outstanding local function approvals on the original workers and
back up SQLite before opening the database with Turnspan 23. For earlier
upgrades, start with the [changelog](../release.md).

Choose a [published release](https://github.com/michaelgiraldo/chatkit-python/releases)
from 20.0.0 onward. For Turnspan 19 or earlier, use that release’s own
install command and package name.
In your app's `pyproject.toml`, keep `turnspan` in the
`dependencies` list. If you specify an exact version there, use the
version declared by the chosen release. Copy the wheel URL from its release
notes up to the `#sha256` fragment. The `tool.uv.sources` URL uses the address
without the fragment.

```toml
[tool.uv.sources]
turnspan = { url = "VERIFIED_WHEEL_URL" }
```

For a development build, use the full
SHA of the reviewed commit and its matching guides. Set the source URL to
that archive.

```toml
[tool.uv.sources]
turnspan = { url = "https://github.com/michaelgiraldo/chatkit-python/archive/COMMIT_SHA.tar.gz" }
```

Refresh the lock and install it with the Python version your app runs.
These commands use 3.14. Use 3.15 for an app on that version.

```sh
uv lock --python 3.14
uv sync --locked --python 3.14
```

The lockfile records the source URL and its SHA-256 hash. For a release
wheel, compare the wheel entry in `uv.lock` with the digest in the release
manifest before committing the lockfile. Commit both
`pyproject.toml` and `uv.lock` in the app repository. Use `uv sync --locked` in
your build so it installs the reviewed dependency graph.

## Try a local Turnspan candidate

Review the [changelog](../release.md) in the checkout you want to test. Run
these commands in your app directory to install its locked dependencies in
a temporary environment, then install the checkout and its requirements.
Point the tests at a disposable database. A separate Python environment
can still open and upgrade an existing SQLite file.

Match the extras in the editable install to your app. The example uses
`[fastapi,sqlite]`. Omit the brackets for the core server. Installing only
the core package can leave an app's optional dependencies below the
candidate's minimum versions.

```sh
turnspan_checkout=/absolute/path/to/turnspan
candidate_env="$(mktemp -d)/venv"
UV_PROJECT_ENVIRONMENT="$candidate_env" uv sync --locked
# Remove the old Turnspan distribution before overlaying the candidate.
uv pip uninstall --python "$candidate_env/bin/python" openai-chatkit
uv pip install --python "$candidate_env/bin/python" \
  --reinstall-package turnspan --editable "${turnspan_checkout}[fastapi,sqlite]"
"$candidate_env/bin/python" -c 'import turnspan; print(turnspan.__file__)'
"$candidate_env/bin/python" -m pytest
```

Confirm the printed path points to your Turnspan checkout. Use the same
interpreter for your app's checks to keep the candidate override in use.
Run `uv pip check --python "$candidate_env/bin/python"` to inspect the candidate's
dependency requirements. An exact app pin to a released version may report
a mismatch because the temporary environment uses the candidate. Investigate
missing packages or incompatible runtime dependencies reported by the check.

When the candidate pins the Agents SDK to Git, compare the installed
revision with the full SHA in the candidate’s `pyproject.toml`. Different
commits can report the same package version.

```sh
"$candidate_env/bin/python" -c 'from importlib.metadata import distribution
source = distribution("openai-agents").origin
print(source.vcs_info.commit_id if source and hasattr(source, "vcs_info") else "No Git revision")'
```

The [Turnspan 23 verification example](../migrations/22-to-23.md#verify-the-sdk-source)
uses the SHA for that published wheel. Before adopting a new release,
update the version and source pin, regenerate the lockfile, and run
`uv sync --locked` again.

## Verify the installed build

For a direct GitHub install, use the Python interpreter that runs your app.
Replace `EXPECTED_VERSION` with the full version, such as `23.0.0`.
Replace `EXPECTED_SOURCE_URL` with the pinned HTTPS archive or wheel URL
before its hash fragment. Copy the URL exactly, preserving URL encoding.
This checks installed metadata. Verify the wheel digest separately
against `uv.lock` and the release manifest.

For a wheel installed from disk, verify the local file's SHA-256 against
the manifest before installation. Its recorded `file:` URL can differ from
the download URL, and installers can encode the same local path differently.
For example, `uv` can record a literal `+` where `Path.as_uri()` writes `%2B`.

```sh
python - <<'PY'
import json
from importlib.metadata import distribution

expected = "EXPECTED_SOURCE_URL"
package = distribution("turnspan")
if package.version != "EXPECTED_VERSION":
    raise SystemExit(f"Unexpected turnspan version {package.version}.")

metadata = package.read_text("direct_url.json")
if metadata is None:
    raise SystemExit("The installed package has no recorded direct source URL.")

installed = json.loads(metadata)["url"]
if installed != expected:
    raise SystemExit("The installed source URL differs from the expected URL.")

print(f"turnspan {package.version} matches the expected source URL.")
PY
```

## Verify what serves live traffic

1. Follow the live route or alias to each serving revision. Record the
   resolved artifact, such as the image digest.
2. For a direct GitHub install, run the verification snippet with the app's
   Python interpreter inside that exact artifact. You can inspect a matching
   container image offline without starting the service. For an index or
   locally copied wheel, the metadata may omit the original URL. Verify
   the digest and source commit against the build record for that artifact.
3. Record the revision, artifact digest, package version, and source commit
   together. A lockfile records the intended build input. An image tag can
   move. The resolved artifact and its installed metadata establish what is
   serving traffic.
4. Use a fresh visitor session to check that the deployed route can read from
   the app's store. [Signed thread-list check](prepare-your-app-for-production.md#check-thread-history-with-a-signed-visitor-session)

[uv URL dependencies](https://docs.astral.sh/uv/concepts/projects/dependencies/#url) ·
[Python direct URL metadata](https://packaging.python.org/en/latest/specifications/direct-url-data-structure/)
