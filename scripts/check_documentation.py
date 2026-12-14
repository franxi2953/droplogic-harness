#!/usr/bin/env python3
"""Check the public Markdown inventory and optionally build/audit the MkDocs site."""
from __future__ import annotations

import argparse
from collections import Counter
from html.parser import HTMLParser
import json
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
from urllib.parse import unquote, urljoin, urlsplit

import yaml  # Already required by MkDocs; no separate tooling dependency.


class UniqueLoader(yaml.SafeLoader):
    """Reject duplicate mapping keys instead of silently dropping navigation."""


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ValueError(f"duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def public_files(root):
    """Include tracked and new nonignored files; never traverse private ignored data."""
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root, check=True, capture_output=True,
    )
    return {p for p in result.stdout.decode("utf-8").split("\0") if p}


def markdown_file(path):
    return PurePosixPath(path).suffix.lower() in {".md", ".markdown"}


def check_sources(root):
    root = Path(root).resolve()
    config = yaml.load((root / "mkdocs.yml").read_text(encoding="utf-8"), Loader=UniqueLoader)
    registry = json.loads((root / "scripts/documentation-sources.json").read_text(encoding="utf-8"))
    if registry.get("version") != 1:
        raise ValueError("unsupported documentation registry version")
    public = public_files(root)
    docs = {p[5:] for p in public if p.startswith("docs/") and markdown_file(p)}
    def configured(patterns):
        if isinstance(patterns, str):
            patterns = patterns.splitlines()
        return {p for p in docs if any(fnmatch(p, pattern.strip()) or p.startswith(pattern.strip().rstrip("/") + "/")
                                     for pattern in (patterns or []) if pattern.strip())}
    excluded = configured(config.get("exclude_docs"))
    hidden = configured(config.get("not_in_nav"))
    external = {p for p in public if not p.startswith("docs/") and markdown_file(p)}
    errors, entries = [], []

    def walk(items, category=None):
        if not isinstance(items, list):
            errors.append("nav must contain lists of single-key mappings")
            return
        for item in items:
            if not isinstance(item, dict) or len(item) != 1:
                errors.append(f"invalid nav item: {item!r}")
                continue
            label, value = next(iter(item.items()))
            if isinstance(value, list):
                folder = category or registry.get("category_folders", {}).get(label, re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-"))
                walk(value, folder)
            elif isinstance(value, str):
                entries.append(value)
                if value in excluded:
                    errors.append(f"excluded source in nav: {value}")
                if value == "index.md":
                    if category is not None or label != "Home":
                        errors.append("index.md must be the top-level Home page")
                elif category is None or PurePosixPath(value).parent.as_posix() != category:
                    errors.append(f"category mismatch: {label}: {value} (expected {category}/)")
                if value not in docs or not (root / "docs" / value).is_file():
                    errors.append(f"nav file missing or not public Markdown: {value}")
            else:
                errors.append(f"invalid nav value: {label}")

    walk(config.get("nav"))
    counts = Counter(entries)
    for path, count in counts.items():
        if count != 1:
            errors.append(f"duplicate nav entry: {path} ({count})")
    for path in sorted(docs - counts.keys() - excluded - hidden):
        errors.append(f"orphan Markdown: docs/{path}")
    if counts["index.md"] != 1:
        errors.append("Home must occur exactly once")
    for path in sorted(docs):
        if not (root / "docs" / path).is_file():
            errors.append(f"source missing: docs/{path}")

    allowed = registry["external_markdown"]
    for path in sorted(external - allowed.keys()):
        errors.append(f"unclassified external Markdown: {path}")
    for path, rule in allowed.items():
        if path not in external or not (root / path).is_file():
            errors.append(f"stale external classification: {path}")
            continue
        if not rule.get("reason") or rule.get("kind") not in {"entrypoint", "runtime", "legal", "reference"}:
            errors.append(f"invalid external classification: {path}")
            continue
        content = (root / path).read_text(encoding="utf-8")
        if rule["kind"] == "entrypoint":
            target = rule.get("target", "")
            if not target.startswith("docs/") or target[5:] not in docs:
                errors.append(f"entrypoint target is not canonical: {path}: {target}")
            limit = rule.get("max_lines", 0)
            if not 0 < limit <= 200 or len(content.splitlines()) > limit:
                errors.append(f"entrypoint is not brief: {path}")
            links = re.findall(r"\]\(([^\s)]+)", content)
            resolved = {posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(urlsplit(link).path))) for link in links if not urlsplit(link).scheme}
            if target not in resolved:
                errors.append(f"entrypoint lacks canonical link: {path}")
        elif rule.get("evidence") not in public:
            errors.append(f"classification evidence missing: {path}")

    # Own-repository blob links may reference operational sources, but must exist.
    repo_prefix = "https://github.com/franxi2953/droplogic-harness/blob/main/"
    for path in sorted({"docs/" + p for p in docs} | external):
        if not (root / path).is_file():
            continue
        for target in re.findall(re.escape(repo_prefix) + r"([^\s)#>]+)", (root / path).read_text(encoding="utf-8")):
            if unquote(target) not in public:
                errors.append(f"repository link missing: {path}: {target}")
    return {"canonical_pages": len(docs), "nav_entries": len(entries),
            "external_markdown": len(external), "external_kinds": dict(Counter(r["kind"] for r in allowed.values()))}, errors, config


class References(HTMLParser):
    def __init__(self, content):
        super().__init__(convert_charrefs=True)
        self.ids, self.links = set(), []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "a" and attrs.get("name"):
            self.ids.add(attrs["name"])
        for attr in ("href", "src", "poster", "data"):
            if attrs.get(attr) and (attr != "data" or tag == "object"):
                self.links.append((tag, attrs[attr]))
        if attrs.get("srcset"):
            self.links.extend((tag, part.strip().split()[0]) for part in attrs["srcset"].split(",") if part.strip())


def audit_site(site, site_url):
    site = Path(site).resolve()
    if not (site / "index.html").is_file():
        raise ValueError(f"site has no index.html: {site}")
    origin = urlsplit(site_url)
    prefix = origin.path.rstrip("/") + "/"
    errors, references, iframes = [], 0, 0
    parsed = {}

    def document(path):
        if path not in parsed:
            parsed[path] = References(path.read_text(encoding="utf-8"))
        return parsed[path]

    sources = sorted(site.rglob("*.html")) + sorted(site.rglob("*.css"))
    for source in sources:
        relative = source.relative_to(site).as_posix()
        base = urljoin(site_url.rstrip("/") + "/", relative)
        if source.suffix == ".html":
            links = document(source).links
        else:
            links = [("css", a or b or c) for a, b, c in re.findall(r'''url\(\s*(?:"([^"]*)"|'([^']*)'|([^\s)]*))\s*\)''', source.read_text(encoding="utf-8"))]
        for tag, link in links:
            if urlsplit(link).scheme in {"data", "mailto", "tel", "javascript"}:
                continue
            resolved = urlsplit(urljoin(base, link))
            if resolved.netloc != origin.netloc or resolved.scheme not in {"http", "https"}:
                continue  # No external HTTP requests: deterministic offline audit.
            references += 1
            if tag == "iframe":
                iframes += 1
            path = unquote(resolved.path)
            if not path.startswith(prefix):
                errors.append(f"escapes Pages prefix: {relative}: {link}")
                continue
            target = (site / path[len(prefix):]).resolve()
            if not target.is_relative_to(site):
                errors.append(f"escapes site: {relative}: {link}")
                continue
            if target.is_dir():
                target /= "index.html"
            if not target.is_file():
                errors.append(f"broken link/asset: {relative}: {link}")
            elif resolved.fragment and target.suffix.lower() in {".html", ".svg"}:
                if unquote(resolved.fragment) not in document(target).ids:
                    errors.append(f"missing anchor: {relative}: {link}")
    return {"html_pages": sum(p.suffix == ".html" for p in sources),
            "local_references": references, "iframes": iframes, "pages_prefix": prefix}, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--site-dir", type=Path, help="Audit an existing site, or output directory with --build")
    parser.add_argument("--build", action="store_true", help="Run mkdocs build --strict before auditing")
    args = parser.parse_args()
    if args.build and args.site_dir is None:
        parser.error("--build requires --site-dir")
    try:
        summary, errors, config = check_sources(args.root)
        print(json.dumps({"sources": summary}, sort_keys=True), flush=True)
        if errors:
            raise ValueError("\n".join(errors))
        if args.build:
            subprocess.run([sys.executable, "-m", "mkdocs", "build", "--strict", "--config-file",
                            str(args.root.resolve() / "mkdocs.yml"), "--site-dir", str(args.site_dir.resolve())], check=True)
        if args.site_dir:
            summary, errors = audit_site(args.site_dir, config["site_url"])
            print(json.dumps({"site": summary}, sort_keys=True))
            if errors:
                raise ValueError("\n".join(errors))
    except (ValueError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        print(f"Documentation check failed:\n{exc}", file=sys.stderr)
        return 1
    print("Documentation checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
