"""Inventory explicitly scoped public Bilibili favorites and rank metadata for review."""

import argparse
import contextlib
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ACCOUNTS = ("3546727005030792", "3546810354239903")
ROOT = Path(__file__).resolve().parents[1]
HOME = Path(os.environ.get("THIRD_BRAIN_BILI_HOME", ROOT / "仅本机" / "bilibili"))
API = "https://api.bilibili.com"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.bilibili.com/"}
CN = timezone(timedelta(hours=8))
BVID = re.compile(r"BV[A-Za-z0-9]{10}")
PAGE_SIZE = 20
MIN_INTERVAL = 1.6
FRESH_FOR = timedelta(days=7)
SEED_SCOPES = {
    "公开自建收藏夹，未包含登录才能访问的内容",
    "公开自建收藏夹与收藏的公开收藏夹；不含私密内容",
}
COURSE = re.compile(r"公开课|讲座|讲坛|学术报告|课程|授课|导论|第[\d一二三四五六七八九十]+讲|"
                    r"\b(?:lectures?|courses?|seminars?|symposium)\b", re.I)
INSTITUTION = re.compile(
    r"斯坦福|麻省理工|哈佛|耶鲁|剑桥|伯克利|普林斯顿|清华|北大|北京大学|南京大学|复旦|"
    r"浙江大学|东华大学|上海交大|中科院|中国社会科学院|中国人民大学|国家图书馆|"
    r"\b(?:MIT|Harvard|Yale|Stanford|Oxford|Cambridge|Berkeley|NPTEL)\b", re.I
)
SUBJECT = re.compile(
    r"机器学习|概率论|统计学|线性代数|微积分|计算机|数据库|编程|经济学|政治学|社会学|"
    r"人类学|历史|哲学|逻辑学|精神分析|心理学|法学|文学|物理|数学|天文学|"
    r"国际关系|政治经济|地理学|生物学|数据科学|地质学|社会科学|工程学|人工智能|"
    r"材料学|大语言模型|后现代|后结构|结构主义|阿尔都塞|福柯|德里达|德勒兹|拉康|马克思|黑格尔|康德|本体论|认识论|科学史|\b(?:economics|philosophy|history|psychology|physics|statistics)\b", re.I
)
LOW_SIGNAL = re.compile(r"游戏攻略|鬼畜|带货|脱单|倒追|搭讪|盘点|自学列表|课程推荐|"
                        r"病毒工程|基因合成|武器制作|炸药|漏洞利用|渗透测试|攻击复现")


def timestamp():
    return datetime.now(CN).isoformat(timespec="seconds")


def age(value):
    try:
        return datetime.now(CN) - datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return timedelta.max


def integer(value):
    return value if type(value) is int and value >= 0 else None


def identifier(value):
    if isinstance(value, bool):
        return None
    result = str(value or "")
    return result if result.isascii() and result.isdecimal() and int(result) > 0 else None


def is_public(metadata):
    attr = integer(metadata.get("attr"))
    return attr is not None and (attr & 1) == 0


def read_json(path):
    return json.loads(path.read_bytes())


def write_atomic(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", delete=False, mode="w", encoding="utf-8", newline="\n"
    ) as dest:
        temp_path = Path(dest.name)
        try:
            dest.writelines(lines)
        except BaseException:
            dest.close()
            temp_path.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(5):
            try:
                os.replace(temp_path, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))
    finally:
        temp_path.unlink(missing_ok=True)


def serialize(record):
    return json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"


@contextlib.contextmanager
def collection_lock(uid):
    """Use an OS lock so an interrupted process can resume on the next run."""
    path = HOME / "inventory" / f".{uid}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class PublicAPI:
    def __init__(self):
        self.last_request = 0.0

    def get(self, path, **params):
        time.sleep(max(0, self.last_request + MIN_INTERVAL - time.monotonic()))
        request = Request(f"{API}{path}?{urlencode(params)}", headers=HEADERS)
        try:
            with urlopen(request, timeout=18) as response:
                result = json.load(response)
        except HTTPError as error:
            raise ValueError(f"HTTP {error.code}") from error
        finally:
            self.last_request = time.monotonic()
        if not isinstance(result, dict) or result.get("code") != 0:
            code = result.get("code") if isinstance(result, dict) else None
            raise ValueError(f"Bilibili API {code}")
        if not isinstance(result.get("data"), dict):
            raise ValueError("接口没有返回数据对象")
        return result["data"]


def inventory_path(uid):
    return HOME / "inventory" / f"{uid}.json"


def load_inventory(uid):
    path = inventory_path(uid)
    if path.exists():
        result = read_json(path)
        if result.get("schema_version") != 1 or result.get("uid") != uid:
            raise ValueError("本机清单版本或账号不匹配")
        return result
    return {
        "schema_version": 1, "uid": uid, "status": "partial",
        "directories": {kind: {"status": "unseen"} for kind in ("created", "collected")},
        "folders": {},
    }


def new_folder(folder_id, kind, target):
    return {"id": folder_id, "kind": kind, "target": target, "listed": True, "status": "unseen"}


def clean_item(bvid, title, author, seconds, valid):
    if not valid or not BVID.fullmatch(str(bvid or "")) or "失效视频" in str(title or ""):
        return None
    return {
        "bvid": bvid, "title": str(title or "").strip(), "author": str(author or "").strip(),
        "seconds": integer(seconds),
    }


def seed(snapshot, inventory):
    if snapshot.get("scope") not in SEED_SCOPES:
        raise ValueError("仅支持已确认公开范围的双账号快照")
    items = snapshot.get("items")
    folders = snapshot.get("folders")
    if not isinstance(items, list) or not isinstance(folders, list):
        raise ValueError("公开收藏快照缺少清单和条目")
    grouped = {}
    for item in items:
        kind = item.get("collection_kind", "created")
        folder_id = identifier(item.get("folder_id"))
        if folder_id and item.get("account_id") == inventory["uid"]:
            row = clean_item(item.get("bvid"), item.get("title"), item.get("author"),
                             item.get("seconds"), not item.get("invalid") and item.get("valid_video") is not False)
            grouped.setdefault(f"{kind}:{folder_id}", []).append(row)
    for folder in folders:
        kind = folder.get("collection_kind", "created")
        folder_id = identifier(folder.get("id"))
        target = integer(folder.get("media_count"))
        if kind not in ("created", "collected") or not folder_id or ("attr" in folder and not is_public(folder)):
            continue
        key = f"{kind}:{folder_id}"
        entry = inventory["folders"].setdefault(key, new_folder(folder_id, kind, target))
        if entry.get("snapshot") or entry.get("pending") or not entry["listed"]:
            continue
        observed = grouped.get(key, [])
        if observed or folder.get("complete_snapshot"):
            entry["snapshot"] = {
                "origin": "local_public_export",
                "observed_at": folder.get("last_completed_at") or snapshot.get("observed_at"),
                "complete": bool(folder.get("complete_snapshot")),
                "items": observed,
            }
            entry["status"] = "partial_or_stale"
            entry["reason"] = "本机快照导入，尚未由本轮公开接口核对"
            entry["platform_type"] = folder.get("platform_type")
    for kind in ("created", "collected"):
        state = inventory["directories"][kind]
        if state["status"] == "unseen" and any(f["kind"] == kind for f in inventory["folders"].values()):
            state.update(status="imported", observed_at=snapshot.get("observed_at"))


def fetch_directory(api, uid, kind):
    path = f"/x/v3/fav/folder/{kind}/" + ("list-all" if kind == "created" else "list")
    entries = []
    total = None
    for page in range(1, 31):
        params = {"up_mid": uid}
        if kind == "collected":
            params.update(pn=page, ps=PAGE_SIZE, platform="web")
        data = api.get(path, **params)
        values = data.get("list")
        declared = integer(data.get("count"))
        if not isinstance(values, list) or declared is None or (total is not None and declared != total):
            raise ValueError("收藏夹目录声明条数缺失或在分页中变化")
        total = declared
        entries.extend(values)
        more = data.get("has_more")
        if kind == "collected" and type(more) is not bool:
            raise ValueError("收藏夹目录缺少分页终止标记")
        if not more:
            keys = [identifier(f.get("id")) for f in entries]
            if len(entries) != total or None in keys or len(set(keys)) != total:
                raise ValueError("收藏夹目录返回条数或 ID 与声明不一致")
            return entries, page
        if not values:
            raise ValueError("收藏夹目录空页仍声明后续分页")
    raise ValueError("收藏夹目录到达本次分页上限")


def reconcile_directory(inventory, kind, entries, pages):
    now = timestamp()
    listed = set()
    for data in entries:
        if not is_public(data):
            continue
        folder_id = identifier(data["id"])
        target = integer(data.get("media_count"))
        key = f"{kind}:{folder_id}"
        listed.add(key)
        folder = inventory["folders"].setdefault(key, new_folder(folder_id, kind, target))
        if folder["target"] != target:
            folder.pop("pending", None)
            folder["status"] = "partial_or_stale"
        if not folder["listed"]:
            folder["status"] = "partial_or_stale"
        folder.update(target=target, listed=True, listed_at=now, platform_type=data.get("type"))
        if kind == "collected" and (data.get("type") != 11 or data.get("state") != 0):
            folder.update(status="unsupported_type", reason="公开目录项目类型不适用普通收藏夹的资源接口")
    for key, folder in inventory["folders"].items():
        if folder["kind"] == kind and key not in listed:
            folder.update(listed=False, status="unlisted", reason="未出现在本轮公开目录")
    inventory["directories"][kind] = {
        "status": "complete", "observed_at": now, "declared": len(entries),
        "public": len(listed), "excluded": len(entries) - len(listed), "pages": pages,
    }


def read_resource_page(api, folder, page):
    data = api.get("/x/v3/fav/resource/list", media_id=folder["id"], pn=page, ps=PAGE_SIZE, platform="web")
    info = data.get("info")
    values, more = data.get("medias"), data.get("has_more")
    if not isinstance(info, dict) or not is_public(info):
        folder.update(listed=False, status="access_restricted", reason="资源响应没有确认公开")
        raise ValueError(folder["reason"])
    if integer(info.get("media_count")) != folder["target"]:
        raise ValueError("收藏夹资源声明和目录计数不一致，等待后续刷新")
    if values is None and not more and folder["target"] == 0:
        values = []
    if not isinstance(values, list) or type(more) is not bool or (not values and more):
        raise ValueError("收藏夹资源分页结构异常")
    items = []
    for value in values:
        author = value.get("upper") or {}
        items.append(clean_item(value.get("bvid"), value.get("title"), author.get("name"),
                                value.get("duration"), value.get("type") == 2))
    return {"items": items, "has_more": more}


def has_fresh_snapshot(folder):
    snapshot = folder.get("snapshot") or {}
    return (folder.get("status") == "complete" and snapshot.get("origin") == "public_api"
            and snapshot.get("complete") and len(snapshot.get("items", [])) == folder.get("target")
            and age(snapshot.get("observed_at")) < FRESH_FOR)


def advance_folder(api, folder, budget, checkpoint):
    pending = folder.setdefault("pending", {"target": folder["target"], "pages": []})
    pages = pending["pages"]
    used = 0
    if pages:
        # The first page guards against combining pages from different list orders.
        if budget < 2:
            return 0
        first = read_resource_page(api, folder, 1)
        used = 1
        if pages[0] != first:
            pages[:] = []
    while used < budget and len(pages) < 500:
        result = read_resource_page(api, folder, len(pages) + 1)
        used += 1
        pages.append(result)
        pending["observed_at"] = timestamp()
        folder.update(status="partial_or_stale", reason="资源分页进行中")
        if not result["has_more"]:
            items = [item for saved in pages for item in saved["items"]]
            video_ids = [item["bvid"] for item in items if item]
            if len(items) == folder["target"] and len(video_ids) == len(set(video_ids)):
                folder["snapshot"] = {
                    "origin": "public_api", "observed_at": pending["observed_at"],
                    "complete": True, "items": items, "pages": len(pages),
                }
                folder.update(status="complete")
                folder.pop("reason", None)
            else:
                folder["reason"] = "资源分页条数或视频唯一性与声明不一致"
                folder["incomplete_slots"] = len(items)
                folder["partial"] = {"observed_at": pending["observed_at"], "items": items, "pages": len(pages)}
            folder.pop("pending", None)
            checkpoint()
            return used
        checkpoint()
    if len(pages) == 500:
        folder["status"] = "page_limit"
        folder["reason"] = "达到本机分页上限"
    return used


def current_items(folder):
    # Use the last coherent snapshot while a replacement is being prepared.
    snapshot = folder.get("snapshot")
    pending = folder.get("pending") or {}
    partial = folder.get("partial") or {}
    if snapshot:
        return snapshot["items"]
    if pending.get("pages"):
        return [item for page in pending["pages"] for item in page["items"]]
    return partial.get("items", [])


def screen(item):
    title = item["title"]
    names = title + " " + item["author"]
    course = bool(COURSE.search(title))
    institution = bool(INSTITUTION.search(names))
    subject = bool(SUBJECT.search(title))
    flags = course + institution + subject
    screening = "metadata_only"
    if course and flags >= 2 and not LOW_SIGNAL.search(title):
        screening = "high_confidence" if flags == 3 else "candidate"
    return {
        **item, "url": f"https://www.bilibili.com/video/{item['bvid']}/",
        "screening": screening,
        "score": 6 * course + 5 * institution + 4 * subject if screening != "metadata_only" else 0,
        "matched_terms": list(dict.fromkeys(match.group() for pattern, value in
                                           ((COURSE, title), (INSTITUTION, names), (SUBJECT, title))
                                           for match in pattern.finditer(value))) if screening != "metadata_only" else [],
    }


def publish_local(inventory):
    unique = {}
    durations = {}
    declared, captured, valid, invalid, fresh = 0, 0, 0, 0, 0
    folder_statuses = {}
    for folder in inventory["folders"].values():
        status = folder["status"]
        folder_statuses[status] = folder_statuses.get(status, 0) + 1
        if not folder["listed"]:
            continue
        fresh += has_fresh_snapshot(folder)
        declared += folder["target"] or 0
        items = current_items(folder)
        captured += len(items)
        for item in items:
            if item is None:
                invalid += 1
                continue
            valid += 1
            bvid = item["bvid"]
            if item["seconds"] is not None and item["seconds"] > 0:
                durations.setdefault(bvid, set()).add(item["seconds"])
            previous = unique.get(bvid)
            if previous is None or (not previous["seconds"] and item["seconds"]):
                unique[bvid] = item
    candidates = [screen({**item, "seconds": next(iter(durations[bvid]))}) for bvid, item in unique.items()
                  if len(durations.get(bvid, set())) == 1 and next(iter(durations[bvid])) > 300]
    candidates.sort(key=lambda item: (-item["score"], -min(7200, item["seconds"]), item["bvid"]))
    counts = {
        "folder_statuses": folder_statuses, "fresh_folders": fresh, "listed_folders": sum(
            folder["listed"] for folder in inventory["folders"].values()
        ),
        "declared_slots": declared, "captured_slots": captured, "valid_slots": valid, "invalid_slots": invalid,
        "unique_videos": len(unique), "duration_unknown": len(unique) - len(durations),
        "duration_conflicts": sum(len(values) > 1 for values in durations.values()),
        "over_300_sec": len(candidates),
        "lecture_metadata_candidates": sum(item["screening"] != "metadata_only" for item in candidates),
    }
    complete = (all(entry["status"] == "complete" for entry in inventory["directories"].values())
                and counts["listed_folders"] == fresh)
    inventory.update(checked_at=timestamp(), status="complete" if complete else "partial", counts=counts)
    write_atomic(inventory_path(inventory["uid"]), [serialize(inventory)])
    write_atomic(HOME / "candidates" / f"{inventory['uid']}.jsonl", map(serialize, candidates))
    return counts


def refresh(inventory, api, budget):
    uid = inventory["uid"]
    checkpoint = lambda: write_atomic(inventory_path(uid), [serialize(inventory)])
    for kind in ("created", "collected"):
        try:
            entries, pages = fetch_directory(api, uid, kind)
        except (OSError, HTTPException, ValueError) as error:
            inventory["directories"][kind].update(status="partial_or_stale", checked_at=timestamp(),
                                                   reason=str(error)[:140])
            return
        reconcile_directory(inventory, kind, entries, pages)
        checkpoint()
    due = [folder for folder in inventory["folders"].values()
           if folder["listed"] and folder["target"] is not None
           and folder["status"] not in {"unsupported_type", "page_limit"} and not has_fresh_snapshot(folder)]
    due.sort(key=lambda folder: (
        not bool(folder.get("pending")), (folder.get("snapshot") or {}).get("observed_at") or "", folder["id"],
    ))
    for folder in due:
        if budget < 1:
            break
        try:
            budget -= advance_folder(api, folder, budget, checkpoint)
        except (OSError, HTTPException, ValueError) as error:
            if folder["listed"]:
                folder.update(status="partial_or_stale", reason=str(error)[:140])
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed_command = commands.add_parser("seed")
    seed_command.add_argument("snapshot", type=Path)
    refresh_command = commands.add_parser("refresh")
    refresh_command.add_argument("uid", choices=ACCOUNTS)
    refresh_command.add_argument("--max-pages", type=int, default=16, metavar="1–200")
    args = parser.parse_args()
    if args.command == "seed":
        snapshot = read_json(args.snapshot)
        uid = str(snapshot.get("account_id"))
        if uid not in ACCOUNTS or args.snapshot.name != f"{uid}.json":
            parser.error("快照文件名及账号必须与指定的两个 UID 匹配")
    else:
        uid = args.uid
        if not 1 <= args.max_pages <= 200:
            parser.error("--max-pages 须在 1 至 200 之间")
    with collection_lock(uid):
        inventory = load_inventory(uid)
        if args.command == "seed":
            seed(snapshot, inventory)
        else:
            refresh(inventory, PublicAPI(), args.max_pages)
        counts = publish_local(inventory)
    print(serialize({"uid": uid, "status": inventory["status"], "counts": counts}).strip())
    return 0 if args.command == "seed" or inventory["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
