# Export / Import Access Grants

Two helper scripts for migrating **groups** and **access grants** (Group → Role → Account/Org) between New Relic authentication domains via NerdGraph.

| Script | Purpose |
|---|---|
| `nr_groups.py` | Export groups from one auth domain and re-create them in another |
| `nr_access_rules.py` | Export access grants and re-import them onto groups in the new auth domain |

The scripts are CSV-driven so the export and import steps can run at different times, be reviewed, edited, or replayed.

---

## Prerequisites

- Python 3.8+
- `pip install requests`
- A **New Relic User key** with org-level user-management and authorization-management permissions on both the source and target orgs/auth domains.

```bash
export NEW_RELIC_API_KEY=NRAK-...
```

Both scripts accept `--region us|eu` (default `us`).

---

## End-to-end migration workflow

```text
┌─ source auth domain ─┐                      ┌─ target auth domain ─┐
│  groups + grants     │                      │  empty / IdP-managed │
└──────────┬───────────┘                      └──────────▲───────────┘
           │                                             │
   1. nr_groups.py export      ────────────►   2. nr_groups.py import
                                                         │
   3. nr_access_rules.py export ──────────►    4. nr_access_rules.py import
```

1. Export groups from the source.
2. Recreate them on the target (or have your IdP/SCIM provision them).
3. Export grants from the source.
4. Re-apply grants to the recreated groups on the target.

Groups are matched between source and target by **`displayName`**, so keep names identical across the migration.

---

## `nr_groups.py`

Manages group creation only. Group **membership** is owned by your IdP/SCIM connection, not NerdGraph — re-creating a group does not bring users along.

### Commands

```bash
# Export groups from a source auth domain to CSV
python nr_groups.py export \
    --source-auth-domain <OLD_AUTH_DOMAIN_ID> \
    --out groups.csv

# Recreate groups on a target auth domain (idempotent: skips names that already exist)
python nr_groups.py import \
    --in groups.csv \
    --target-auth-domain <NEW_AUTH_DOMAIN_ID> \
    --dry-run

# Export + import in one shot
python nr_groups.py copy \
    --source-auth-domain <OLD> \
    --target-auth-domain <NEW> \
    --out groups.csv \
    --dry-run
```

### CSV columns

```
source_auth_domain_id, source_auth_domain_name, group_id, group_name
```

### Caveats

- **IdP-managed target auth domains will reject group creation** with `group must be created via idp`. In that case, create the groups in your IdP (Okta / Azure AD / etc.) and let SCIM provision them, or use a manual auth domain as the target.
- `import` skips any name already present in the target domain — re-runs are safe.

---

## `nr_access_rules.py`

Exports and re-imports access grants — i.e. the (Group, Role, Account|Org) tuples that wire up permissions.

### Commands

```bash
# Export every grant the API key can see, across all auth domains in the org
python nr_access_rules.py export --out grants.csv

# Preflight: print a per-source-auth-domain breakdown of the CSV
# (no API calls — purely reads the file so you can pick the right ID)
python nr_access_rules.py inspect --in grants.csv

# Re-import grants. Run --dry-run first.
python nr_access_rules.py import \
    --in grants.csv \
    --target-auth-domain <NEW_AUTH_DOMAIN_ID> \
    --source-auth-domain <OLD_AUTH_DOMAIN_ID> \
    --dry-run
```

### CSV columns

```
source_auth_domain_id, source_auth_domain_name,
group_id, group_name,
role_id, role_name, role_type,
scope, account_id, organization_id
```

`scope` is `ACCOUNT` (with `account_id`) or `ORGANIZATION`.

### Flags

| Flag | Required | Notes |
|---|---|---|
| `--in` | yes | Path to the CSV produced by `export` |
| `--target-auth-domain` | yes | Auth domain ID where the recreated groups live |
| `--source-auth-domain` | no | Filter the CSV to one source auth domain — recommended whenever your export covers multiple domains |
| `--region` | no | `us` (default) or `eu` |
| `--dry-run` | no | Print intended grants without calling the mutation |
| `--skip-missing` | no | Proceed even if some source groups have no name match in the target |

### Inspect output

```text
auth_domain_id    name                rows  groups   scopes
--------------------------------------------------------------------
7654321           Acme Prod (old)      243      37   ACCOUNT=210, ORGANIZATION=33
9988776           Acme Sandbox          18       4   ACCOUNT=18

Total: 261 rows across 2 source auth domain(s).
```

Use the `auth_domain_id` from the row you want as `--source-auth-domain`.

### Caveats

- Group matching is by **`displayName`**. Unmatched groups abort the run unless `--skip-missing` is passed.
- Without `--source-auth-domain`, **every row in the CSV** is considered, and grants from different source domains can collapse onto same-named groups in the target. Filtering is strongly recommended.
- Role IDs are reused as-is — roles are org-level and survive a group migration.
- Re-granting a role that already exists on a group is a no-op on NerdGraph's side, so re-runs are safe.

---

## Recommended sequence (copy-paste)

```bash
export NEW_RELIC_API_KEY=NRAK-...

# 1. Move groups (or have your IdP do this via SCIM)
python nr_groups.py copy \
    --source-auth-domain 7654321 \
    --target-auth-domain 1234567 \
    --out groups.csv

# 2. Snapshot grants from the org
python nr_access_rules.py export --out grants.csv

# 3. Eyeball what's in the CSV and pick the right source domain
python nr_access_rules.py inspect --in grants.csv

# 4. Dry-run the import
python nr_access_rules.py import \
    --in grants.csv \
    --target-auth-domain 1234567 \
    --source-auth-domain 7654321 \
    --dry-run

# 5. Run for real
python nr_access_rules.py import \
    --in grants.csv \
    --target-auth-domain 1234567 \
    --source-auth-domain 7654321
```

---

## Troubleshooting

| Error | Likely cause |
|---|---|
| `group must be created via idp` | Target auth domain is SCIM/IdP-managed. Create groups in the IdP instead, or use a manual auth domain. |
| `Cannot query field "<X>" on type "RootMutationType"` | NerdGraph mutation name mismatch. Group lifecycle lives under `userManagement…`; grants live under `authorizationManagement…`. |
| `Auth domain <id> not found` | The User key can't see the auth domain — wrong region, wrong org, or insufficient permissions. |
| Some source groups listed as "no match in target" | Target group `displayName` differs from the source. Either rename in the target, or pass `--skip-missing` to proceed for the rest. |
