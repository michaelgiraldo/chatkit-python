# Turnspan name and artwork

Use **Turnspan** in prose, `turnspan` for Python imports and
`openai-chatkit` for the distribution. Write the release number separately,
as in **Turnspan 16**. Describe the project as an independently maintained
fork of [OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).

## Choose an asset

| File | Use |
| --- | --- |
| [Symbol](../assets/brand/symbol.svg) | Place the split T beside a live heading. Leave the image alt text empty when the heading already names Turnspan. |
| [Wordmark](../assets/brand/wordmark.svg) | Use the name alone when space is limited. |
| [Lockup](../assets/brand/lockup.svg) | Use the symbol and wordmark together on a light background. Keep the original proportions and spacing. |
| [Favicon](../assets/brand/favicon.svg) | Use the square icon for browser tabs. Its wider gap stays visible at 16 pixels. |

The SVGs are editable and use the project's Apache 2.0 license. Keep the
[license](https://github.com/michaelgiraldo/chatkit-python/blob/main/LICENSE)
and [attribution](https://github.com/michaelgiraldo/chatkit-python/blob/main/NOTICE)
with redistributions.
Describe the project's origins without implying endorsement by OpenAI.

## Update the artwork

Use cobalt (`#163EEE`) on light backgrounds and pale blue (`#94B0FF`) on
ink (`#10192E`). Keep headings, instructions and code selectable. Put any
README artwork outside the shared `intro` markers. The public manual uses
that text with assets from the verified release.

Edit the symbol and wordmark in their own SVG files. The
[demo](https://github.com/michaelgiraldo/chatkit-python/blob/main/docs/examples/quickstart.html)
embeds its icon and symbol so it runs without a separate asset server.
Check both demo modes if you change the mark.

Run these commands from the repository root with Python and librsvg installed.
The script embeds the shapes in the lockup and [social preview](../assets/brand/social-preview.svg)
so GitHub can display each SVG on its own. Commit both generated SVGs with
any changes to their sources.

```sh
python scripts/build-brand.py
mkdir -p build
rsvg-convert -w 1280 -h 640 docs/assets/brand/social-preview.svg -o build/turnspan-social.png
```

Review the exported PNG at thumbnail size before uploading it in the
repository's social preview settings.
