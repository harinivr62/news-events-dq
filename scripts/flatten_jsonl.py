#!/usr/bin/env python3
import argparse, json, glob
from pathlib import Path
from urllib.parse import urlparse
import pandas as pd

def to_map(included):
    # Map (type,id) -> attributes
    m = {}
    for obj in included or []:
        m[(obj.get("type"), obj.get("id"))] = obj.get("attributes", {}) or {}
    return m

def get_rel_id(rel, key):
    return (((rel or {}).get(key) or {}).get("data") or {}).get("id")

def netloc(u):
    try:
        return urlparse(u).netloc or None
    except Exception:
        return None

def flatten_line(record):
    rows = []
    data = record.get("data") or []
    inc_map = to_map(record.get("included") or [])
    for ev in data:
        ev_id = ev.get("id")
        ev_attr = ev.get("attributes", {}) or {}
        rel = ev.get("relationships", {}) or {}

        art_id = get_rel_id(rel, "most_relevant_source")
        comp_id = get_rel_id(rel, "company1")

        art = inc_map.get(("news_article", art_id), {})
        comp = inc_map.get(("company", comp_id), {})

        url = art.get("url")
        row = {
            # keys
            "event_id": ev_id,
            "article_id": art_id,
            "company_id": comp_id,

            # event attrs (ingest-like timestamp = found_at)
            "category": ev_attr.get("category"),
            "summary": ev_attr.get("summary"),
            "found_at": ev_attr.get("found_at"),          # use as 'ingested_at'
            "effective_date": ev_attr.get("effective_date"),
            "location": ev_attr.get("location"),
            "confidence": ev_attr.get("confidence"),
            "human_approved": ev_attr.get("human_approved"),
            "planning": ev_attr.get("planning"),

            # article attrs (these feed DQ metrics)
            "title": art.get("title"),
            "url": url,
            "published_at": art.get("published_at"),
            "author": art.get("author"),
            "source_domain": netloc(url),

            # company attrs
            "company_name": comp.get("company_name"),
            "company_domain": comp.get("domain"),
            "company_ticker": comp.get("ticker"),
        }
        rows.append(row)
    return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in_dir", required=True, help="Folder with *.jsonl files")
    ap.add_argument("--out_csv", required=True)
    args = ap.parse_args()

    paths = sorted(glob.glob(str(Path(args.in_dir) / "*.jsonl")))
    all_rows = []
    for p in paths:
        with open(p, "r") as f:
            for line in f:
                line=line.strip()
                if not line: 
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                all_rows.extend(flatten_line(rec))

    df = pd.DataFrame(all_rows)
    # optional: drop rows with neither title nor url
    # df = df[ df["url"].notna() | df["title"].notna() ]
    df.to_csv(args.out_csv, index=False)
    print(f"OK: wrote {len(df)} rows to {args.out_csv}")

if __name__ == "__main__":
    main()
