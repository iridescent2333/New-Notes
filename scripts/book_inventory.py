from __future__ import annotations

import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import posixpath
import re
import sys
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


METADATA_LIMIT = 16 * 1024 * 1024
TEXT_CHAR = re.compile(r"[A-Za-z0-9\u3400-\u9fff]")


class XHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.non_body = 0
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "script", "style"}:
            self.non_body += 1

    def handle_endtag(self, tag):
        if tag in {"head", "script", "style"}:
            self.non_body = max(0, self.non_body - 1)

    def handle_data(self, data):
        if not self.non_body:
            self.count += len(TEXT_CHAR.findall(data))


def read_member(archive, name):
    info = archive.getinfo(name)
    if info.file_size > METADATA_LIMIT:
        raise ValueError(f"EPUB member above {METADATA_LIMIT} bytes")
    return archive.read(info)


def member_name(parent, href):
    parts = urlsplit(href)
    if parts.scheme or parts.netloc:
        return None
    name = posixpath.normpath(posixpath.join(posixpath.dirname(parent), unquote(parts.path))) if parts.path else parent
    if name.startswith(("/", "../")) or name == "..":
        return None
    return name


def epub_toc(archive, package_path, manifest, spine):
    toc_id = spine.get("toc")
    ncx = manifest.get(toc_id)
    if ncx is None:
        ncx = next((item for item in manifest.values() if item.get("media-type") == "application/x-dtbncx+xml"), None)
    if ncx is not None:
        name = member_name(package_path, ncx.get("href", ""))
        tree = ElementTree.fromstring(read_member(archive, name))
        links = []
        for point in tree.findall(".//{*}navPoint"):
            title = point.findtext("{*}navLabel/{*}text", "").strip()
            item = point.find("{*}content")
            if title and item is not None and item.get("src"):
                links.append({"title": title, "locator": member_name(name, item.get("src")), "href": item.get("src")})
        return links

    nav = next((item for item in manifest.values() if "nav" in item.get("properties", "").split()), None)
    if nav is None:
        return []
    name = member_name(package_path, nav.get("href", ""))
    tree = ElementTree.fromstring(read_member(archive, name))
    for element in tree.findall(".//{*}nav"):
        if "toc" in element.get("{http://www.idpf.org/2007/ops}type", "").split():
            return [
                {"title": " ".join("".join(link.itertext()).split()),
                 "locator": member_name(name, link.get("href")),
                 "href": link.get("href")}
                for link in element.findall(".//{*}a") if link.get("href")
            ]
    return []


def inspect_epub(file):
    with ZipFile(file) as archive:
        container = ElementTree.fromstring(read_member(archive, "META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None:
            raise ValueError("EPUB package missing")
        name = rootfile.attrib["full-path"]
        package = ElementTree.fromstring(read_member(archive, name))
        items = {item.get("id"): item for item in package.findall("{*}manifest/{*}item")}
        spine = package.find("{*}spine")
        if spine is None:
            raise ValueError("EPUB spine missing")
        sections = []
        for itemref in spine.findall("{*}itemref"):
            item = items.get(itemref.get("idref"))
            if item is None:
                continue
            member = member_name(name, item.get("href", ""))
            characters = 0
            if member and item.get("media-type") in {"application/xhtml+xml", "text/html"}:
                parser = XHTML()
                parser.feed(read_member(archive, member).decode("utf-8", errors="replace"))
                characters = parser.count
            sections.append({"locator": member, "text_characters": characters})
        return {
            "package_title": package.findtext("{*}metadata/{*}title", "").strip(),
            "package_creators": [
                creator.text.strip() for creator in package.findall("{*}metadata/{*}creator")
                if creator.text and creator.text.strip()
            ],
            "units": len(sections),
            "units_with_text": sum(section["text_characters"] >= 80 for section in sections),
            "unit": "spine_item",
            "toc": epub_toc(archive, name, items, spine),
            "sections": sections,
        }


def inspect_pdf(file):
    import pymupdf

    with pymupdf.open(file) as document:
        sections = [
            {"locator": str(page.number + 1), "text_characters": len(TEXT_CHAR.findall(page.get_text()))}
            for page in document
        ]
        return {
            "package_title": (document.metadata or {}).get("title", ""),
            "units": len(sections),
            "units_with_text": sum(section["text_characters"] >= 80 for section in sections),
            "unit": "pdf_page",
            "toc": [{"title": title, "locator": str(page), "level": level}
                    for level, title, page in document.get_toc() if page > 0],
            "sections": sections,
        }


def inspect_file(file):
    with file.open("rb") as stream:
        result = {
            "file": file.name,
            "format": file.suffix.lower()[1:],
            "bytes": file.stat().st_size,
            "sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
        }
    try:
        inspect = inspect_epub if result["format"] == "epub" else inspect_pdf
        result.update(inspect(file))
        result["parse_status"] = "ok"
    except (OSError, KeyError, RuntimeError, ValueError, ImportError, BadZipFile, ElementTree.ParseError) as error:
        result.update(parse_status="failed", error=str(error))
    return result


def main():
    parser = argparse.ArgumentParser(description="只读检查 EPUB/PDF 书目、正文层和目录")
    parser.add_argument("directory", type=Path, help="仅检查此目录中的书籍文件")
    args = parser.parse_args()
    files = sorted(file for file in args.directory.iterdir() if file.is_file()
                   and not file.is_symlink() and file.suffix.lower() in {".pdf", ".epub"})
    if not files:
        parser.error("no PDF or EPUB files")
    rows = [inspect_file(file) for file in files]
    sys.stdout.buffer.write((json.dumps(rows, ensure_ascii=False, indent=2) + "\n").encode())
    return int(any(row["parse_status"] == "failed" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
