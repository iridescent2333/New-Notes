"""Import timestamped Obsidian Web Clipper selections into the local Bilibili evidence directory."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urlsplit

from bili_transcribe import BVID, HOME, VIDEO, get_view, save_transcript

SOURCE = re.compile(r"""^source:\s*["']?(https://[^\s"'<>]+)["']?\s*$""", re.MULTILINE)
CUE = re.compile(r"^\*\*(?P<stamp>(?:\d+:)?\d+:\d{2})\*\*\s*(?:·|：|-)\s*(?P<text>\S.*)$")
BILIBILI_HOSTS = {"www.bilibili.com", "bilibili.com"}


def seconds(stamp):
    values = [int(value) for value in stamp.split(":")]
    if values[-1] >= 60 or len(values) == 3 and values[1] >= 60:
        raise ValueError(f"invalid timestamp {stamp}")
    result = 0
    for value in values:
        result = 60 * result + value
    return result


def parse_clipping(raw):
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("剪藏缺少带 source 的属性区")
    boundary = lines.index("---", 1)
    source = SOURCE.search("\n".join(lines[1:boundary]))
    if source is None:
        raise ValueError("剪藏缺少公开视频来源")
    url = urlsplit(source[1])
    bvid = url.path.removeprefix("/video/").rstrip("/")
    if (url.scheme != "https" or url.hostname not in BILIBILI_HOSTS or url.username or url.password
            or not url.path.startswith("/video/") or not BVID.fullmatch(bvid)):
        raise ValueError("剪藏来源不是可验证的 B 站视频地址")
    page = int(parse_qs(url.query).get("p", ["1"])[0])
    if page < 1:
        raise ValueError("剪藏分 P 无效")
    headings = [index for index, line in enumerate(lines[boundary + 1:], boundary + 1)
                if line.strip().casefold() in {"## transcript", "## 文字稿"}]
    if len(headings) != 1:
        raise ValueError("需要一个 Transcript 或文字稿二级标题")
    cues = []
    for line in lines[headings[0] + 1:]:
        if line.startswith("# "):
            break
        if line.startswith("## "):
            break
        if not line.strip():
            continue
        cue = CUE.fullmatch(line.strip())
        if cue is None:
            raise ValueError("仅接受每段带明确起始时间的剪藏格式")
        start = seconds(cue["stamp"])
        if cues and start <= cues[-1]["start"]:
            raise ValueError("剪藏时间戳须严格递增")
        cues.append({"start": start, "text": cue["text"].strip()})
    if not cues:
        raise ValueError("剪藏没有带时间的文字")
    return bvid, page, cues


def import_clipping(path):
    raw = path.read_bytes()
    bvid, page, cues = parse_clipping(raw)
    view = get_view(bvid)
    parts = {int(part["page"]): part for part in view["pages"]}
    if page not in parts or cues[-1]["start"] >= parts[page]["duration"] + 2:
        raise ValueError("剪藏时间或分 P 与公开视频目录不符")
    result = {
        "schema_version": 1, "bvid": bvid, "url": f"{VIDEO}{bvid}/",
        "title": view["title"], "part_count": len(parts), "page": page,
        "cid": parts[page]["cid"], "duration_seconds": parts[page]["duration"],
        "method": "obsidian_web_clipper", "source_sha256": sha256(raw).hexdigest(),
        "completeness": "unverified_excerpt", "segments": cues,
    }
    target = HOME / "clippings" / f"{bvid}-p{page}-{result['source_sha256'][:12]}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    save_transcript(target, result)
    return {"file": str(target), "bvid": bvid, "page": page, "segments": len(cues),
            "completeness": result["completeness"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clipping", type=Path, help="指定一份带时间戳的公开视频 Markdown 剪藏")
    args = parser.parse_args()
    try:
        print(json.dumps(import_clipping(args.clipping), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
