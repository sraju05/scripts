# New Relic Auth Domain Grants Migration Tool

A Python script to migrate and recreate authorization grants (account, organization, and group scopes) along with their data access policies from an old New Relic authentication domain to a new authentication domain using NerdGraph.

## Features

- **Automated Group Validation**: Verifies that all groups present in the old authentication domain also exist in the new domain (by display name matching) and maps their IDs.
- **Pre-flight Emptiness Check**: Ensures the target/new authentication domain has zero existing grants before proceeding, aborting if any are found.
- **Pagination Support**: Automatically pages through large sets of grants using NerdGraph cursors.
- **Multi-Scope Handling**: Recreates grants for **Account**, **Organization**, and **Group** scopes.
- **Data Access Policy Support**: Captures and applies optional `dataAccessPolicyId` for account-level access grants.
- **Dry Run Mode**: Safely test and preview all migration actions without making any mutations to your production environment.
- **Environment-Based Configuration**: Secures sensitive keys and IDs using environment variables.

---

## Prerequisites (Environment Variables)

Before running the script, you must configure the following environment variables in your terminal session:

```bash
export USER_API_KEY='your_new_relic_user_api_key'
export ORGANIZATION_ID='your_new_relic_organization_id'
export OLD_AUTH_DOMAIN_ID='your_old_authentication_domain_id'
export NEW_AUTH_DOMAIN_ID='your_new_authentication_domain_id'

Installation
Place the script (grantsMigration.py) in your project directory.

Ensure you have Python 3 installed.

Install the required requests dependency:

Bash
pip install requests
Usage
1. Run a Dry Run (Recommended First Step)
Simulate the migration process to inspect what grants would be created without making any changes to your New Relic account:

Bash
python3 grantsMigration.py --dry-run
2. Run the Actual Migration
Once you have verified the dry run output and ensured the new domain is completely empty:

Bash
python3 grantsMigration.py
3. View Help Instructions
For information on options and requirements directly from the command line:

Bash
python3 grantsMigration.py --help
Safety & Abort Safeguards
The script will safely abort execution under the following conditions:

Any required environment variable is missing.

A group found in the old authentication domain cannot be matched by name in the new authentication domain.

The new authentication domain already contains one or more existing grants.

=========================================================================================
# Helper script

## replicateGroups.py

This script would replicate the groups from the source domain to destination auth domain
