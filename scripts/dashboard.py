#!/usr/bin/env python3
import argparse, sqlite3
from pathlib import Path
import pandas as pd
import matplotlib.pyplot as plt

def load_metrics(sqlite_path):
    con = sqlite3.connect(sqlite_path)
    m = pd.read_sql_query("SELECT * FROM dq_metrics JOIN dq_runs USING(run_id) ORDER BY run_id", con)
    con.close()
    return m

def plot_series(series, title, ylabel, outpath):
    plt.figure()
    series.plot(marker="o")
    plt.title(title)
    plt.xlabel("Metric Index")
    plt.ylabel(ylabel)
    plt.tight_layout()
    plt.savefig(outpath)
    plt.close()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--out_dir", required=True)
    args = ap.parse_args()

    Path(args.out_dir, "plots").mkdir(parents=True, exist_ok=True)
    m = load_metrics(args.sqlite)

    comp = m[m["dimension"]=="completeness"].copy()
    if not comp.empty:
        for col in comp["metric_name"].unique():
            s = comp[comp["metric_name"]==col]["metric_value"].reset_index(drop=True)
            plot_series(s, f"Completeness: {col}", "Non-null rate", Path(args.out_dir,"plots",f"completeness_{col}.png"))

    dup = m[m["metric_name"]=="dup_rate"]["metric_value"].reset_index(drop=True)
    if not dup.empty:
        plot_series(dup, "Duplicate Rate over Runs", "Rate", Path(args.out_dir,"plots","dup_rate.png"))

    tlag = m[m["metric_name"]=="timeliness_lag_p95_hours"]["metric_value"].reset_index(drop=True)
    if not tlag.empty:
        plot_series(tlag, "Timeliness Lag P95 (hours)", "Hours", Path(args.out_dir,"plots","timeliness_p95.png"))

    urlv = m[m["metric_name"]=="url_valid_rate"]["metric_value"].reset_index(drop=True)
    if not urlv.empty:
        plot_series(urlv, "URL Validity Rate", "Rate", Path(args.out_dir,"plots","url_valid_rate.png"))

if __name__ == "__main__":
    main()
