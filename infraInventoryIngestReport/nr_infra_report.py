#!/usr/bin/env python3
"""Infrastructure inventory and ingest report across New Relic accounts.

Input CSV columns: account_id, api_key[, region]   (region: US (default) or EU)
Outputs (in --out-dir):
  infra_inventory.csv  one row per infrastructure entity
  infra_ingest.csv     ingest per account (NrConsumption + estimated bytes by event type)
  infra_summary.csv    one row per account: entity counts by type and total GB
  errors.csv           accounts/queries that failed

Usage: python3 nr_infra_report.py accounts.csv --days 30 --out-dir ./out
"""
import argparse
import csv
import json
import os
import re
import sys
import time

import requests

ENDPOINTS = {
    "US": "https://api.newrelic.com/graphql",
    "EU": "https://api.eu.newrelic.com/graphql",
}

# Event types that carry infrastructure agent data; adjust as needed.
INFRA_EVENT_TYPES = [
    "SystemSample", "ProcessSample", "NetworkSample", "StorageSample",
    "ContainerSample", "InfrastructureEvent",
]

# NrConsumption usage metrics that make up infrastructure billing.
INFRA_USAGE_METRICS = ("InfraHostBytes", "InfraProcessBytes", "InfraIntegrationBytes")

# On-prem = infra-agent HOST entities with no cloud markers. Adjust to the customer's tagging.
CLOUD_TAG_PREFIXES = ("aws", "azure", "gcp", "gce", "cloud", "ec2")
CLOUD_TAG_EXACT = ("instanceid", "regionname", "subscriptionid")
# instanceType is set on every host (e.g. VMware), so judge it by value: Azure sizes
# (Standard_D4_v5) and AWS types (m5.xlarge). Kernel names like 5.15.0-1052-azure also mark cloud.
CLOUD_INSTANCE_TYPE = re.compile(r"^(Standard_|Basic_)|^[a-z]\d[a-z]*\.[a-z0-9]+$", re.I)
CLOUD_KERNEL = re.compile(r"-(azure|aws|gcp|gke)\b", re.I)


def is_cloud(tags):
    for t in tags or []:
        k = t["key"].lower()
        vals = t.get("values") or []
        if k.startswith(CLOUD_TAG_PREFIXES) or k in CLOUD_TAG_EXACT:
            return True
        if k == "instancetype" and any(CLOUD_INSTANCE_TYPE.search(v) for v in vals):
            return True
        if k == "kernelversion" and any(CLOUD_KERNEL.search(v) for v in vals):
            return True
    return False

ENTITY_QUERY = """
query($q: String!, $cursor: String) {
  actor {
    entitySearch(query: $q) {
      results(cursor: $cursor) {
        nextCursor
        entities {
          guid name type entityType domain
          reporting
          tags { key values }
        }
      }
    }
  }
}"""

NRQL_QUERY = """
query($id: Int!, $nrql: Nrql!) {
  actor { account(id: $id) { nrql(query: $nrql, timeout: 120) { results } } }
}"""


def gql(url, api_key, query, variables, retries=4):
    """POST a GraphQL query with retry/backoff; raises RuntimeError on failure."""
    headers = {"API-Key": api_key, "Content-Type": "application/json"}
    for attempt in range(retries):
        try:
            r = requests.post(url, headers=headers, timeout=150,
                              json={"query": query, "variables": variables})
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.RequestException(f"HTTP {r.status_code}")
            r.raise_for_status()
            body = r.json()
            if body.get("errors"):
                raise RuntimeError(json.dumps(body["errors"])[:500])
            return body["data"]
        except requests.RequestException as e:
            if attempt == retries - 1:
                raise RuntimeError(str(e))
            time.sleep(2 ** attempt)


def nrql(url, key, account_id, query):
    data = gql(url, key, NRQL_QUERY, {"id": account_id, "nrql": query})
    return data["actor"]["account"]["nrql"]["results"]


def get_inventory(url, key, account_id):
    entities, cursor = [], None
    q = f"accountId = {account_id} AND domain = 'INFRA' AND type = 'HOST'"
    while True:
        data = gql(url, key, ENTITY_QUERY, {"q": q, "cursor": cursor})
        res = data["actor"]["entitySearch"]["results"]
        entities.extend(res["entities"])
        cursor = res["nextCursor"]
        if not cursor:
            return entities


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input_csv")
    ap.add_argument("--days", type=int, default=30, help="ingest lookback window")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--include-cloud", action="store_true",
                    help="include cloud-hosted entities (default: on-prem hosts only)")
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    since = f"SINCE {args.days} days ago"

    inventory, ingest, summary, errors = [], [], [], []

    with open(args.input_csv, newline="") as f:
        rows = list(csv.DictReader(f))

    for row in rows:
        acct = int(row["account_id"].strip())
        key = row["api_key"].strip()
        url = ENDPOINTS[(row.get("region") or "US").strip().upper()]
        print(f"Account {acct} ...", file=sys.stderr)
        type_counts, total_gb, guids, names = {}, 0.0, [], []

        # Inventory
        try:
            found = get_inventory(url, key, acct)
            skipped = 0 if args.include_cloud else sum(1 for e in found if is_cloud(e.get("tags")))
            print(f"  {len(found)} HOST entities found, {skipped} filtered as cloud", file=sys.stderr)
            hits = {}
            for e in found:
                for t in e.get("tags") or []:
                    k = t["key"].lower()
                    if k.startswith(CLOUD_TAG_PREFIXES) or k in CLOUD_TAG_EXACT:
                        hits[t["key"]] = hits.get(t["key"], 0) + 1
            top = sorted(hits.items(), key=lambda kv: -kv[1])[:10]
            print(f"  cloud-marker tags seen: {top}", file=sys.stderr)
            for e in found:
                if is_cloud(e.get("tags")) and not args.include_cloud:
                    continue
                inventory.append({
                    "account_id": acct, "guid": e["guid"], "name": e["name"],
                    "type": e["type"], "entity_type": e["entityType"],
                    "reporting": e.get("reporting"),
                    "tags": json.dumps({t["key"]: t["values"] for t in e.get("tags") or []}),
                })
                type_counts[e["type"]] = type_counts.get(e["type"], 0) + 1
                guids.append(e["guid"])
                names.append(e["name"])
        except RuntimeError as ex:
            errors.append({"account_id": acct, "step": "inventory", "error": str(ex)})

        # Billing-grade consumption is account-wide and can't be split into on-prem, so it is
        # only reported for the all-hosts (--include-cloud) run, limited to the infra metrics.
        if args.include_cloud:
            try:
                metrics = ", ".join(f"'{m}'" for m in INFRA_USAGE_METRICS)
                q = ("SELECT sum(GigabytesIngested) AS gb FROM NrConsumption "
                     f"WHERE usageMetric IN ({metrics}) "
                     f"FACET productLine, usageMetric {since} LIMIT MAX")
                for r in nrql(url, key, acct, q):
                    product_line, usage_metric = r["facet"]  # multi-facet -> list
                    ingest.append({
                        "account_id": acct, "source": "NrConsumption",
                        "product_line": product_line,
                        "name": usage_metric, "gb": r.get("gb"),
                    })
            except RuntimeError as ex:
                errors.append({"account_id": acct, "step": "NrConsumption", "error": str(ex)})

        # Estimated bytes by infra event type (estimate, not billing)
        try:
            # Scope by the inventory's GUIDs (exact), in chunks to keep the NRQL short.
            chunks = [None] if args.include_cloud else [guids[i:i + 100] for i in range(0, len(guids), 100)]
            # The all-hosts query is too heavy for one pass, so slice it by day.
            windows = [since]
            if args.include_cloud:
                windows = [f"SINCE {d} days ago" + (f" UNTIL {d - 1} days ago" if d > 1 else "")
                           for d in range(args.days, 0, -1)]
            by_type = {}

            def add(results):
                for r in results:
                    by_type[r.get("facet")] = by_type.get(r.get("facet"), 0) + (r.get("gb") or 0)

            for chunk in chunks:
                scope = "" if chunk is None else \
                    "WHERE entityGuid IN (" + ",".join(f"'{g}'" for g in chunk) + ") "
                for window in windows:
                    q = ("SELECT bytecountestimate()/1e9 AS gb FROM "
                         f"{', '.join(INFRA_EVENT_TYPES)} {scope}FACET eventType() {window} LIMIT MAX")
                    try:
                        add(nrql(url, key, acct, q))
                    except RuntimeError:
                        # Slice still too heavy: retry it one event type at a time.
                        for et in INFRA_EVENT_TYPES:
                            q = ("SELECT bytecountestimate()/1e9 AS gb FROM "
                                 f"{et} {scope}FACET eventType() {window} LIMIT MAX")
                            add(nrql(url, key, acct, q))
            for name, gb in by_type.items():
                total_gb += gb
                ingest.append({
                    "account_id": acct, "source": "bytecountestimate",
                    "product_line": "Infrastructure", "name": name, "gb": gb,
                })
        except RuntimeError as ex:
            errors.append({"account_id": acct, "step": "bytecountestimate", "error": str(ex)})

        # Dimensional metrics (OTel/Prometheus/etc.) from the same hosts, matched on entityName.
        if not args.include_cloud:
            try:
                metric_gb = 0.0
                for i in range(0, len(names), 100):
                    in_list = ",".join("'" + n.replace("'", "\\'") + "'" for n in names[i:i + 100])
                    q = ("SELECT bytecountestimate()/1e9 AS gb FROM Metric "
                         f"WHERE `entity.name` IN ({in_list}) "
                         f"AND metricName NOT LIKE 'newrelic.goldenmetrics.%' {since}")  # golden metrics are derived, not billed
                    metric_gb += nrql(url, key, acct, q)[0].get("gb") or 0
                total_gb += metric_gb
                ingest.append({
                    "account_id": acct, "source": "bytecountestimate",
                    "product_line": "Infrastructure",
                    "name": "Metric (entity.name match, excl. golden)", "gb": metric_gb,
                })
            except RuntimeError as ex:
                errors.append({"account_id": acct, "step": "Metric", "error": str(ex)})

        summary.append({
            "account_id": acct, "total_entities": sum(type_counts.values()),
            "entities_by_type": json.dumps(type_counts),
            f"est_infra_gb_{args.days}d": round(total_gb, 3),
        })

    def write(name, data, fields):
        with open(os.path.join(args.out_dir, name), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(data)

    write("infra_inventory.csv", inventory,
          ["account_id", "guid", "name", "type", "entity_type", "reporting", "tags"])
    write("infra_ingest.csv", ingest,
          ["account_id", "source", "product_line", "name", "gb"])
    write("infra_summary.csv", summary,
          ["account_id", "total_entities", "entities_by_type", f"est_infra_gb_{args.days}d"])
    write("errors.csv", errors, ["account_id", "step", "error"])
    print(f"Done. {len(inventory)} entities, {len(errors)} errors. Output in {args.out_dir}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
