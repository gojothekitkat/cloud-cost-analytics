#!/usr/bin/env python3
"""
Synthetic AWS Cost and Usage Report (CUR 2.0 style) generator.

Creates 12 months of DAILY billing rows plus a resource_metrics table, with
realistic waste patterns and anomalies planted for you to FIND in your analysis.

Outputs (in ./data by default):
  cur_synthetic_daily.csv   - billing line items (CUR column names, snake_case)
  resource_metrics.csv      - CPU / connections / attached flag per resource per day

NOTE: Prices are approximate on-demand rates for illustration. The data is
synthetic - say so in your README.

Usage:
  pip install pandas numpy
  python generate_cur_data.py
  python generate_cur_data.py --seed 7 --out data
"""
import argparse
import os

import numpy as np
import pandas as pd

START, END = "2025-12-01", "2026-11-30"

TEAMS = ["data-platform", "web", "mobile", "ml", "analytics"]
REGIONS = ["ap-south-1", "us-east-1"]
REGION_PREFIX = {"ap-south-1": "APS3-", "us-east-1": ""}
ACCOUNT = {"prod": "111111111111", "staging": "222222222222", "dev": "222222222222"}

EC2_RATE = {"t3.medium": 0.0416, "t3.large": 0.0832, "m5.large": 0.096,
            "m5.xlarge": 0.192, "c5.large": 0.085, "r5.large": 0.126,
            "m5.4xlarge": 0.768}
RDS_RATE = {"db.t3.medium": 0.068, "db.m5.large": 0.178, "db.r5.large": 0.240}

EBS_GB_MONTH = 0.0912
S3_GB_MONTH = 0.025
LAMBDA_PER_M_REQ = 0.20
LAMBDA_GB_SEC = 0.0000166667
CW_LOGS_GB = 0.50
NAT_HOUR = 0.056
NAT_GB = 0.056
DT_OUT_GB = 0.109


def build(seed: int):
    rng = np.random.default_rng(seed)
    D = pd.date_range(START, END, freq="D")
    n = len(D)
    weekend = (D.dayofweek >= 5).astype(float)
    # Festive-season traffic lift (Oct-Nov) for traffic-driven services
    festive = np.where(D.month.isin([10, 11]), 1.25, 1.0)
    traffic = (1 - 0.15 * weekend) * festive

    rows, metrics = [], []

    def hexid(prefix):
        return prefix + "".join(rng.choice(list("0123456789abcdef"), size=17))

    def window(start=None, end=None):
        s = pd.Timestamp(start) if start else D[0]
        e = pd.Timestamp(end) if end else D[-1]
        return ((D >= s) & (D <= e)).astype(float)

    def noise(scale=0.05):
        return rng.normal(1.0, scale, n)

    def add_cost(rid, code, family, usage_type, region, env, team,
                 usage, rate, unit):
        usage = np.clip(usage, 0, None)
        cost = usage * rate
        df = pd.DataFrame({
            "bill_billing_period_start_date": D.to_period("M").to_timestamp(),
            "line_item_usage_start_date": D,
            "line_item_usage_end_date": D + pd.Timedelta(days=1),
            "line_item_usage_account_id": ACCOUNT[env],
            "line_item_line_item_type": "Usage",
            "line_item_product_code": code,
            "product_product_family": family,
            "line_item_usage_type": REGION_PREFIX[region] + usage_type,
            "line_item_resource_id": rid,
            "line_item_usage_amount": usage.round(4),
            "pricing_unit": unit,
            "line_item_unblended_cost": cost.round(4),
            "line_item_currency_code": "USD",
            "product_region_code": region,
            "resource_tags_user_team": team,
            "resource_tags_user_environment": env,
        })
        rows.append(df[usage > 0])

    def add_metric(rid, name, values, active):
        df = pd.DataFrame({"date": D, "resource_id": rid,
                           "metric_name": name,
                           "metric_value": np.round(values, 2)})
        metrics.append(df[active > 0])

    def pick_region():
        return rng.choice(REGIONS, p=[0.8, 0.2])

    # ------------------------------------------------------------------ EC2
    def ec2(env, team, itype, cpu, start=None, end=None, region=None,
            ebs_gb=None):
        region = region or pick_region()
        rid = hexid("i-0")
        act = window(start, end)
        add_cost(rid, "AmazonEC2", "Compute Instance", f"BoxUsage:{itype}",
                 region, env, team, 24 * act, EC2_RATE[itype], "Hrs")
        add_metric(rid, "CPUUtilization", cpu, act)
        if ebs_gb:
            vid = hexid("vol-0")
            add_cost(vid, "AmazonEC2", "Storage", "EBS:VolumeUsage.gp3",
                     region, env, team, ebs_gb / 30 * act,
                     EBS_GB_MONTH, "GB-Mo")
            add_metric(vid, "Attached", np.ones(n), act)

    for team in TEAMS:
        for _ in range(rng.integers(2, 4)):  # prod
            base = rng.uniform(35, 65)
            cpu = base * (1 - 0.2 * weekend) * noise(0.08)
            late = rng.random() < 0.3
            start = D[int(rng.integers(30, 240))] if late else None
            ec2("prod", team,
                rng.choice(["m5.large", "m5.xlarge", "c5.large", "r5.large"]),
                cpu, start=start, ebs_gb=int(rng.choice([100, 200, 500])))
        for _ in range(rng.integers(1, 3)):  # dev: left running on weekends
            cpu = np.where(weekend > 0, rng.uniform(1, 3, n),
                           rng.uniform(15, 30, n))
            ec2("dev", team, rng.choice(["t3.large", "m5.large"]), cpu,
                ebs_gb=100)
    for team in ["web", "data-platform"]:  # staging
        cpu = rng.uniform(10, 25, n) * (1 - 0.7 * weekend)
        ec2("staging", team, "m5.large", cpu, ebs_gb=100)

    # PLANTED: forgotten dev instances (running 24x7, CPU ~1-2%)
    for team, start in [("ml", "2026-01-15"), ("analytics", "2026-03-01"),
                        ("mobile", "2026-02-10")]:
        ec2("dev", team, "m5.xlarge", rng.uniform(0.5, 2.0, n),
            start=start, ebs_gb=300)

    # PLANTED: forgotten batch cluster (8 x m5.4xlarge for 6 days in July)
    for _ in range(8):
        ec2("prod", "ml", "m5.4xlarge", rng.uniform(5, 15, n),
            start="2026-07-09", end="2026-07-14", region="ap-south-1")

    # PLANTED: orphaned (unattached) EBS volumes
    for _ in range(6):
        vid = hexid("vol-0")
        start = D[int(rng.integers(0, 200))]
        gb = int(rng.choice([200, 500, 1000]))
        act = window(start)
        team = rng.choice(TEAMS)
        add_cost(vid, "AmazonEC2", "Storage", "EBS:VolumeUsage.gp3",
                 "ap-south-1", "dev", team, gb / 30 * act,
                 EBS_GB_MONTH, "GB-Mo")
        add_metric(vid, "Attached", np.zeros(n), act)

    # ------------------------------------------------------------------ RDS
    def rds(env, team, itype, conns, start=None):
        region = pick_region()
        rid = f"db-{hexid('')[:12].upper()}"
        act = window(start)
        add_cost(rid, "AmazonRDS", "Database Instance",
                 f"InstanceUsage:{itype}", region, env, team,
                 24 * act, RDS_RATE[itype], "Hrs")
        add_metric(rid, "DatabaseConnections", conns, act)

    for team in ["web", "data-platform", "mobile"]:
        rds("prod", team, rng.choice(["db.m5.large", "db.r5.large"]),
            rng.uniform(40, 120, n) * (1 - 0.3 * weekend))
    for team in ["analytics", "ml"]:
        rds("dev", team, "db.t3.medium",
            np.where(weekend > 0, rng.integers(0, 2, n),
                     rng.integers(3, 10, n)).astype(float))
    # PLANTED: idle dev database (zero connections the whole time)
    rds("dev", "ml", "db.m5.large", np.zeros(n), start="2026-02-20")

    # ------------------------------------------------------------------- S3
    def s3(name, env, team, gb0, daily_growth):
        gb = gb0 * np.cumprod(np.full(n, 1 + daily_growth))
        add_cost(name, "AmazonS3", "Storage", "TimedStorage-ByteHrs",
                 "ap-south-1", env, team, gb / 30, S3_GB_MONTH, "GB-Mo")

    for team in TEAMS:
        s3(f"{team}-data-lake", "prod", team,
           float(rng.integers(500, 4000)), 0.003)
    # PLANTED: logs bucket with no lifecycle policy (fast growth)
    s3("app-logs-archive", "prod", "web", 800, 0.012)
    # PLANTED: forgotten test export bucket (static, large)
    s3("tmp-test-exports", "dev", "analytics", 1800, 0.0)

    # --------------------------------------------------------------- Lambda
    for team in TEAMS:
        fn = f"fn-{team}-processor"
        req = rng.uniform(0.2e6, 3e6) * traffic * noise(0.1)
        gbs = rng.uniform(4e4, 3e5) * traffic * noise(0.1)
        if team == "mobile":  # PLANTED: runaway invocations
            spike = np.where((D >= "2026-05-14") & (D <= "2026-05-15"), 60, 1)
            req, gbs = req * spike, gbs * spike
        add_cost(fn, "AWSLambda", "Serverless", "Request", "ap-south-1",
                 "prod", team, req / 1e6, LAMBDA_PER_M_REQ, "Requests (M)")
        add_cost(fn, "AWSLambda", "Serverless", "Lambda-GB-Second",
                 "ap-south-1", "prod", team, gbs, LAMBDA_GB_SEC, "GB-Seconds")

    # ----------------------------------------------------------- CloudWatch
    for team in ["web", "data-platform", "mobile"]:
        gb = rng.uniform(5, 30) * traffic * noise(0.1)
        if team == "web":  # PLANTED: log explosion (debug logging left on)
            gb = gb * np.where((D >= "2026-10-07") & (D <= "2026-10-11"),
                               12, 1)
        add_cost(f"/aws/app/{team}", "AmazonCloudWatch", "Logs",
                 "DataProcessing-Bytes", "ap-south-1", "prod", team,
                 gb, CW_LOGS_GB, "GB")

    # ------------------------------------------------- NAT + data transfer
    for env, team, gb0 in [("prod", "web", 220), ("prod", "data-platform", 120),
                           ("dev", "analytics", 20)]:
        rid = hexid("nat-0")
        gb = gb0 * traffic * noise(0.12)
        if env == "prod" and team == "web":  # PLANTED: NAT data spike
            gb = gb * np.where((D >= "2026-09-03") & (D <= "2026-09-05"), 8, 1)
        add_cost(rid, "AmazonEC2", "NAT Gateway", "NatGateway-Hours",
                 "ap-south-1", env, team, np.full(n, 24.0), NAT_HOUR, "Hrs")
        add_cost(rid, "AmazonEC2", "NAT Gateway", "NatGateway-Bytes",
                 "ap-south-1", env, team, gb, NAT_GB, "GB")

    for region in REGIONS:
        gb = (rng.uniform(80, 300) if region == "ap-south-1" else 40) \
            * traffic * noise(0.1)
        add_cost(f"alb-prod-{region}", "AWSDataTransfer", "Data Transfer",
                 "DataTransfer-Out-Bytes", region, "prod", "web",
                 gb, DT_OUT_GB, "GB")

    cur = pd.concat(rows, ignore_index=True)

    # Realistic mess: ~8% of resources have no tags (untagged spend)
    rids = cur["line_item_resource_id"].unique()
    untagged = rng.choice(rids, size=int(len(rids) * 0.08), replace=False)
    m = cur["line_item_resource_id"].isin(untagged)
    cur.loc[m, ["resource_tags_user_team",
                "resource_tags_user_environment"]] = np.nan

    cur = cur.sort_values(["line_item_usage_start_date",
                           "line_item_product_code",
                           "line_item_resource_id"]).reset_index(drop=True)
    met = pd.concat(metrics, ignore_index=True)
    return cur, met


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="data")
    args = ap.parse_args()

    cur, met = build(args.seed)
    os.makedirs(args.out, exist_ok=True)
    cur.to_csv(os.path.join(args.out, "cur_synthetic_daily.csv"), index=False)
    met.to_csv(os.path.join(args.out, "resource_metrics.csv"), index=False)

    print(f"cur_synthetic_daily.csv : {len(cur):,} rows")
    print(f"resource_metrics.csv    : {len(met):,} rows")
    print(f"Total 12-month spend    : ${cur['line_item_unblended_cost'].sum():,.0f}")
    print("\nMonthly spend:")
    print(cur.groupby(cur["bill_billing_period_start_date"].dt.strftime("%Y-%m"))
          ["line_item_unblended_cost"].sum().round(0).to_string())
    print("\nSpend by service / family:")
    print(cur.groupby(["line_item_product_code", "product_product_family"])
          ["line_item_unblended_cost"].sum().sort_values(ascending=False)
          .round(0).to_string())


if __name__ == "__main__":
    main()
