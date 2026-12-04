"""Local, reproducible search and citation expansion for the published corpus."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys

from knowledge import DISCIPLINES, FRAMEWORKS, RELEASE, ROOT, digest, json_bytes, rank_baseline, terms

CACHE = ROOT / "仅本机" / "index" / "knowledge-v1.sqlite3"


def encoded_terms(value):
    return [word.encode("utf-8").hex() for word in sorted(terms(value))]


def refresh(db, release=RELEASE):
    manifest = json.loads((release / "范围.json").read_bytes())
    current = {}
    for item in manifest["files"]:
        group, path = item["group"], item["file"]
        if group not in DISCIPLINES | {"来源"} or not re.fullmatch(re.escape(group) + r"/[0-9]+\.jsonl", path):
            raise ValueError("unexpected path in release manifest")
        if group != "来源":
            current[path] = item["sha256"]
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS shards (path TEXT PRIMARY KEY, sha TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, path TEXT NOT NULL, "
                   "line INTEGER NOT NULL, discipline TEXT NOT NULL, body TEXT NOT NULL)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(id UNINDEXED, labels, body)")
        previous = dict(db.execute("SELECT path, sha FROM shards"))
        removed = sorted(previous.keys() - current.keys())
        changed = sorted(path for path in current if current[path] != previous.get(path))
        for path in removed + changed:
            db.execute("DELETE FROM search WHERE id IN (SELECT id FROM records WHERE path = ?)", (path,))
            db.execute("DELETE FROM records WHERE path = ?", (path,))
            db.execute("DELETE FROM shards WHERE path = ?", (path,))
        for path in changed:
            source = release / path
            if not source.resolve().is_relative_to(release.resolve()):
                raise ValueError("shard resolves outside the release")
            data = source.read_bytes()
            if digest(data) != current[path]:
                raise ValueError("shard hash differs from release manifest")
            for number, line in enumerate(data.splitlines(), 1):
                row = json.loads(line)
                if row["record_type"] != "knowledge" or row["discipline"] != path.split("/")[0]:
                    raise ValueError("unexpected row in knowledge shard")
                labels = " ".join([row["title"], *row["topics"], *row.get("aliases", [])])
                body = " ".join([row["summary"], row.get("scope", "")])
                db.execute("INSERT INTO records VALUES (?, ?, ?, ?, ?)",
                           (row["id"], path, number, row["discipline"], line.decode("utf-8")))
                db.execute("INSERT INTO search VALUES (?, ?, ?)",
                           (row["id"], " ".join(encoded_terms(labels)), " ".join(encoded_terms(body))))
            db.execute("INSERT INTO shards VALUES (?, ?)", (path, current[path]))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return {"removed_shards": len(removed), "updated_shards": len(changed), "manifest": manifest}


def rank_fts(db, query, discipline=None, framework=None):
    search = " OR ".join(encoded_terms(query)[:128])
    if not search:
        return []
    sql = ("SELECT bm25(search, 0, 4, 1), records.path, records.line, records.body "
           "FROM search JOIN records ON records.id = search.id WHERE search MATCH ?")
    args = [search]
    if discipline:
        sql += " AND records.discipline = ?"
        args.append(discipline)
    sql += " ORDER BY 1, records.path, records.line"
    ranked = []
    for score, path, line, body in db.execute(sql, args):
        row = json.loads(body)
        if not framework or framework in row.get("frameworks", []):
            ranked.append((score, (RELEASE / path).relative_to(ROOT).as_posix(), line, row))
    return ranked


def rank(db, query, engine, discipline=None, framework=None):
    if engine == "baseline":
        return rank_baseline(query, discipline, framework) if terms(query) else []
    lexical = rank_fts(db, query, discipline, framework)
    if engine == "fts":
        return lexical
    entries, scores = {}, {}
    for ranking in (lexical, rank_baseline(query, discipline, framework) if terms(query) else []):
        for position, (_, path, line, row) in enumerate(ranking, 1):
            key = row["id"]
            entries[key] = (path, line, row)
            scores[key] = scores.get(key, 0.0) + 1 / (60 + position)
    return [(-scores[key], *entries[key]) for key in sorted(entries, key=lambda key: (-scores[key], key))]


def resource(path, line):
    if not path.resolve().is_relative_to(RELEASE.resolve()) or type(line) is not int or line < 1:
        raise ValueError("invalid release location")
    return json.loads(path.read_bytes().splitlines()[line - 1])


def context_rows(ranked, manifest, limit, budget):
    emitted = 0
    for score, path, line, row in ranked:
        citations = []
        for ref in row["source_refs"]:
            source_path, source_line = manifest["source_locations"][ref["source_id"]]
            source = resource(RELEASE / source_path, source_line)
            if source["id"] != ref["source_id"]:
                raise ValueError("source location does not match reference")
            citations.append({**ref, "title": source["title"], "source_status": source["status"],
                              "source_tier": source["source_tier"], "provenance": source["provenance"]})
        hit = {"file": path, "line": line, "score": -score, "record": row, "citations": citations}
        payload = json_bytes(hit)
        if len(payload) > budget:
            continue
        yield payload
        budget -= len(payload)
        emitted += 1
        if emitted == limit:
            break


def find_id(manifest, identifier):
    machine = manifest.get("machine_index")
    if not machine:
        raise ValueError("run knowledge.py reindex to generate the ID index")
    if identifier in manifest["source_locations"]:
        path, line = manifest["source_locations"][identifier]
        record = resource(RELEASE / path, line)
        if record["id"] != identifier:
            raise ValueError("source location does not match ID")
        return [], {"file": path, "line": line, "record": record}
    for shard in machine["files"]["records"]:
        if not shard["first"] <= identifier <= shard["last"]:
            continue
        index_path = RELEASE / shard["path"]
        if not index_path.resolve().is_relative_to((RELEASE / "机器").resolve()):
            raise ValueError("unexpected ID index path")
        for raw in index_path.read_bytes().splitlines():
            index_row = json.loads(raw)
            if index_row["id"] == identifier:
                path, line = index_row["location"]
                record = resource(RELEASE / path, line)
                if record["id"] != identifier:
                    raise ValueError("knowledge location does not match ID")
                return [(0, (RELEASE / path).relative_to(ROOT).as_posix(), line, record)], None
    return [], None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--id", help="按稳定知识或来源 ID 读取")
    parser.add_argument("--engine", choices=("fts", "rrf", "baseline"), default="fts")
    parser.add_argument("--discipline", choices=sorted(DISCIPLINES))
    parser.add_argument("--framework", choices=sorted(FRAMEWORKS))
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--budget-bytes", type=int, default=12000)
    args = parser.parse_args()
    if bool(args.query) == bool(args.id) or args.limit < 1 or args.budget_bytes < 1:
        parser.error("provide a query or ID and positive output limits")
    if args.query and not terms(args.query):
        parser.error("query must contain searchable characters")
    try:
        if args.id:
            manifest = json.loads((RELEASE / "范围.json").read_bytes())
            ranked, source = find_id(manifest, args.id)
            if source:
                payload = json_bytes(source)
                if len(payload) <= args.budget_bytes:
                    sys.stdout.buffer.write(payload)
            else:
                for payload in context_rows(ranked, manifest, 1, args.budget_bytes):
                    sys.stdout.buffer.write(payload)
            return
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(CACHE, timeout=20)) as db:
            metadata = refresh(db)
            ranked = rank(db, args.query, args.engine, args.discipline, args.framework)
            for payload in context_rows(ranked, metadata["manifest"], args.limit, args.budget_bytes):
                sys.stdout.buffer.write(payload)
    except (OSError, ValueError, IndexError, KeyError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
