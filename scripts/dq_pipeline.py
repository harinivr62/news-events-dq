#!/usr/bin/env python3
import argparse, os, re, json, sqlite3, warnings
from pathlib import Path
from datetime import datetime, timezone
from dateutil import parser as dtparser
import pandas as pd
import numpy as np
import yaml

warnings.simplefilter("ignore", category=FutureWarning)

def load_config(cfg_path):
    with open(cfg_path, "r") as f:
        return yaml.safe_load(f)

def ensure_dirs(base_out):
    for sd in ["profile","clean","logs"]:
        Path(base_out, sd).mkdir(parents=True, exist_ok=True)

def find_main_file(input_dir, override):
    if override:
        return Path(override)
    cands = []
    for root,_,files in os.walk(input_dir):
        for fn in files:
            if fn.lower().endswith(".csv"):
                p = Path(root)/fn
                cands.append((p.stat().st_size, p))
    if not cands:
        raise FileNotFoundError("No CSV files found in input_dir.")
    cands.sort(reverse=True)
    return cands[0][1]

def infer_roles(cols, cfg):
    lower = [c.lower() for c in cols]
    def find_first(hints):
        for h in hints:
            for i,c in enumerate(lower):
                if c == h or h in c:
                    return cols[i]
        return None
    return {
        "primary_key": find_first(cfg.get("primary_key_hints", [])),
        "timestamp_cols": [c for c in cols if any(h in c.lower() for h in cfg.get("timestamp_hints", []))],
        "title_col": find_first(cfg.get("title_hints", [])),
        "text_cols": [c for c in cols if any(h in c.lower() for h in cfg.get("text_hints", []))],
        "url_col": find_first(cfg.get("url_hints", [])),
        "source_col": find_first(cfg.get("source_hints", [])),
    }

def parse_dt_safe(x):
    if pd.isna(x): return pd.NaT
    try:
        return dtparser.parse(str(x))
    except Exception:
        return pd.NaT

def profile_dataframe(df, outdir):
    overview = []
    for c in df.columns:
        s = df[c]
        non_null = s.notna().sum()
        nulls = s.isna().sum()
        unique = s.nunique(dropna=True)
        dtype = str(s.dtype)
        ex = s.dropna().head(3).astype(str).tolist()
        colprof = {
            "column": c, "dtype": dtype, "count": int(len(s)),
            "non_null": int(non_null), "nulls": int(nulls),
            "null_pct": float(nulls/len(s)) if len(s)>0 else None,
            "unique": int(unique), "examples": ex
        }
        if pd.api.types.is_numeric_dtype(s):
            colprof.update({
                "min": float(np.nanmin(s.values)) if non_null else None,
                "max": float(np.nanmax(s.values)) if non_null else None,
                "mean": float(np.nanmean(s.values)) if non_null else None,
                "std": float(np.nanstd(s.values)) if non_null else None,
            })
        if s.dtype == object:
            lens = s.dropna().astype(str).str.len()
            if len(lens)>0:
                colprof.update({"min_len": int(lens.min()), "max_len": int(lens.max()), "avg_len": float(lens.mean())})
        overview.append(colprof)
    pd.DataFrame(overview).to_csv(Path(outdir,"profile_overview.csv"), index=False)

    freqdir = Path(outdir,"freqs"); freqdir.mkdir(exist_ok=True, parents=True)
    for c in df.columns:
        s = df[c]
        if s.dtype == object or s.nunique(dropna=True) <= max(50, int(0.02*len(s))):
            vc = s.value_counts(dropna=False).head(20)
            vc.to_csv(Path(freqdir, f"{c}_freq.csv"))

def dq_metrics(df, roles, cfg):
    metrics, issues = [], []
    def add_metric(name, dim, value, details=None):
        metrics.append({
            "metric_name": name, "dimension": dim,
            "metric_value": None if value is None else float(value),
            "metric_details": json.dumps(details) if isinstance(details, (dict,list)) else (details if isinstance(details,str) else None)
        })

    key_cols = [c for c in [roles.get("primary_key"), roles.get("title_col"), roles.get("url_col")] if c in df.columns]
    for c in key_cols:
        non_null_rate = df[c].notna().mean()
        add_metric(f"completeness_{c}", "completeness", non_null_rate, {"non_null_rate": non_null_rate})
        if non_null_rate < cfg["thresholds"]["completeness_min"]:
            sample = df[df[c].isna()].head(10).to_dict(orient="records")
            issues.append({"issue_type": f"low_completeness_{c}", "sample_count": int(df[c].isna().sum()), "sample_examples_json": json.dumps(sample)})

    dup_rate = None
    pk = roles.get("primary_key")
    if pk and pk in df.columns:
        dup_rate = 1 - df[pk].nunique(dropna=True)/len(df) if len(df)>0 else 0.0
        subset = [pk]
    else:
        cand_cols = [c for c in [roles.get("url_col"), roles.get("title_col")] if c in df.columns]
        subset = cand_cols
        if cand_cols:
            dup_rate = 1 - df[cand_cols].drop_duplicates().shape[0]/len(df)
    if dup_rate is not None:
        add_metric("dup_rate", "uniqueness", dup_rate, {"explanation": "1 - (distinct_records / total_records)"})
        if dup_rate > cfg["thresholds"]["uniqueness_max_dup_rate"] and subset:
            dup_samples = df[df.duplicated(subset=subset, keep=False)].head(10).to_dict(orient="records")
            issues.append({"issue_type": "duplicates_excess", "sample_count": int((dup_rate*len(df))), "sample_examples_json": json.dumps(dup_samples)})

    urlc = roles.get("url_col")
    if urlc and urlc in df.columns:
        url_re = re.compile(cfg["validity"]["url_regex"])
        valid_url = df[urlc].astype(str).str.match(url_re, na=False)
        valid_url_rate = valid_url.mean()
        add_metric("url_valid_rate", "validity", valid_url_rate, {"url_col": urlc})
        if valid_url_rate < cfg["thresholds"]["validity_min_pass_rate"]:
            bad = df[~valid_url].head(10).to_dict(orient="records")
            issues.append({"issue_type": "invalid_url", "sample_count": int((1-valid_url_rate)*len(df)), "sample_examples_json": json.dumps(bad)})

    ts_cols = roles.get("timestamp_cols", [])
    dt_df = df.copy()
    for c in ts_cols:
        try:
            dt_df[c] = dt_df[c].apply(parse_dt_safe)
        except Exception:
            dt_df[c] = pd.NaT
    pub_like = [c for c in ts_cols if "publish" in c.lower() or "event_time" in c.lower()]
    ing_like = [c for c in ts_cols if any(k in c.lower() for k in ["crawl","ingest","created","found"])]
    if pub_like and ing_like:
        pcol = pub_like[0]; icol = ing_like[0]
        valid = (dt_df[pcol].notna() & dt_df[icol].notna())
        if valid.any():
            cmp = (dt_df[icol] >= dt_df[pcol])
            consistency_rate = (cmp[valid]).mean()
            add_metric("publish_before_ingest_rate", "consistency", consistency_rate, {"publish_col": pcol, "ingest_col": icol})
            lag = (dt_df[icol] - dt_df[pcol]).dt.total_seconds() / 3600.0
            lag = lag[(lag.notna()) & (lag >= 0)]
            if len(lag)>0:
                timeliness_lag95 = float(np.percentile(lag, 95))
                add_metric("timeliness_lag_p95_hours", "timeliness", timeliness_lag95, {"publish_col": pcol, "ingest_col": icol})

    return metrics, issues

def remediate(df, roles, cfg):
    dfc = df.copy()
    for c in dfc.columns:
        if dfc[c].dtype == object:
            dfc[c] = dfc[c].astype(str).str.strip().replace({"nan": np.nan})

    urlc = roles.get("url_col")
    if urlc and urlc in dfc.columns:
        dfc[urlc] = dfc[urlc].astype(str).str.replace(r"^HTTPS://","https://", regex=True)
        dfc[urlc] = dfc[urlc].str.replace(r"^HTTP://","http://", regex=True)

    ts_cols = roles.get("timestamp_cols", [])
    for c in ts_cols:
        dfc[c] = dfc[c].apply(parse_dt_safe)

    before = len(dfc)
    dfc = dfc.drop_duplicates()
    dropped_exact = before - len(dfc)

    pk = roles.get("primary_key")
    dropped_pk_dups = 0
    if pk and pk in dfc.columns:
        before = len(dfc)
        dfc = dfc.sort_values(by=[c for c in dfc.columns if c!=pk]).drop_duplicates(subset=[pk], keep="first")
        dropped_pk_dups = before - len(dfc)
    else:
        cand = [c for c in [roles.get("url_col"), roles.get("title_col")] if c in dfc.columns]
        if cand:
            before = len(dfc)
            dfc = dfc.sort_values(by=cand).drop_duplicates(subset=cand, keep="first")
            dropped_pk_dups = before - len(dfc)

    tcol = roles.get("title_col")
    removed_short_title = 0
    if tcol and tcol in dfc.columns:
        minlen = int(cfg["validity"]["min_title_len"])
        mask = dfc[tcol].astype(str).str.len() >= minlen
        removed_short_title = int((~mask).sum())
        dfc = dfc[mask]

    removed_bad_url = 0
    if urlc and urlc in dfc.columns:
        url_re = re.compile(cfg["validity"]["url_regex"])
        mask = dfc[urlc].astype(str).str.match(url_re, na=False)
        removed_bad_url = int((~mask).sum())
        dfc = dfc[mask]

    stats = {
        "dropped_exact_duplicates": dropped_exact,
        "dropped_pk_or_key_dups": dropped_pk_dups,
        "removed_short_title": removed_short_title,
        "removed_invalid_url": removed_bad_url
    }
    return dfc, stats

def write_sqlite(df_clean, metrics, issues, sqlite_path):
    Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(sqlite_path)
    cur = con.cursor()
    ddl_path = Path("sql","ddl.sql")
    if ddl_path.exists():
        cur.executescript(ddl_path.read_text())
    now = datetime.now(timezone.utc).isoformat()
    cur.execute("INSERT INTO dq_runs(run_ts) VALUES (?)", (now,))
    run_id = cur.lastrowid
    for m in metrics:
        cur.execute("""INSERT INTO dq_metrics(run_id, metric_name, dimension, metric_value, metric_details)
                       VALUES (?,?,?,?,?)""", (run_id, m["metric_name"], m["dimension"], m["metric_value"], m["metric_details"]))
    for iss in issues:
        cur.execute("""INSERT INTO dq_issues(run_id, issue_type, sample_count, sample_examples_json)
                       VALUES (?,?,?,?)""", (run_id, iss["issue_type"], iss.get("sample_count"), iss.get("sample_examples_json")))
    cols = df_clean.columns
    col_defs = ", ".join([f'"{c}" TEXT' for c in cols])
    cur.execute(f'CREATE TABLE IF NOT EXISTS news_events_clean ({col_defs});')
    cur.execute("DELETE FROM news_events_clean;")
    con.commit()
    df_clean.to_sql("news_events_clean", con, if_exists="append", index=False)
    con.commit()
    con.close()
    return run_id

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input_dir", required=True)
    ap.add_argument("--out_dir", required=True)
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--file", default=None)
    ap.add_argument("--config", default="config.yaml")
    args = ap.parse_args()

    ensure_dirs(args.out_dir)
    cfg = load_config(args.config)
    main_file = find_main_file(args.input_dir, args.file)

    df = pd.read_csv(main_file)
    roles = infer_roles(list(df.columns), cfg)

    schema_info = {"columns": list(df.columns), "roles": roles, "n_rows": int(len(df)), "source_file": str(main_file)}
    Path(args.out_dir, "profile", "schema.json").write_text(json.dumps(schema_info, indent=2))

    profile_dataframe(df, Path(args.out_dir, "profile"))

    pre_metrics, pre_issues = dq_metrics(df, roles, cfg)
    Path(args.out_dir, "profile","dq_metrics_pre.json").write_text(json.dumps(pre_metrics, indent=2))
    Path(args.out_dir, "profile","dq_issues_pre.json").write_text(json.dumps(pre_issues, indent=2))

    df_clean, fix_stats = remediate(df, roles, cfg)
    Path(args.out_dir, "clean").mkdir(parents=True, exist_ok=True)
    df_clean.to_csv(Path(args.out_dir, "clean", "news_events_clean.csv"), index=False)
    Path(args.out_dir, "clean", "fix_stats.json").write_text(json.dumps(fix_stats, indent=2))

    post_metrics, post_issues = dq_metrics(df_clean, roles, cfg)
    Path(args.out_dir, "clean","dq_metrics_post.json").write_text(json.dumps(post_metrics, indent=2))
    Path(args.out_dir, "clean","dq_issues_post.json").write_text(json.dumps(post_issues, indent=2))

    run_id = write_sqlite(df_clean, post_metrics, post_issues, args.sqlite)
    summary = {"run_id": run_id, "records_before": int(len(df)), "records_after": int(len(df_clean)), "fix_stats": fix_stats}
    Path(args.out_dir, "clean","summary.json").write_text(json.dumps(summary, indent=2))

    print(json.dumps({"ok": True, "run_id": run_id, "summary": summary}, indent=2))

if __name__ == "__main__":
    main()
