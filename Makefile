.PHONY: sync install format format-check lint pyright test dependency-check sdk-check sdk-min-check build wheel-check demo docs-check preview-docs candidate-docs stable-docs rehearse-release serve-docs check candidate-check api-check prepare-release release-readiness release-check browser-install browser-check

# Pass the version explicitly because uv --no-config skips .python-version.
TURNSPAN_PYTHON ?= $(shell cat .python-version)
UV_ENV := env -i PATH="$(PATH)" HOME="$(HOME)" UV_PYTHON="$(TURNSPAN_PYTHON)" \
	$(if $(UV_CACHE_DIR),UV_CACHE_DIR="$(UV_CACHE_DIR)") \
	$(if $(UV_PYTHON_PREFERENCE),UV_PYTHON_PREFERENCE="$(UV_PYTHON_PREFERENCE)")
UV := $(UV_ENV) uv --no-config
# Pass only the metadata file path through the clean environment.
RELEASE_UV := $(UV_ENV) TURNSPAN_RELEASE_METADATA="$$TURNSPAN_RELEASE_METADATA" uv --no-config
UV_LOCK_ARGS := --locked --default-index https://pypi.org/simple
UV_RUN := $(UV) run $(UV_LOCK_ARGS) --all-extras
DOCS_RUN := $(UV) run $(UV_LOCK_ARGS) --isolated --only-group docs
DEMO_PORT ?= 8000

sync:
	$(UV) sync $(UV_LOCK_ARGS) --all-extras --all-packages --group dev

install: sync

format:
	$(UV_RUN) ruff format
	$(UV_RUN) ruff check --fix

format-check:
	$(UV_RUN) ruff format --check

lint:
	$(UV_RUN) ruff check

pyright:
	$(UV_RUN) pyright

test:
	$(UV_RUN) pytest $(TESTS)

dependency-check:
	$(UV) run $(UV_LOCK_ARGS) --isolated --only-dev python scripts/check-sdk.py --check-floors
	$(UV) lock --upgrade --dry-run --refresh --default-index https://pypi.org/simple
	$(UV) tree $(UV_LOCK_ARGS) --universal --all-groups --outdated --depth 1
	$(UV) audit $(UV_LOCK_ARGS)

sdk-check:
	$(UV) run --no-project --isolated python scripts/check-sdk.py --candidate \
		"$$OPENAI_VERSION" "$$AGENTS_VERSION" "$$AGENTS_REVISION" $(if $(filter 1,$(FULL)),--full)

sdk-min-check:
	$(UV) run $(UV_LOCK_ARGS) --isolated --only-dev python scripts/check-sdk.py --minimum

build:
	$(UV) build --default-index https://pypi.org/simple

wheel-check:
	$(UV) run --no-project --isolated python scripts/check-release.py --working-tree --imports-only

demo:
	$(UV) run $(UV_LOCK_ARGS) --isolated --no-dev --group demo --extra fastapi --extra sqlite uvicorn docs.examples.quickstart:app --host 127.0.0.1 --port $(DEMO_PORT)

browser-install:
	$(UV) run $(UV_LOCK_ARGS) --isolated --no-dev --group browser playwright install chromium

browser-check:
	$(UV) run --no-project --isolated python scripts/check-release.py --working-tree --browser

docs-check:
	$(DOCS_RUN) zensical build --clean --strict
	$(UV) run --no-project --isolated python scripts/check-docs-links.py --site site

preview-docs:
	$(UV) run --no-project --isolated python scripts/build-stable-docs.py --preview
	$(UV) run --no-project --isolated python scripts/check-docs-links.py --site build/preview-docs

candidate-docs:
	$(UV) run --no-project --isolated python scripts/build-stable-docs.py --bundle "$$RELEASE_BUNDLE" --expected-sha "$(shell git rev-parse HEAD)"
	$(UV) run --no-project --isolated python scripts/check-docs-links.py --site build/candidate/stable-docs --stable

stable-docs:
	$(RELEASE_UV) run --no-project --isolated python scripts/build-stable-docs.py --expected-sha "$$EXPECTED_SHA"
	$(UV) run --no-project --isolated python scripts/check-docs-links.py --site build/stable-docs --stable

serve-docs:
	$(DOCS_RUN) zensical serve

check: format-check lint pyright test docs-check

prepare-release:
	$(UV) run --no-project --isolated python -m scripts.prepare_release --version "$$TURNSPAN_VERSION"

release-readiness:
	$(RELEASE_UV) run --no-project --isolated python -m scripts.prepare_release --check $(if $(filter 1,$(IF_AHEAD)),--if-ahead)

api-check:
	$(UV) run --no-project --isolated python -m scripts.release_api

candidate-check:
	$(UV) run --no-project --isolated python scripts/check-release.py --working-tree

release-check:
	$(UV) run --no-project --isolated python scripts/check-release.py --sha "$(shell git rev-parse HEAD)" --browser $(if $(RELEASE_OUTPUT_DIR),--output-dir "$(RELEASE_OUTPUT_DIR)")

rehearse-release: stable-docs
	$(RELEASE_UV) run --no-project --isolated python -m scripts.verify_public --expected-sha "$$EXPECTED_SHA" $(if $(RELEASE_BUNDLE),--bundle "$(RELEASE_BUNDLE)")
