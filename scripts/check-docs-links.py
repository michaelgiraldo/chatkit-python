"""Check links and assets in the rendered manual and pages readers open on GitHub."""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]


if not __package__:
    sys.path.insert(0, str(ROOT))
from scripts.release_core import GITHUB_REPO, install_command, label, major


class Page(HTMLParser):
    def __init__(self, content: str):
        super().__init__()
        self.anchors: set[str] = set()
        self.links: set[str] = set()
        self.assets: set[str] = set()
        self.code: list[str] = []
        self.in_code = False
        self.feed(content)
        self.close()

    def handle_data(self, data: str) -> None:
        if self.in_code:
            self.code.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "code":
            self.in_code = False
            self.code.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "code":
            self.in_code = True
        for name, value in attrs:
            if not value:
                continue
            if name == "id" or (tag == "a" and name == "name"):
                self.anchors.add(value)
            if tag == "a" and name == "href":
                self.links.add(value)
            if tag in {"img", "script"} and name == "src":
                self.assets.add(value)
            if tag == "link" and name == "href":
                rel = (dict(attrs).get("rel") or "").lower().split()
                if {"icon", "apple-touch-icon", "stylesheet"}.intersection(rel):
                    self.assets.add(value)


@cache
def markdown(path: Path) -> str:
    # Exclude fenced samples from GitHub's headings and link destinations.
    content = path.read_text(encoding="utf-8")
    prose = re.sub(
        r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?^[ \t]*\1[ \t]*$",
        "",
        content,
        flags=re.M | re.S,
    )
    return re.sub(r"<!--.*?-->", "", prose, flags=re.S)


def markdown_links(content: str) -> set[str]:
    # GitHub does not link text inside inline code spans.
    prose = re.sub(r"(`+)[^\n]*?\1", "", content)
    destination = r"(?:<([^<>\n]+)>|((?:[^\s()<>]+|\([^()\n]*\))+))"
    inline = re.findall(r"\]\(\s*" + destination, prose)
    references = re.findall(r"^ {0,3}\[(?!\^)[^\]\n]+\]:\s*" + destination, prose, re.M)
    autolinks = re.findall(r"<(https?://[^<>\s]+)>", prose)
    bare_urls = re.findall(r"(?<![\w<(/'\"])https?://[^\s<>'\"()\[\]{}]+", prose)
    page = Page(prose)
    return {angle or plain for angle, plain in inline + references}.union(
        autolinks, (url.rstrip(".,;:!?") for url in bare_urls), page.links, page.assets
    )


@cache
def markdown_anchors(path: Path) -> set[str]:
    content = markdown(path)
    headings = re.findall(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$", content, re.M)
    headings.extend(re.findall(r"^([^\n]+)\n(?:=+|-+) *$", content, re.M))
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
    return anchors | Page(content).anchors


def check_links(site: Path, *, stable: bool) -> list[str]:
    with (ROOT / "zensical.toml").open("rb") as config:
        site_url = tomllib.load(config)["project"]["site_url"].rstrip("/") + "/"
    site_root = urlsplit(site_url)
    pages = {
        path: Page(path.read_text(encoding="utf-8")) for path in site.rglob("*.html")
    }
    if site / "index.html" not in pages:
        return [f"No rendered index.html in {site}."]
    errors: set[str] = set()
    if stable:
        record = json.loads((site.parent / "stable-release.json").read_text())
        version = record["version"]
        number = label(version)
        series = major(version)
        home = pages[site / "index.html"]
        if f"turnspan-{number.replace('.', '')}-for-chatkit" not in home.anchors:
            errors.add(
                f"index.html: missing the public Turnspan {number} manual heading."
            )
        if f"migrations/{series - 1}-to-{series}/" not in home.links:
            errors.add("index.html: missing migration link.")
        if (
            install_command(version, record["sha256"])
            not in "".join(home.code).splitlines()
        ):
            errors.add(
                "index.html: install command does not pin the published wheel and digest."
            )
        demo = pages.get(site / "quickstart" / "index.html")
        clone = (
            f"git clone --branch v{version} --depth 1 {GITHUB_REPO}.git turnspan-demo"
        )
        if not demo or clone not in "".join(demo.code).splitlines():
            errors.add(
                "quickstart/index.html: demo checkout differs from the release tag."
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
        for href in page.assets:
            check_site_link(source, site_url + source, href)

    tracked: set[Path] | None = None
    if (ROOT / ".git").exists():
        files = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        tracked = {ROOT / name for name in files.decode().split("\0") if name}
    # In a source archive there is no index, so inspect the root and docs tree.
    sources = (
        sorted(path for path in tracked if path.suffix.lower() == ".md")
        if tracked is not None
        else sorted([*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")])
    )
    for path in sources:
        source = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            errors.add(f"{source}: missing tracked Markdown file.")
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
    if not errors:
        print(f"Checked {len(pages)} rendered pages and {len(sources)} Markdown files.")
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
