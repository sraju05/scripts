import os
import requests

# Configuration
USER_API_KEY = os.getenv("USER_API_KEY")
# Use https://api.eu.newrelic.com/graphql for EU region accounts
GRAPHQL_URL = "https://api.newrelic.com/graphql"

SOURCE_AUTH_DOMAIN_ID = os.getenv("SOURCE_AUTH_DOMAIN_ID")
TARGET_AUTH_DOMAIN_ID = os.getenv("TARGET_AUTH_DOMAIN_ID")

headers = {
    "Content-Type": "application/json",
    "API-Key": USER_API_KEY
}

def run_query(query, variables=None):
    response = requests.post(
        GRAPHQL_URL,
        json={"query": query, "variables": variables},
        headers=headers
    )
    if response.status_code != 200:
        raise Exception(f"Query failed with status code {response.status_code}: {response.text}")
    
    result = response.json()
    if "errors" in result:
        raise Exception(f"GraphQL errors occurred: {result['errors']}")
    return result.get("data")

def get_groups_for_auth_domain(auth_domain_id):
    query = """
    query($authDomainId: [ID!]!) {
      actor {
        organization {
          userManagement {
            authenticationDomains(id: $authDomainId) {
              authenticationDomains {
                groups {
                  groups {
                    displayName
                    id
                  }
                }
              }
            }
          }
        }
      }
    }
    """
    data = run_query(query, {"authDomainId": [auth_domain_id]})
    try:
        domains = data["actor"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"]
        if domains and domains[0].get("groups"):
            return domains[0]["groups"]["groups"]
    except (KeyError, TypeError, IndexError):
        pass
    return []

def create_group_in_auth_domain(auth_domain_id, display_name):
    mutation = """
    mutation($authDomainId: ID!, $displayName: String!) {
      userManagementCreateGroup(
        createGroupOptions: {
          authenticationDomainId: $authDomainId
          displayName: $displayName
        }
      ) {
        group {
          displayName
          id
        }
      }
    }
    """
    variables = {
        "authDomainId": auth_domain_id,
        "displayName": display_name
    }
    data = run_query(mutation, variables)
    try:
        return data.get("userManagementCreateGroup")
    except (KeyError, TypeError):
        return None

def main():
    print(f"Fetching groups from source authentication domain: {SOURCE_AUTH_DOMAIN_ID}")
    source_groups = get_groups_for_auth_domain(SOURCE_AUTH_DOMAIN_ID)
    print(f"Found {len(source_groups)} group(s) in source domain.")

    print(f"Fetching existing groups from target authentication domain: {TARGET_AUTH_DOMAIN_ID}")
    target_groups = get_groups_for_auth_domain(TARGET_AUTH_DOMAIN_ID)
    target_group_names = {g["displayName"] for g in target_groups}
    print(f"Found {len(target_groups)} existing group(s) in target domain.")

    for group in source_groups:
        group_name = group["displayName"]
        if group_name in target_group_names:
            print(f"[SKIP] Group '{group_name}' already exists in the target domain.")
        else:
            print(f"[CREATE] Replicating group '{group_name}' to target domain...")
            try:
                result = create_group_in_auth_domain(TARGET_AUTH_DOMAIN_ID, group_name)
                if result and result.get("group"):
                    new_group = result["group"]
                    print(f"  Successfully created group '{new_group['displayName']}' with ID: {new_group['id']}")
                else:
                    print(f"  Failed to create group '{group_name}', no group object returned.")
            except Exception as e:
                print(f"  Error creating group '{group_name}': {e}")

if __name__ == "__main__":
    main()
