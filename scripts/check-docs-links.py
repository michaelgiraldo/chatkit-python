"""Check links in the rendered manual and in pages readers open on GitHub."""

import argparse
import re
import subprocess
import sys
import tomllib
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]


class Page(HTMLParser):
    def __init__(self, path: Path):
        super().__init__()
        self.anchors: set[str] = set()
        self.links: set[str] = set()
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if not value:
                continue
            if name == "id" or (tag == "a" and name == "name"):
                self.anchors.add(value)
            if tag == "a" and name == "href":
                self.links.add(value)


@cache
def markdown(path: Path) -> str:
    # Exclude fenced samples from GitHub's headings and link destinations.
    content = path.read_text(encoding="utf-8")
    return re.sub(
        r"^(`{3,}|~{3,})[^\n]*\n.*?^\1[ \t]*$", "", content, flags=re.M | re.S
    )


def markdown_links(content: str) -> list[str]:
    inline = re.findall(r"\]\(\s*<?([^\s)>]+)", content)
    references = re.findall(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)", content, re.M)
    return inline + references


@cache
def markdown_anchors(path: Path) -> set[str]:
    headings = re.findall(r"^#{1,6}[ \t]+(.+?)\s*$", markdown(path), re.M)
    anchors: set[str] = set()
    for heading in headings:
        title = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", heading)
        slug = re.sub(r"[^\w -]", "", title.lower()).strip().replace(" ", "-")
        anchor = slug
        suffix = 0
        while anchor in anchors:
            suffix += 1
            anchor = f"{slug}-{suffix}"
        anchors.add(anchor)
    return anchors


def check_links(site: Path, *, stable: bool) -> list[str]:
    with (ROOT / "zensical.toml").open("rb") as config:
        site_url = tomllib.load(config)["project"]["site_url"].rstrip("/") + "/"
    site_root = urlsplit(site_url)
    pages = {path: Page(path) for path in site.rglob("*.html")}
    if site / "index.html" not in pages:
        return [f"No rendered index.html in {site}."]
    errors: set[str] = set()
    if stable:
        with (ROOT / "stable-release.toml").open("rb") as manifest:
            record = tomllib.load(manifest)
        number = record["version"].rsplit(".", 1)[1]
        index = site / "index.html"
        if f"turnspan-{number}-for-chatkit" not in pages[index].anchors:
            errors.add(
                f"index.html: missing the public Turnspan {number} manual heading."
            )
        if f"#sha256={record['sha256']}" not in index.read_text(encoding="utf-8"):
            errors.add(
                "index.html: install command does not pin the published wheel digest."
            )

    def check_site_link(source: str, base: str, href: str) -> None:
        url = urlsplit(urljoin(base, href))
        if url.netloc != site_root.netloc or url.scheme not in {"https", "http"}:
            return
        if url.path == site_root.path.rstrip("/"):
            target = site / "index.html"
        elif url.path.startswith(site_root.path):
            target = site / unquote(url.path.removeprefix(site_root.path))
        else:
            errors.add(f"{source}: {href} leaves the project Pages path.")
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            errors.add(f"{source}: {href} has no rendered file.")
        elif (
            target in pages
            and url.fragment
            and unquote(url.fragment) not in pages[target].anchors
        ):
            errors.add(f"{source}: {href} has no rendered anchor.")

    for path, page in pages.items():
        source = path.relative_to(site).as_posix()
        for href in page.links:
            if stable or not urlsplit(href).netloc:
                check_site_link(source, site_url + source, href)

    tracked: set[Path] | None = None
    if (ROOT / ".git").exists():
        files = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        tracked = {ROOT / name for name in files.decode().split("\0") if name}
    # A release source archive already contains only the distributed source.
    pending = [
        ROOT / "README.md",
        ROOT / "CONTRIBUTING.md",
        *sorted((ROOT / "docs/migrations").glob("*.md")),
    ]
    checked: set[Path] = set()
    while pending:
        path = pending.pop()
        if path in checked:
            continue
        checked.add(path)
        source = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            errors.add(f"{source}: missing GitHub entry page.")
            continue
        for href in markdown_links(markdown(path)):
            url = urlsplit(href)
            if url.scheme or url.netloc:
                if stable:
                    check_site_link(source, site_url, href)
                continue
            base = ROOT if url.path.startswith("/") else path.parent
            target = (
                (base / unquote(url.path.lstrip("/"))).resolve() if url.path else path
            )
            if (
                target.is_relative_to(ROOT)
                and target.is_dir()
                and (tracked is None or any(p.is_relative_to(target) for p in tracked))
            ):
                continue
            if (
                not target.is_relative_to(ROOT)
                or not target.is_file()
                or (tracked is not None and target not in tracked)
            ):
                errors.add(f"{source}: {href} has no checked-in file on GitHub.")
            elif (
                target.suffix == ".md"
                and url.fragment
                and unquote(url.fragment) not in markdown_anchors(target)
            ):
                errors.add(f"{source}: {href} has no Markdown heading on GitHub.")
            elif target.is_relative_to(ROOT / "docs/api") and target.suffix == ".md":
                # GitHub cannot resolve the generated module pages linked by a source API index.
                pending.append(target)
    if not errors:
        print(
            f"Checked {len(pages)} rendered pages and {len(checked)} GitHub entry pages."
        )
    return sorted(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=ROOT / "site")
    parser.add_argument(
        "--stable",
        action="store_true",
        help="Also resolve public Pages URLs against this stable build.",
    )
    args = parser.parse_args()
    problems = check_links(args.site.resolve(), stable=args.stable)
    if problems:
        sys.exit("\n".join(problems))
