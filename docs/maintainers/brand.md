# Turnspan name and artwork

Use **Turnspan** in prose, `turnspan` for Python imports and
`openai-chatkit` for the distribution. Write the release number separately,
as in **Turnspan 16**. Describe the project as an independently maintained
fork of [OpenAI’s ChatKit Python SDK](https://github.com/openai/chatkit-python).

## Choose an asset

- **GitHub and browser tabs.** Use the [square icon](../assets/brand/favicon.svg).
  The white T stays visible in both GitHub themes. Its wider diagonal gap keeps
  the two strokes separate at 16 pixels. In the README, use a 24 × 24 pixel
  icon to match the height of the capital T in GitHub’s 32 pixel heading.
  Keep the name as selectable text and use `alt=""` for the adjacent icon.
- **Manual and demo.** Use the [split T](../assets/brand/symbol.svg) beside
  the heading. Use cobalt (`#163EEE`) on light backgrounds. On ink (`#10192E`),
  use white in the manual header or pale blue (`#94B0FF`) in the demo.
- **Artwork.** Use the [wordmark](../assets/brand/wordmark.svg) for the name
  alone or the [lockup](../assets/brand/lockup.svg) for the symbol and name
  together. Both use dark lettering and need a light background. Scale each
  as a unit to preserve the spacing between letter pairs.

The SVGs are editable and use the project's Apache 2.0 license. Keep the
[license](https://github.com/michaelgiraldo/chatkit-python/blob/main/LICENSE)
and [attribution](https://github.com/michaelgiraldo/chatkit-python/blob/main/NOTICE)
with redistributions.
Describe the project's origins without implying endorsement by OpenAI.

## Update the artwork

Keep README artwork outside the shared `intro` markers. The public manual
uses that text with assets from the verified release. [Preview the release
manual](releasing.md#preview-the-release-manual) after committing changes.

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

The social card pairs a white wordmark with one oversized split T. Edit
the caption and placement in `scripts/build-brand.py`. The 48 pixel caption
scales to 12 pixels when the card is 320 pixels wide.

Review the exported PNG at 600, 320 and 160 pixels wide. Check the caption
at 320 pixels and the name at 160. Check that the caption clears the large
T, since the available fonts vary by system. Upload the PNG in GitHub’s
social preview settings when publishing a new card. Committing the SVG
alone leaves the shared image unchanged.
