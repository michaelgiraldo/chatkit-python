# Turnspan name and artwork

Use **Turnspan** in prose, `turnspan` for Python imports and
`turnspan` for the distribution starting with **Turnspan 20.0.0**.
Older Turnspan wheels used the distribution name `openai-chatkit`.
Turnspan is an independently maintained fork of
[OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).

## Choose an asset

| Where | Artwork | Usage |
| --- | --- | --- |
| README | [The Fold](../assets/brand/turnspan.jpg) | Use the wide banner once. Keep the description and navigation in Markdown. |
| GitHub social preview | `build/turnspan-social.png` | Use the 1280 × 640 crop with the two-line description. A shared link can appear without the README. |
| Browser tabs | [Tab icon](../assets/brand/favicon.svg) | The wider diagonal gap keeps the white T legible at 16 pixels. |
| Manual overview | [Unlettered Fold](../assets/brand/fold.jpg) | Use it once behind the selectable title and introduction. Keep the text on the dark part of the paper. |
| Guides, reference and demo | [Split T](../assets/brand/symbol.svg) | Use cobalt (`#163EEE`) on light backgrounds. On ink (`#10192E`), use white in the manual or pale blue (`#94B0FF`) in the demo. |
| Name on a light background | [Wordmark](../assets/brand/wordmark.svg) or [symbol and name together](../assets/brand/lockup.svg) | Scale the whole SVG to preserve letter spacing. |

Keep artwork and navigation outside the README’s shared `intro` markers.
The public manual uses this introduction with the verified release’s own
theme and assets. The README also supplies the Python package description.
The name and purpose should still make sense with images disabled.

## Regenerate the artwork

From the repository root, use Python 3.14 or later with librsvg’s
`rsvg-convert` and ImageMagick 7’s `magick` on your path.
On Ubuntu 26.04, install `librsvg2-bin` and `imagemagick-7.q16`.
Both CI jobs check these tools before running the tests. Locally, pytest
skips the export test if either command is missing.

```sh
python scripts/build-brand.py
make test TESTS=tests/test_brand_assets.py
```

The script places the original SVG lettering over the unlettered,
AI-generated paper artwork in `docs/assets/brand/fold.jpg`. Edit the source
image, `wordmark.svg`, `symbol.svg` or the layout in `scripts/build-brand.py`.
Commit the changed sources and regenerated `turnspan.jpg` and `lockup.svg`.
Keep the exported social PNG in the ignored `build/` directory.

The [demo](https://github.com/michaelgiraldo/chatkit-python/blob/main/docs/examples/quickstart.html)
embeds the tab icon and symbol so it can run without a static file server.
If you change either mark, update the inline copies and check both demo modes.

## Check and publish

1. Inspect the README at desktop and phone widths in both GitHub themes.
   Verify the name and links with images off. After committing, [preview the
   release manual](releasing.md#preview-the-release-manual) and run
   `make stable-docs` to check the published introduction.
2. Review the social PNG at 600, 320 and 160 pixels wide. The caption uses
   Helvetica Neue Medium where available. Check fallback fonts for overlap.
   At 320 pixels, the 64-pixel type scales to 16 pixels. At 160 pixels,
   prioritize recognition of the name.
3. After merging, upload `build/turnspan-social.png` in the repository’s
   **Social preview** settings. Verify the shared image separately.
   A push alone leaves the existing card in place.

Keep the [license](https://github.com/michaelgiraldo/chatkit-python/blob/main/LICENSE)
and [attribution](https://github.com/michaelgiraldo/chatkit-python/blob/main/NOTICE)
with redistributions. Describe the project's origins without implying
endorsement by OpenAI.
