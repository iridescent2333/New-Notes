"""Prepare an explicitly staged public source for review, without publishing it."""
import argparse
import csv
from hashlib import sha256
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import unicodedata
from urllib.parse import urlsplit

from knowledge import ROOT, json_bytes

INBOX = ROOT / "仅本机" / "采集"
OUTPUT = ROOT / "仅本机" / "intake"


class VisibleHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.skipped = None

    def handle_starttag(self, tag, attrs):
        if self.skipped is None and tag in {"script", "style", "template", "head"}:
            self.skipped = tag
        if self.skipped is None and tag in {"p", "li", "tr", "pre", "br", "h1", "h2", "h3"}:
            self.blocks.append("\n\n")

    def handle_endtag(self, tag):
        if tag == self.skipped:
            self.skipped = None

    def handle_data(self, value):
        if self.skipped is None:
            self.blocks.append(value)


def extract(data, suffix):
    text = data.decode("utf-8-sig")
    if suffix == ".csv":
        for line, cells in enumerate(csv.reader(io.StringIO(text, newline=""), strict=True), 1):
            yield {"locator": f"CSV record {line}", "cells": cells}
    elif suffix in {".json", ".jsonl"}:
        values = text.splitlines() if suffix == ".jsonl" else [text]
        from knowledge import unique_fields
        for line, value in enumerate(values, 1):
            yield {"locator": f"JSON item {line}", "source_text": value,
                   "value": json.loads(value, object_pairs_hook=unique_fields)}
    else:
        if suffix == ".html":
            parser = VisibleHTML()
            parser.feed(text)
            parser.close()
            text = "".join(parser.blocks)
        elif suffix not in {".md", ".txt"}:
            raise ValueError("format not handled by this text processor")
        normalized = unicodedata.normalize("NFC", text)
        for index, block in enumerate(re.split(r"(?:\r?\n){2,}", normalized), 1):
            if block.strip():
                yield {"locator": f"{suffix[1:]} segment {index}", "text": block.strip()}


def process(file, url):
    actual = file.resolve(strict=True)
    root = INBOX.resolve()
    if not actual.is_relative_to(root) or not root.is_relative_to(ROOT.resolve() / "仅本机"):
        raise ValueError("select a source from this repository's local intake directory")
    origin = urlsplit(url)
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.password or origin.query:
        raise ValueError("enter a stable public HTTPS source URL without authentication parameters")
    data = actual.read_bytes()
    checksum = sha256(data).hexdigest()
    key = sha256(json_bytes(["v1", url, actual.suffix.lower(), checksum])).hexdigest()
    if not OUTPUT.resolve().is_relative_to(ROOT.resolve() / "仅本机"):
        raise ValueError("intake output resolves outside local storage")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    target = OUTPUT / (key + ".json")
    if target.exists():
        return json.loads(target.read_bytes())
    record = {"schema_version": 1, "processing_version": 1, "source_url": url,
              "original_sha256": checksum, "format": actual.suffix.lower()}
    try:
        segments = list(extract(data, actual.suffix.lower()))
        if not segments:
            raise ValueError("empty source")
        record.update(status="review_pending", segments=segments)
        payload = json_bytes(record)
    except (UnicodeError, ValueError, csv.Error) as error:
        record.pop("segments", None)
        record.update(status="quarantine", error_type=type(error).__name__)
        payload = json_bytes(record)
    with NamedTemporaryFile(dir=OUTPUT, delete=False) as stream:
        pending = Path(stream.name)
    try:
        pending.write_bytes(payload)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    try:
        record = process(args.file, args.source)
        print(json.dumps({key: value for key, value in record.items() if key != "segments"}, ensure_ascii=False))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    if record["status"] == "quarantine":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
