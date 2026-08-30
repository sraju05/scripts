import os
import requests
import sys
import argparse

GRAPHQL_URL = "https://api.newrelic.com/graphql"

def run_nerdgraph(query, variables=None, api_key=None):
    headers = {
        "Content-Type": "application/json",
        "API-Key": api_key
    }
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
        
    response = requests.post(GRAPHQL_URL, json=payload, headers=headers)
    if response.status_code != 200:
        print(f"HTTP Error {response.status_code}: {response.text}")
        sys.exit(1)
        
    result = response.json()
    if "errors" in result:
        print(f"NerdGraph Error: {result['errors']}")
        sys.exit(1)
        
    return result.get("data", {})

def main():
    parser = argparse.ArgumentParser(
        description="Migrate and recreate authorization grants from an old New Relic authentication domain to an empty new authentication domain.",
        epilog="Prerequisites (Environment Variables):\n"
               "  Before running this script, you must set the following environment variables in your shell:\n\n"
               "    export USER_API_KEY='your_new_relic_user_api_key'\n"
               "    export ORGANIZATION_ID='your_new_relic_organization_id'\n"
               "    export OLD_AUTH_DOMAIN_ID='your_old_authentication_domain_id'\n"
               "    export NEW_AUTH_DOMAIN_ID='your_new_authentication_domain_id'\n",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--dry-run", 
        action="store_true", 
        help="Simulate the migration process and print actions without making any actual changes to the production environment."
    )
    args = parser.parse_args()
    dry_run = args.dry_run

    # Load and validate environment variables
    user_api_key = os.getenv("USER_API_KEY")
    organization_id = os.getenv("ORGANIZATION_ID")
    old_auth_domain_id = os.getenv("OLD_AUTH_DOMAIN_ID")
    new_auth_domain_id = os.getenv("NEW_AUTH_DOMAIN_ID")

    missing_vars = []
    if not user_api_key: missing_vars.append("USER_API_KEY")
    if not organization_id: missing_vars.append("ORGANIZATION_ID")
    if not old_auth_domain_id: missing_vars.append("OLD_AUTH_DOMAIN_ID")
    if not new_auth_domain_id: missing_vars.append("NEW_AUTH_DOMAIN_ID")

    if missing_vars:
        print(f"Error: Missing required environment variable(s): {', '.join(missing_vars)}")
        print("Please set them before running the script. Use --help for usage details.")
        sys.exit(1)

    if dry_run:
        print("=== DRY RUN MODE ENABLED: No changes will be written to the environment. ===")

    # 1. Query groups in both Old and New Auth Domains using [ID!]! for authenticationDomains(id:)
    groups_query = """
    query($oldDomainId: [ID!]!, $newDomainId: [ID!]!) {
      oldDomain: actor {
        organization {
          userManagement {
            authenticationDomains(id: $oldDomainId) {
              authenticationDomains {
                groups {
                  groups {
                    id
                    displayName
                  }
                }
              }
            }
          }
        }
      }
      newDomain: actor {
        organization {
          userManagement {
            authenticationDomains(id: $newDomainId) {
              authenticationDomains {
                groups {
                  groups {
                    id
                    displayName
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    
    data = run_nerdgraph(groups_query, {
        "oldDomainId": [old_auth_domain_id],
        "newDomainId": [new_auth_domain_id]
    }, api_key=user_api_key)
    
    try:
        old_groups_list = data["oldDomain"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"][0]["groups"]["groups"]
        new_groups_list = data["newDomain"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"][0]["groups"]["groups"]
    except (KeyError, IndexError, TypeError) as e:
        print(f"Error parsing groups response: {e}")
        sys.exit(1)
        
    new_group_map = {g["displayName"]: g["id"] for g in new_groups_list}
    old_to_new_group_mapping = {}
    
    for og in old_groups_list:
        og_name = og["displayName"]
        og_id = og["id"]
        if og_name not in new_group_map:
            print(f"Error: Group '{og_name}' (ID: {og_id}) from the old auth domain is not present in the new auth domain. Aborting.")
            sys.exit(1)
        old_to_new_group_mapping[og_id] = new_group_map[og_name]

    print("Validation successful: All groups from the old domain exist in the new domain.")

    # Shared grants query for both old and new domain checks
    grants_query = """
    query($orgId: ID!, $authDomainId: ID!, $cursor: String) {
      customerAdministration {
        grants(
          filter: {organizationId: {eq: $orgId}, authenticationDomainId: {eq: $authDomainId}}
          cursor: $cursor
        ) {
          nextCursor
          items {
            role {
              id
            }
            group {
              id
            }
            scope {
              type
              id
            }
            dataAccessPolicy {
              id
            }
          }
        }
      }
    }
    """

    # 2. Check that the new auth domain does not contain any grants
    new_domain_check_res = run_nerdgraph(grants_query, {
        "orgId": organization_id,
        "authDomainId": new_auth_domain_id,
        "cursor": None
    }, api_key=user_api_key)
    new_domain_grants = new_domain_check_res.get("customerAdministration", {}).get("grants", {}).get("items", [])
    if len(new_domain_grants) > 0:
        print(f"Error: The new auth domain (ID: {new_auth_domain_id}) already contains {len(new_domain_grants)} grant(s). It must be completely empty before migration. Aborting.")
        sys.exit(1)

    print("Validation successful: The new auth domain is empty of any grants.")

    # 3. Query grants from the Old Auth Domain with pagination
    grants = []
    cursor = None
    while True:
        res = run_nerdgraph(grants_query, {
            "orgId": organization_id,
            "authDomainId": old_auth_domain_id,
            "cursor": cursor
        }, api_key=user_api_key)
        
        grants_data = res.get("customerAdministration", {}).get("grants", {})
        items = grants_data.get("items", [])
        grants.extend(items)
        
        cursor = grants_data.get("nextCursor")
        if not cursor:
            break

    print(f"Retrieved {len(grants)} grants from the old auth domain.")

    # 4. Recreate grants in the new domain (with dry-run support)
    mutation_account = """
    mutation($accountId: Int!, $roleId: ID!, $groupId: ID!, $dataAccessPolicyId: ID) {
      authorizationManagementGrantAccess(
        grantAccessOptions: {
          accountAccessGrants: {
            accountId: $accountId,
            roleId: $roleId,
            dataAccessPolicyId: $dataAccessPolicyId
          },
          groupId: $groupId
        }
      ) {
        accessGrants {
          id
        }
        roles {
          name
        }
      }
    }
    """

    mutation_org = """
    mutation($roleId: ID!, $groupId: ID!) {
      authorizationManagementGrantAccess(
        grantAccessOptions: {
          organizationAccessGrants: {
            roleId: $roleId
          },
          groupId: $groupId
        }
      ) {
        accessGrants {
          id
        }
        roles {
          name
        }
      }
    }
    """

    mutation_group = """
    mutation($targetGroupId: ID!, $roleId: ID!, $groupId: ID!) {
      authorizationManagementGrantAccess(
        grantAccessOptions: {
          groupAccessGrants: {
            groupId: $targetGroupId,
            roleId: $roleId
          },
          groupId: $groupId
        }
      ) {
        accessGrants {
          id
        }
        roles {
          name
        }
      }
    }
    """

    for grant in grants:
        old_group_id = grant.get("group", {}).get("id")
        role_id = grant.get("role", {}).get("id")
        scope = grant.get("scope", {})
        scope_type = scope.get("type")
        scope_target_id = scope.get("id")
        data_access_policy = grant.get("dataAccessPolicy")
        data_access_policy_id = data_access_policy.get("id") if data_access_policy else None
        
        new_group_id = old_to_new_group_mapping.get(old_group_id)
        if not new_group_id:
            print(f"Warning: Could not map old group ID {old_group_id}. Skipping.")
            continue
            
        if scope_type == "ACCOUNT":
            if not scope_target_id:
                print("Warning: Account-scoped grant is missing scope ID. Skipping.")
                continue
            
            variables = {
                "accountId": int(scope_target_id),
                "roleId": role_id,
                "groupId": new_group_id
            }
            if data_access_policy_id:
                variables["dataAccessPolicyId"] = data_access_policy_id
                
            if dry_run:
                print(f"[DRY RUN] Would create ACCOUNT grant for Group ID {new_group_id}, Role ID {role_id}, Account ID {scope_target_id} (Data Access Policy ID: {data_access_policy_id})")
            else:
                run_nerdgraph(mutation_account, variables, api_key=user_api_key)
                print(f"Recreated ACCOUNT grant for Group ID {new_group_id}, Role ID {role_id}, Account ID {scope_target_id} (Data Access Policy ID: {data_access_policy_id})")
            
        elif scope_type == "ORGANIZATION":
            variables = {
                "roleId": role_id,
                "groupId": new_group_id
            }
            if dry_run:
                print(f"[DRY RUN] Would create ORGANIZATION grant for Group ID {new_group_id}, Role ID {role_id}")
            else:
                run_nerdgraph(mutation_org, variables, api_key=user_api_key)
                print(f"Recreated ORGANIZATION grant for Group ID {new_group_id}, Role ID {role_id}")
            
        elif scope_type == "GROUP":
            target_group_id = old_to_new_group_mapping.get(scope_target_id, scope_target_id)
            if not target_group_id:
                target_group_id = new_group_id
                
            variables = {
                "targetGroupId": target_group_id,
                "roleId": role_id,
                "groupId": new_group_id
            }
            if dry_run:
                print(f"[DRY RUN] Would create GROUP grant for Group ID {new_group_id}, Role ID {role_id}, Target Group ID {target_group_id}")
            else:
                run_nerdgraph(mutation_group, variables, api_key=user_api_key)
                print(f"Recreated GROUP grant for Group ID {new_group_id}, Role ID {role_id}, Target Group ID {target_group_id}")
            
        else:
            print(f"Warning: Unknown scope type '{scope_type}'. Skipping.")

    if dry_run:
        print("Dry run completed. No changes were made to the new auth domain.")
    else:
        print("Grants migration process finished successfully.")

if __name__ == "__main__":
    main()
