#!/usr/bin/env python3
"""
Export groups from one New Relic auth domain and re-create them in another.

Behavior:
  - export pulls groups (id + displayName) from --source-auth-domain with cursor pagination and writes the CSV.                                                                            
  - import reads the CSV, fetches existing groups in --target-auth-domain, skips any name that already exists, and creates the rest in a single organizationCreateGroups mutation.         
  - copy does both with one command, optionally writing the CSV at the same time.

Caveats:
  - Groups carry only their displayName — group membership lives in your IdP/SCIM, not in NerdGraph, so re-creating the group in the new auth domain doesn't bring users along. The new    
  domain's SCIM connection has to repopulate them.                                                                                                                                       
  - The create mutation used is organizationCreateGroups. If your tenant's schema uses a different name, swap CREATE_MUTATION (the file has a comment marking it) — error from NerdGraph   
  will be unambiguous if so.                                                                                                                                                               
  - import is name-idempotent: re-running won't duplicate groups.                                                                                                                          
  - Same User key requirement and pip install requests as the previous script.

Workflow:
    export NEW_RELIC_API_KEY=NRAK-...

    # Dump groups from the source auth domain
    python nr_groups.py export \
        --source-auth-domain <OLD_AUTH_DOMAIN_ID> \
        --out groups.csv [--region us|eu]

    # Recreate them on the target auth domain (idempotent: skips existing names)
    python nr_groups.py import \
        --in groups.csv \
        --target-auth-domain <NEW_AUTH_DOMAIN_ID> \
        [--region us|eu] [--dry-run]

    # Or do both in one call
    python nr_groups.py copy \
        --source-auth-domain <OLD> --target-auth-domain <NEW> \
        [--out groups.csv] [--region us|eu] [--dry-run]

CSV columns:
    source_auth_domain_id, source_auth_domain_name, group_id, group_name
"""

import argparse
import csv
import os
import sys
import time

import requests

ENDPOINTS = {
    "us": "https://api.newrelic.com/graphql",
    "eu": "https://api.eu.newrelic.com/graphql",
}

COLUMNS = ["source_auth_domain_id", "source_auth_domain_name", "group_id", "group_name"]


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
# Read groups in a domain
# --------------------------------------------------------------------------- #

GROUPS_QUERY = """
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


def fetch_domain_with_groups(endpoint, api_key, domain_id):
    """Returns (domain_dict, [group_dicts])."""
    domain_meta = None
    groups = []
    cursor = None
    while True:
        data = gql(
            endpoint, api_key, GROUPS_QUERY,
            {"domainId": [domain_id], "groupCursor": cursor},
        )
        domains = data["actor"]["organization"]["authorizationManagement"]["authenticationDomains"]["authenticationDomains"]
        if not domains:
            raise RuntimeError(f"Auth domain {domain_id} not found or not visible to this key")
        d = domains[0]
        domain_meta = {"id": d["id"], "name": d["name"]}
        for g in d["groups"]["groups"]:
            groups.append(g)
        cursor = d["groups"].get("nextCursor")
        if not cursor:
            return domain_meta, groups


# --------------------------------------------------------------------------- #
# Create groups
# --------------------------------------------------------------------------- #
# Group lifecycle lives under the userManagement namespace (separate from
# authorizationManagement, which handles role grants).

CREATE_MUTATION = """
mutation($authDomainId: ID!, $displayName: String!) {
  userManagementCreateGroup(
    createGroupOptions: {
      authenticationDomainId: $authDomainId,
      displayName: $displayName
    }
  ) {
    group { id displayName }
  }
}
"""


def create_groups(endpoint, api_key, target_domain_id, names):
    created = []
    for name in names:
        data = gql(
            endpoint, api_key, CREATE_MUTATION,
            {"authDomainId": target_domain_id, "displayName": name},
        )
        created.append(data["userManagementCreateGroup"]["group"])
    return created


# --------------------------------------------------------------------------- #
# export / import / copy
# --------------------------------------------------------------------------- #

def write_csv(path, domain, groups):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for g in groups:
            w.writerow({
                "source_auth_domain_id": domain["id"],
                "source_auth_domain_name": domain["name"],
                "group_id": g["id"],
                "group_name": g["displayName"],
            })


def cmd_export(args):
    endpoint = ENDPOINTS[args.region]
    api_key = os.environ["NEW_RELIC_API_KEY"]
    domain, groups = fetch_domain_with_groups(endpoint, api_key, args.source_auth_domain)
    write_csv(args.out, domain, groups)
    print(f"Exported {len(groups)} group(s) from '{domain['name']}' ({domain['id']}) -> {args.out}")


def _import_names(endpoint, api_key, target_domain_id, names, dry_run):
    _, existing = fetch_domain_with_groups(endpoint, api_key, target_domain_id)
    existing_names = {g["displayName"] for g in existing}

    to_create = [n for n in names if n not in existing_names]
    skipped = [n for n in names if n in existing_names]

    for n in skipped:
        print(f"  skip '{n}' (already exists)")

    if not to_create:
        print("Nothing to create.")
        return 0

    if dry_run:
        for n in to_create:
            print(f"  [dry-run] would create '{n}'")
        return len(to_create)

    created = create_groups(endpoint, api_key, target_domain_id, to_create)
    for g in created:
        print(f"  ok   '{g['displayName']}' -> {g['id']}")
    return len(created)


def cmd_import(args):
    endpoint = ENDPOINTS[args.region]
    api_key = os.environ["NEW_RELIC_API_KEY"]
    with open(args.input, newline="") as f:
        names = [row["group_name"] for row in csv.DictReader(f) if row.get("group_name")]
    n = _import_names(endpoint, api_key, args.target_auth_domain, names, args.dry_run)
    verb = "would create" if args.dry_run else "created"
    print(f"\n{verb} {n} group(s) on auth domain {args.target_auth_domain}.")


def cmd_copy(args):
    endpoint = ENDPOINTS[args.region]
    api_key = os.environ["NEW_RELIC_API_KEY"]
    domain, groups = fetch_domain_with_groups(endpoint, api_key, args.source_auth_domain)
    print(f"Source: '{domain['name']}' ({domain['id']}) — {len(groups)} group(s)")
    if args.out:
        write_csv(args.out, domain, groups)
        print(f"Wrote CSV -> {args.out}")
    n = _import_names(endpoint, api_key, args.target_auth_domain,
                      [g["displayName"] for g in groups], args.dry_run)
    verb = "would create" if args.dry_run else "created"
    print(f"\n{verb} {n} group(s) on auth domain {args.target_auth_domain}.")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    pe = sub.add_parser("export", help="Export groups from a source auth domain")
    pe.add_argument("--source-auth-domain", required=True)
    pe.add_argument("--out", required=True)
    pe.add_argument("--region", choices=ENDPOINTS.keys(), default="us")
    pe.set_defaults(func=cmd_export)

    pi = sub.add_parser("import", help="Recreate groups on a target auth domain from CSV")
    pi.add_argument("--in", dest="input", required=True)
    pi.add_argument("--target-auth-domain", required=True)
    pi.add_argument("--region", choices=ENDPOINTS.keys(), default="us")
    pi.add_argument("--dry-run", action="store_true")
    pi.set_defaults(func=cmd_import)

    pc = sub.add_parser("copy", help="Export + import in a single run")
    pc.add_argument("--source-auth-domain", required=True)
    pc.add_argument("--target-auth-domain", required=True)
    pc.add_argument("--out", help="Optional: also drop a CSV of source groups")
    pc.add_argument("--region", choices=ENDPOINTS.keys(), default="us")
    pc.add_argument("--dry-run", action="store_true")
    pc.set_defaults(func=cmd_copy)

    args = p.parse_args()
    if "NEW_RELIC_API_KEY" not in os.environ:
        sys.exit("NEW_RELIC_API_KEY env var is required (use a User key)")
    args.func(args)


if __name__ == "__main__":
    main()
