#!/usr/bin/env python3
import argparse, subprocess, sys, json
from pathlib import Path
from datetime import datetime, timezone

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input_dir", required=True)
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--out_dir", required=True)
    ap.add_argument("--file", default=None)
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    cmd = [sys.executable, "scripts/dq_pipeline.py", "--input_dir", args.input_dir, "--out_dir", args.out_dir, "--sqlite", args.sqlite]
    if args.file:
        cmd += ["--file", args.file]
    run = subprocess.run(cmd, capture_output=True, text=True)

    post_path = out / "clean" / "dq_metrics_post.json"
    alerts = []
    if post_path.exists():
        post_metrics = json.loads(post_path.read_text())
        for m in post_metrics:
            name, val = m.get("metric_name"), m.get("metric_value")
            if name == "dup_rate" and val is not None and val > 0.01:
                alerts.append(f"- High duplicate rate: {val:.3f}")
            if name == "url_valid_rate" and val is not None and val < 0.98:
                alerts.append(f"- URL validity below threshold: {val:.3f}")
            if name.startswith("completeness_") and val is not None and val < 0.95:
                alerts.append(f"- Completeness low for {name}: {val:.3f}")

    report = out / "alert_report.md"
    ts = datetime.now(timezone.utc).isoformat()
    content = f"""# DQ Monitoring Report
Timestamp: {ts}

Pipeline status code: {run.returncode}

## Alerts
{('\n'.join(alerts)) if alerts else "No alerts triggered."}
"""
    report.write_text(content)
    print(content)

if __name__ == "__main__":
    main()
