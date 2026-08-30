#!/usr/bin/env python3
"""
Export and re-import New Relic access grants (Group -> Role -> Account/Org).

Behaviour:
  - Export walks actor.organization.authorizationManagement.authenticationDomains → groups → roles via NerdGraph (paginated) and writes a row per role grant. Each row carries the source
  auth domain, group id+name, role id+name+type, and scope info (ACCOUNT with account_id, or ORGANIZATION).
  - Import loads all groups in --target-auth-domain, builds a displayName → groupId map, buckets the CSV rows by source group name, then calls authorizationManagementGrantAccess once per
  matched group with all its account/org grants batched. Role IDs are reused as-is (roles are org-level so they survive a group migration). the option --source-auth-domain optional - If omitted, every row in the CSV is considered. If provided, only rows whose source_auth_domain_id matches are imported. 

Caveats:
  - Requires a User key with org-level authorization-management permissions on both source and target.
  - Group matching is strictly by displayName. Unmatched groups are listed and the run aborts unless you pass --skip-missing.
  - Re-granting a role that already exists on a group is a no-op on NerdGraph's side, so re-runs are safe.
  - Role-level pagination inside a single group is left as a TODO (groups rarely exceed the page size)

Usage:
    export NEW_RELIC_API_KEY=NRAK-...

    # Export every grant the API key can see, across all auth domains
    python nr_access_rules.py export --out grants.csv [--region us|eu]

    # Re-import grants into a target auth domain. Groups are matched by
    # displayName. Run --dry-run first.
    python nr_access_rules.py import \
        --in grants.csv \
        --target-auth-domain <NEW_AUTH_DOMAIN_ID> \
        [--source-auth-domain <OLD_AUTH_DOMAIN_ID>] \
        [--region us|eu] [--dry-run]

CSV columns:
    source_auth_domain_id, source_auth_domain_name,
    group_id, group_name,
    role_id, role_name, role_type,
    scope, account_id, organization_id
"""

import argparse
import csv
import os
import sys
import time
from collections import defaultdict

import requests

ENDPOINTS = {
    "us": "https://api.newrelic.com/graphql",
    "eu": "https://api.eu.newrelic.com/graphql",
}


def gql(endpoint, api_key, query, variables=None):
    for attempt in range(5):
        r = requests.post(
            endpoint,
            headers={"API-Key": api_key, "Content-Type": "application/json"},
            json={"query": query, "variables": variables or {}},
            timeout=60,
        )
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(f"NerdGraph errors: {body['errors']}")
        return body["data"]
    raise RuntimeError(f"NerdGraph request failed after retries: {r.status_code} {r.text}")


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #

EXPORT_QUERY = """
query($domainCursor: String, $groupCursor: String, $roleCursor: String) {
  actor {
    organization {
      authorizationManagement {
        authenticationDomains(cursor: $domainCursor) {
          nextCursor
          authenticationDomains {
            id
            name
            groups(cursor: $groupCursor) {
              nextCursor
              groups {
                id
                displayName
                roles(cursor: $roleCursor) {
                  nextCursor
                  roles {
                    roleId
                    name
                    type
                    accountId
                    organizationId
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def iter_grants(endpoint, api_key):
    domain_cursor = None
    while True:
        data = gql(endpoint, api_key, EXPORT_QUERY, {"domainCursor": domain_cursor})
        am = data["actor"]["organization"]["authorizationManagement"]["authenticationDomains"]
        for domain in am["authenticationDomains"]:
            yield from _iter_domain_groups(endpoint, api_key, domain)
        domain_cursor = am.get("nextCursor")
        if not domain_cursor:
            return


def _iter_domain_groups(endpoint, api_key, domain):
    # First page came inline; paginate the rest by re-querying with cursors.
    for group in domain["groups"]["groups"]:
        yield from _iter_group_roles(domain, group)
    group_cursor = domain["groups"].get("nextCursor")
    while group_cursor:
        data = gql(
            endpoint,
            api_key,
            EXPORT_QUERY,
            {"domainCursor": None, "groupCursor": group_cursor},
        )
        # Find the same domain in the response
        for d in data["actor"]["organization"]["authorizationManagement"]["authenticationDomains"]["authenticationDomains"]:
            if d["id"] != domain["id"]:
                continue
            for group in d["groups"]["groups"]:
                yield from _iter_group_roles(d, group)
            group_cursor = d["groups"].get("nextCursor")
            break
        else:
            group_cursor = None


def _iter_group_roles(domain, group):
    for role in group["roles"]["roles"]:
        yield _row(domain, group, role)
    # NOTE: per-group role pagination is rarely needed (groups usually have
    # well under the page size of role grants). If you hit it, re-query the
    # group node with roleCursor — left as a TODO to keep this readable.


def _row(domain, group, role):
    if role.get("accountId"):
        scope = "ACCOUNT"
    elif role.get("organizationId"):
        scope = "ORGANIZATION"
    else:
        scope = "UNKNOWN"
    return {
        "source_auth_domain_id": domain["id"],
        "source_auth_domain_name": domain["name"],
        "group_id": group["id"],
        "group_name": group["displayName"],
        "role_id": role["roleId"],
        "role_name": role["name"],
        "role_type": role.get("type") or "",
        "scope": scope,
        "account_id": role.get("accountId") or "",
        "organization_id": role.get("organizationId") or "",
    }


COLUMNS = [
    "source_auth_domain_id",
    "source_auth_domain_name",
    "group_id",
    "group_name",
    "role_id",
    "role_name",
    "role_type",
    "scope",
    "account_id",
    "organization_id",
]


def cmd_export(args):
    endpoint = ENDPOINTS[args.region]
    api_key = os.environ["NEW_RELIC_API_KEY"]
    n = 0
    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for row in iter_grants(endpoint, api_key):
            w.writerow(row)
            n += 1
    print(f"Wrote {n} grant rows -> {args.out}")


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #

GROUPS_IN_DOMAIN_QUERY = """
query($domainId: [ID!], $groupCursor: String) {
  actor {
    organization {
      authorizationManagement {
        authenticationDomains(id: $domainId) {
          authenticationDomains {
            id
            name
            groups(cursor: $groupCursor) {
              nextCursor
              groups { id displayName }
            }
          }
        }
      }
    }
  }
}
"""

GRANT_MUTATION = """
mutation(
  $groupId: ID!,
  $accountGrants: [AuthorizationManagementAccountAccessGrant!],
  $orgGrants: [AuthorizationManagementOrganizationAccessGrant!]
) {
  authorizationManagementGrantAccess(grantAccessOptions: {
    groupId: $groupId,
    accountAccessGrants: $accountGrants,
    organizationAccessGrants: $orgGrants
  }) {
    roles { roleId name accountId organizationId }
  }
}
"""


def load_target_groups(endpoint, api_key, domain_id):
    name_to_id = {}
    cursor = None
    while True:
        data = gql(
            endpoint,
            api_key,
            GROUPS_IN_DOMAIN_QUERY,
            {"domainId": [domain_id], "groupCursor": cursor},
        )
        domains = data["actor"]["organization"]["authorizationManagement"]["authenticationDomains"]["authenticationDomains"]
        if not domains:
            raise RuntimeError(f"Auth domain {domain_id} not found")
        groups = domains[0]["groups"]
        for g in groups["groups"]:
            name_to_id[g["displayName"]] = g["id"]
        cursor = groups.get("nextCursor")
        if not cursor:
            return name_to_id


def cmd_import(args):
    endpoint = ENDPOINTS[args.region]
    api_key = os.environ["NEW_RELIC_API_KEY"]

    print(f"Loading groups in target auth domain {args.target_auth_domain}...")
    target_groups = load_target_groups(endpoint, api_key, args.target_auth_domain)
    print(f"  found {len(target_groups)} groups")

    # Bucket source rows by (source_group_name)
    by_group = defaultdict(lambda: {"account": [], "org": [], "rows": []})
    with open(args.input, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if args.source_auth_domain and row["source_auth_domain_id"] != args.source_auth_domain:
                continue
            key = row["group_name"]
            grant = {"roleId": row["role_id"]}
            if row["scope"] == "ACCOUNT" and row["account_id"]:
                by_group[key]["account"].append(
                    {"accountId": int(row["account_id"]), "roleId": row["role_id"]}
                )
            elif row["scope"] == "ORGANIZATION":
                by_group[key]["org"].append({"roleId": row["role_id"]})
            else:
                print(f"  ! skipping unscoped row: {row}", file=sys.stderr)
            by_group[key]["rows"].append(row)

    missing = [name for name in by_group if name not in target_groups]
    if missing:
        print("Groups in CSV with no match in target auth domain (by displayName):", file=sys.stderr)
        for m in missing:
            print(f"  - {m}", file=sys.stderr)
        if not args.skip_missing:
            print("Re-run with --skip-missing to proceed anyway, or fix the names.", file=sys.stderr)
            sys.exit(2)

    granted_groups = 0
    granted_roles = 0
    for source_name, bucket in by_group.items():
        target_id = target_groups.get(source_name)
        if not target_id:
            continue
        if not bucket["account"] and not bucket["org"]:
            continue
        if args.dry_run:
            print(f"[dry-run] {source_name} -> {target_id}: "
                  f"{len(bucket['account'])} account, {len(bucket['org'])} org grants")
            granted_roles += len(bucket["account"]) + len(bucket["org"])
            granted_groups += 1
            continue
        try:
            gql(
                endpoint,
                api_key,
                GRANT_MUTATION,
                {
                    "groupId": target_id,
                    "accountGrants": bucket["account"] or None,
                    "orgGrants": bucket["org"] or None,
                },
            )
            granted_groups += 1
            granted_roles += len(bucket["account"]) + len(bucket["org"])
            print(f"  ok  {source_name} ({len(bucket['account']) + len(bucket['org'])} grants)")
        except Exception as e:
            print(f"  ERR {source_name}: {e}", file=sys.stderr)

    verb = "would grant" if args.dry_run else "granted"
    print(f"\n{verb} {granted_roles} role(s) across {granted_groups} group(s).")


# --------------------------------------------------------------------------- #
# Inspect (preflight)
# --------------------------------------------------------------------------- #

def cmd_inspect(args):
    by_domain = defaultdict(lambda: {"name": "", "rows": 0, "groups": set(), "scopes": defaultdict(int)})
    total = 0
    with open(args.input, newline="") as f:
        for row in csv.DictReader(f):
            d = by_domain[row["source_auth_domain_id"]]
            d["name"] = row["source_auth_domain_name"]
            d["rows"] += 1
            d["groups"].add(row["group_name"])
            d["scopes"][row["scope"] or "UNKNOWN"] += 1
            total += 1

    if not by_domain:
        print("No rows found in CSV.")
        return

    domain_w = max(len(did) for did in by_domain) + 2
    name_w = max(len(d["name"]) for d in by_domain.values()) + 2
    print(f"{'auth_domain_id':<{domain_w}}{'name':<{name_w}}{'rows':>6}{'groups':>8}   scopes")
    print("-" * (domain_w + name_w + 30))
    for did, d in sorted(by_domain.items(), key=lambda kv: -kv[1]["rows"]):
        scopes = ", ".join(f"{k}={v}" for k, v in sorted(d["scopes"].items()))
        print(f"{did:<{domain_w}}{d['name']:<{name_w}}{d['rows']:>6}{len(d['groups']):>8}   {scopes}")
    print(f"\nTotal: {total} rows across {len(by_domain)} source auth domain(s).")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    pe = sub.add_parser("export", help="Export grants to CSV")
    pe.add_argument("--out", required=True)
    pe.add_argument("--region", choices=ENDPOINTS.keys(), default="us")
    pe.set_defaults(func=cmd_export)

    pn = sub.add_parser("inspect", help="Preflight: per-source-auth-domain row counts in the CSV")
    pn.add_argument("--in", dest="input", required=True)
    pn.set_defaults(func=cmd_inspect)

    pi = sub.add_parser("import", help="Re-import grants to a target auth domain")
    pi.add_argument("--in", dest="input", required=True)
    pi.add_argument("--target-auth-domain", required=True,
                    help="Auth domain ID where groups already exist on the new tenant")
    pi.add_argument("--source-auth-domain",
                    help="If set, only import rows whose source_auth_domain_id matches")
    pi.add_argument("--region", choices=ENDPOINTS.keys(), default="us")
    pi.add_argument("--dry-run", action="store_true")
    pi.add_argument("--skip-missing", action="store_true",
                    help="Proceed even if some source groups have no name match in target")
    pi.set_defaults(func=cmd_import)

    args = p.parse_args()
    if "NEW_RELIC_API_KEY" not in os.environ:
        sys.exit("NEW_RELIC_API_KEY env var is required (use a User key)")
    args.func(args)


if __name__ == "__main__":
    main()
