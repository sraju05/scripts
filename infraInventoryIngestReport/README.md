# New Relic infrastructure inventory and ingest report

`nr_infra_report.py` reads a CSV of New Relic accounts and API keys. For each account it reports:

- an **inventory** of infrastructure hosts, by default only the **on-prem** ones
- the **ingest volume (GB)** those hosts produced over a lookback window

It uses NerdGraph (GraphQL) and NRQL. No MCP or other New Relic tooling is needed.

## Contents

1. [Setup](#setup)
2. [Input file](#input-file)
3. [Running the script](#running-the-script)
4. [Output files](#output-files)
5. [How on-prem is distinguished from cloud](#how-on-prem-is-distinguished-from-cloud)
6. [How ingest is calculated](#how-ingest-is-calculated)
7. [Caveats and limitations](#caveats-and-limitations)
8. [Troubleshooting](#troubleshooting)
9. [Customizing](#customizing)

## Setup

Requires Python 3 and the `requests` package. On macOS, `pip` is often not on the PATH, so use a virtual environment:

```
python3 -m venv .venv
source .venv/bin/activate
pip install requests
```

Run `source .venv/bin/activate` again in each new terminal.

## Input file

A CSV with a header row:

```
account_id,api_key,region
1234567,NRAK-xxxxxxxx,US
7654321,NRAK-xxxxxxxx,EU
```

| Column | Required | Notes |
|---|---|---|
| `account_id` | yes | Numeric New Relic account ID. |
| `api_key` | yes | A **User API key** (`NRAK-...`) that can read that account. One key may be repeated on several rows. |
| `region` | no | `US` (default) or `EU`. EU accounts must use `EU`. |

`accounts_sample.csv` is a template. Copy it to `accounts.csv` and fill it in.

**The input file contains API keys.** Do not commit it, email it, or leave it in shared folders.

## Running the script

```
python nr_infra_report.py accounts.csv --days 30 --out-dir ./out_onprem
```

| Option | Default | Meaning |
|---|---|---|
| `--days N` | 30 | Lookback window for ingest, in days. |
| `--out-dir DIR` | `.` | Where the output files are written. Created if missing. |
| `--include-cloud` | off | Report **all** hosts, not only on-prem, and add the account-wide infrastructure billing rows from `NrConsumption`. See [Modes](#modes). |

For each account the script prints progress to stderr, including how many `HOST` entities were found, how many were filtered as cloud, and which cloud-marker tags matched.

### Modes

| | Default (on-prem) | `--include-cloud` (all hosts) |
|---|---|---|
| Inventory | `HOST` entities with no cloud markers | All `HOST` entities |
| Event-type ingest (`bytecountestimate`) | Scoped to the on-prem hosts' GUIDs | Account-wide, no host filter, run day by day |
| `Metric` row | Included (on-prem hosts only) | Not included |
| `NrConsumption` rows | **Not included** | Included, limited to the three infrastructure usage metrics |

To get both views, run twice with different output folders:

```
python nr_infra_report.py accounts.csv --out-dir ./out_onprem
python nr_infra_report.py accounts.csv --include-cloud --out-dir ./out_all
```

## Output files

### `infra_inventory.csv`

One row per host.

| Column | Meaning |
|---|---|
| `account_id` | Account the host belongs to. |
| `guid` | Entity GUID. |
| `name` | Entity name. |
| `type` | Entity type (`HOST`). |
| `entity_type` | Full entity type, for example `INFRA_HOST_ENTITY`. |
| `reporting` | Whether the entity is currently reporting. Filter on `true` for live hosts. |
| `tags` | All entity tags as JSON. Use this to review why a host was classified as on-prem. |

### `infra_ingest.csv`

| Column | Meaning |
|---|---|
| `account_id` | Account. |
| `source` | `bytecountestimate` (estimated from event sizes) or `NrConsumption` (billing data). |
| `product_line` | `Infrastructure` for estimates. `DataPlatform` for `NrConsumption`. |
| `name` | Event type, usage metric, or `Metric (entity.name match, excl. golden)`. |
| `gb` | Gigabytes over the `--days` window. |

### `infra_summary.csv`

One row per account: total entities, entity counts by type (JSON), and `est_infra_gb_<days>d`, the sum of the `bytecountestimate` rows. `NrConsumption` rows are not part of that total.

### `errors.csv`

One row per failed step (`inventory`, `NrConsumption`, `bytecountestimate`, `Metric`) with the error text. A failure in one account or step does not stop the run. **Check this file after every run.** An empty inventory or ingest file usually has a matching error here.

## How on-prem is distinguished from cloud

New Relic has no on-prem flag. The script treats a host as **on-prem when none of the cloud markers below are present**. A host with any one of them is treated as cloud and excluded, unless `--include-cloud` is used.

Scope: entities with `domain = 'INFRA'` and `type = 'HOST'`.

### Cloud markers

The script checks each host's entity tags. Keys are matched case-insensitively.

**Tag keys that start with:**

| Prefix | Examples |
|---|---|
| `aws` | `awsRegion`, `aws.accountId` |
| `azure` | `azure.subscriptionId`, `azure.vmSize`, `azure.vmId` |
| `gcp` | `gcpProjectId` |
| `gce` | |
| `cloud` | `cloud.region`, `cloud.account.id`, `cloud.availability_zone` |
| `ec2` | `ec2InstanceId` |

**Exact tag keys:**

| Key | Why |
|---|---|
| `instanceId` | Set on cloud VMs. |
| `regionName` | Set on Azure VMs, including AKS nodes. |
| `subscriptionId` | Azure subscription. |

**Tag values:**

| Tag | Treated as cloud when the value matches | Examples |
|---|---|---|
| `instanceType` | `Standard_*` or `Basic_*` (Azure VM sizes) | `Standard_D4_v5` |
| `instanceType` | AWS instance-type pattern (letter, digit, optional letters, dot, size) | `m5.xlarge`, `t3.large` |
| `kernelVersion` | Ends with `-azure`, `-aws`, `-gcp` or `-gke` | `5.15.0-1052-azure` |

### Tags deliberately not treated as cloud markers

| Tag | Reason |
|---|---|
| `instanceType` (by key alone) | The infra agent sets it on **every** host. On-prem VMware hosts report `VMware, Inc. VMware Virtual Platform`. Only cloud-style **values** count. |
| `clusterName` | An on-prem Kubernetes cluster would also have it. |

### Example on-prem host

These tags have no cloud markers, so the host counts as on-prem:

```
Application_Tier, Environment, agentName, coreCount, fullHostname, host, hostStatus, hostname,
instanceType = "VMware, Inc. VMware Virtual Platform", kernelVersion = "2.6.32-...el6.x86_64",
linuxDistribution, operatingSystem, processorCount, systemMemoryBytes, ...
```

### Example cloud host that was caught late

An Azure AKS node had `regionName`, `subscriptionId`, `clusterName`, `instanceType = Standard_D4_v5` and `kernelVersion = 5.15.0-1052-azure`. It carried no `azure.*` or `cloud.*` tags, so the original rules missed it. This is why the rules above include the exact keys and the value checks.

### Validate the classification

The rules were built from one customer's tags and may miss other cloud hosts, or flag on-prem ones, in a different environment.

1. Compare the on-prem count with an independent number. For example, `FROM SystemSample SELECT uniqueCount(entityGuid) WHERE instanceType LIKE 'VMware%' SINCE 30 days ago` gave 147 against 154 in the inventory for the first account.
2. Review the `tags` column of `infra_inventory.csv` for cloud-looking `instanceType`, `kernelVersion`, hostname or region values.
3. Watch the per-account `cloud-marker tags seen` log line. A tag present on nearly every host is probably not a real cloud marker.

If a cloud host is misclassified, add its marker to `CLOUD_TAG_PREFIXES`, `CLOUD_TAG_EXACT`, `CLOUD_INSTANCE_TYPE` or `CLOUD_KERNEL` near the top of the script. Customer-specific tags (for example `environment=onprem` or `datacenter`) would be a more reliable way to identify on-prem hosts, but the script does not use them yet.

## How ingest is calculated

All figures are for the last `--days` days.

### On-prem mode (default)

1. The script collects the GUIDs and names of the on-prem hosts from the inventory.
2. It sums `bytecountestimate()/1e9` per event type for those GUIDs, in batches of 100 GUIDs per query. The event types are `SystemSample`, `ProcessSample`, `NetworkSample`, `StorageSample`, `ContainerSample` and `InfrastructureEvent`.
3. It sums `bytecountestimate()` on `Metric` where `entity.name` matches the host names. It excludes `newrelic.goldenmetrics.*` (see below). The result is one row, `Metric (entity.name match, excl. golden)`.

### `--include-cloud` mode

1. `bytecountestimate` runs over the same event types for the **whole account**, with no host filter. It runs **one day at a time** to avoid timeouts. If a day still fails, that day is retried one event type at a time.
2. `NrConsumption` rows are added for `InfraHostBytes`, `InfraProcessBytes` and `InfraIntegrationBytes`.

### Mapping between billing metrics and event types

| `NrConsumption` usage metric | Covers | Estimated by this script |
|---|---|---|
| `InfraHostBytes` | Host-level samples | `SystemSample`, `StorageSample`, `NetworkSample` |
| `InfraProcessBytes` | Process samples | `ProcessSample` |
| `InfraIntegrationBytes` | On-host integration events (MySQL, Redis, nginx, Flex, and similar) | **Not estimated** |

### Golden metrics

`newrelic.goldenmetrics.*` metrics (such as `...infra.host.cpuUsage`) are generated by New Relic from the host's samples. New Relic confirmed they are not separately charged. They are excluded from the `Metric` row so that they are not counted twice.

## Caveats and limitations

### Ingest figures are estimates, not billing

- The `bytecountestimate` rows are computed from event sizes. New Relic bills with its own method, so they will not match the invoice exactly. Label them as estimates in any report.
- `NrConsumption` is the billing-grade source, but only for the whole account (see below).

### On-prem ingest cannot come from billing data

`NrConsumption` is an account-level rollup by product line and usage metric. It has no host, entity or tag dimension, so it cannot be split into on-prem and cloud. That is why `NrConsumption` rows appear **only** with `--include-cloud`, and why on-prem ingest is estimated from raw events.

### What the on-prem ingest does NOT include

| Not counted | Detail |
|---|---|
| **On-host integration events (`InfraIntegrationBytes`)** | Events from integrations such as MySQL, Redis, nginx and Flex are not in the list of event types. If an on-prem host sends them, that volume is **missing** from the on-prem estimate. `InfraIntegrationBytes` was about 3,400 GB account-wide in the first account. Only the account-wide figure is available, from the `--include-cloud` run. |
| **Custom events and custom attributes sent from the host** | Custom event types (`CustomEventsBytes`) are not counted, even if they come from an on-prem host. |
| **Logs** | `LoggingBytes` from on-prem hosts is not counted. |
| **Application data** | APM, browser, mobile, tracing and synthetic data from those servers is not counted. This report covers infrastructure monitoring only. |
| **`Metric` data not matched on `entity.name`** | Prometheus, OpenTelemetry, StatsD and similar data is counted only when its `entity.name` equals the host's entity name. Metrics reported with a different attribute (for example a short hostname versus the FQDN) are missed. |
| **Kubernetes and cloud-integration entities** | Only `HOST` entities are inventoried. Containers, pods, clusters and cloud integrations (EC2, RDS, Azure resources) are excluded. On-prem Kubernetes nodes are inventoried as hosts, but pod and container data is not counted. |
| **`ContainerSample`** | It is queried, but it may not carry the host's `entityGuid`. If so, container data from on-prem hosts is not matched in on-prem mode. |

### Host inventory limitations

- **Stale entities.** The inventory contains every `HOST` entity New Relic still holds, not only those reporting now. Use the `reporting` column to count live hosts.
- **Expired entities.** Hosts that stopped reporting some time ago have no entity and are missing from the inventory. Their ingest is **not** in the on-prem estimate, which makes it a lower bound if on-prem hosts were decommissioned during the window. In the first account, 42.4K distinct hosts reported over 30 days, against about 1.6K per day, because cloud hosts are short-lived.
- **Misclassification.** The cloud/on-prem split is inferred from tags. See [Validate the classification](#validate-the-classification).
- **Hostname matching for `Metric`.** The `Metric` query matches on entity names, so names with unusual characters could fail to match. Single quotes are escaped.

### Operational limitations

- **Keys and access.** A key that cannot see an account returns no data for it. The account is logged to `errors.csv` where New Relic returns an error, but an empty result is not always an error.
- **Region.** EU accounts need `EU` in the `region` column.
- **Run time.** The `--include-cloud` run issues many queries (one per day per account, plus fallbacks) and can take a while on large accounts.
- **Rate limits.** The script retries failed requests with backoff (up to 4 attempts). It does not otherwise throttle.
- **Non-default data.** The script assumes standard infra agent event types and the `entity.name` attribute on `Metric`. Different agent or collector configurations may need changes.

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `pip: command not found` | Use `python3 -m pip install requests` or the virtual environment above. |
| `FileNotFoundError: accounts.csv` | The input file does not exist. Copy `accounts_sample.csv` to `accounts.csv` and fill it in, or pass the right path. |
| `infra_inventory.csv` is empty | Check `errors.csv` first. Then read the log line `N HOST entities found, M filtered as cloud`. `0 found` means the key cannot see the account, the region is wrong, or there are no `HOST` entities. `M = N` means a cloud marker is on every host. |
| All hosts filtered as cloud | A tag that is set on every host, not a real cloud marker, is matching. The `cloud-marker tags seen` log line shows which. Remove it from the marker lists. |
| Blank `product_line` or `name` columns | Old version of the script. The facet values were read from the wrong key. Use the current script. |
| `Metric` row is 0 GB | Expected if the hosts only have golden metrics. If you expect metrics, check that `entity.name` matches the inventory names. |
| Timeouts in `errors.csv` | In `--include-cloud` mode, reduce `--days` or ask for hourly slicing. In on-prem mode, reduce `--days`. |

## Customizing

Settings are constants near the top of `nr_infra_report.py`:

| Constant | Controls |
|---|---|
| `INFRA_EVENT_TYPES` | Event types included in the `bytecountestimate` rows. Add integration event types (for example `MySQLSample`) to count them. |
| `INFRA_USAGE_METRICS` | `NrConsumption` usage metrics reported with `--include-cloud`. |
| `CLOUD_TAG_PREFIXES`, `CLOUD_TAG_EXACT` | Tag keys that mark a host as cloud. |
| `CLOUD_INSTANCE_TYPE`, `CLOUD_KERNEL` | Value patterns for `instanceType` and `kernelVersion`. |
