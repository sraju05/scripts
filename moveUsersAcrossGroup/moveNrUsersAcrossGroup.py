import os
import requests
import json
import sys

# --- Configuration ---
# Your New Relic User API Key should be stored in an environment variable
# for security.
API_KEY = os.getenv("NEW_RELIC_API_KEY")
GRAPHQL_URL = "https://api.newrelic.com/graphql"

# --- Helper Functions ---

def execute_graphql_query(query, variables=None):
    """
    Executes a GraphQL query or mutation against the New Relic API.

    Args:
        query (str): The GraphQL query string.
        variables (dict, optional): A dictionary of variables for the query.

    Returns:
        dict: The JSON response from the API.
    """
    if not API_KEY:
        print("Error: NEW_RELIC_API_KEY environment variable not set.")
        print("Please set it to your New Relic User API Key.")
        sys.exit(1)

    headers = {
        "Content-Type": "application/json",
        "API-Key": API_KEY,
    }
    # Note: The 'variables' parameter is kept in this function signature for
    # potential future use, but the updated script logic does not use it.
    payload = {"query": query}
    if variables:
        payload["variables"] = variables

    try:
        response = requests.post(GRAPHQL_URL, headers=headers, data=json.dumps(payload), timeout=30)
        response.raise_for_status()  # Raises an HTTPError for bad responses (4xx or 5xx)
        return response.json()
    except requests.exceptions.RequestException as e:
        print(f"An error occurred with the API request: {e}")
        if response.content:
            print(f"Response content: {response.content.decode()}")
        sys.exit(1)


def get_auth_domain_id(domain_name):
    """
    Retrieves the ID of an authentication domain by its name by fetching all domains
    and filtering locally.
    """
    print(f"Fetching authentication domains to find '{domain_name}'...")
    query = """
    query getAuthDomains {
      actor {
        organization {
          userManagement {
            authenticationDomains {
              authenticationDomains {
                id
                name
              }
            }
          }
        }
      }
    }
    """
    response = execute_graphql_query(query)
    
    try:
        domains = response["data"]["actor"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"]
        if not domains:
            print("No authentication domains found for this account.")
            return None
        
        for domain in domains:
            if domain.get("name") == domain_name:
                return domain.get("id")
        
        # If loop completes without finding a match
        return None
    except (KeyError, IndexError, TypeError):
        print("Error parsing response for authentication domains.")
        print(f"Received data: {response}")
        return None

def get_group_id(auth_domain_id, group_name):
    """
    Retrieves the ID of a group by its name within an authentication domain by
    fetching all groups and filtering locally.
    """
    print(f"Fetching groups to find '{group_name}'...")
    query = f"""
    query getGroups {{
      actor {{
        organization {{
          userManagement {{
            authenticationDomains(id: "{auth_domain_id}") {{
              authenticationDomains {{
                groups {{
                  groups {{
                    id
                    displayName
                  }}
                }}
              }}
            }}
          }}
        }}
      }}
    }}
    """
    response = execute_graphql_query(query)

    try:
        groups = response["data"]["actor"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"][0]["groups"]["groups"]
        if not groups:
            print(f"No groups found in the specified authentication domain.")
            return None

        for group in groups:
            if group.get("displayName") == group_name:
                return group.get("id")

        # If loop completes without finding a match
        return None
    except (KeyError, IndexError, TypeError):
        print(f"Error parsing response for group '{group_name}'.")
        print(f"Received data: {response}")
        return None


def get_users_in_group(auth_domain_id, group_id):
    """
    Retrieves a list of users (ID and email) from a specified group.
    """
    print(f"Fetching users from group (ID: {group_id})...")
    query = f"""
    query getUsersInGroup {{
      actor {{
        organization {{
          userManagement {{
            authenticationDomains(id: "{auth_domain_id}") {{
              authenticationDomains {{
                groups(id: "{group_id}") {{
                  groups {{
                    users {{
                      users {{
                        id
                        email
                      }}
                    }}
                  }}
                }}
              }}
            }}
          }}
        }}
      }}
    }}
    """
    response = execute_graphql_query(query)

    try:
        users = response["data"]["actor"]["organization"]["userManagement"]["authenticationDomains"]["authenticationDomains"][0]["groups"]["groups"][0]["users"]["users"]
        return [{"id": user["id"], "email": user.get("email", "N/A")} for user in users]
    except (KeyError, IndexError, TypeError):
        print(f"Error parsing user list from group {group_id}.")
        print(f"Received data: {response}")
        return []

def add_users_to_group(group_id, user_ids):
    """
    Adds a list of users to a group.
    """
    print(f"Adding {len(user_ids)} users to the destination group...")
    # Format the list of user IDs into a JSON string for the GraphQL mutation
    user_ids_formatted = json.dumps(user_ids)
    mutation = f"""
    mutation addUsers {{
      userManagementAddUsersToGroups(
        addUsersToGroupsOptions: {{
          groupIds: "{group_id}", 
          userIds: {user_ids_formatted}
        }}
      ) {{
        groups {{
          id
        }}
      }}
    }}
    """
    response = execute_graphql_query(mutation)

    errors = response.get("data", {}).get("userManagementAddUsersToGroup", {}).get("errors")
    if errors:
        print("Errors occurred while adding users to destination group:")
        for error in errors:
            print(f"- {error['type']}: {error['description']}")
        return False
    return True

def remove_users_from_group(group_id, user_ids):
    """
    Removes a list of users from a group.
    """
    print(f"Removing {len(user_ids)} users from the source group...")
    # Format the list of user IDs into a JSON string for the GraphQL mutation
    user_ids_formatted = json.dumps(user_ids)
    mutation = f"""
    mutation removeUsers {{
      userManagementRemoveUsersFromGroups(
        removeUsersFromGroupsOptions: {{
          groupIds: "{group_id}", 
          userIds: {user_ids_formatted}
        }}
      ) {{
        groups {{
          id
        }}
      }}
    }}
    """
    response = execute_graphql_query(mutation)

    errors = response.get("data", {}).get("userManagementRemoveUsersFromGroup", {}).get("errors")
    if errors:
        print("Errors occurred while removing users from source group:")
        for error in errors:
            print(f"- {error['type']}: {error['description']}")
        return False
    return True

# --- Main Execution ---

def main():
    """
    Main function to run the user migration script.
    """
    print("--- New Relic User Group Mover ---")
    
    # 1. Get user input
    auth_domain_name = input("Enter the Authentication Domain Name: ").strip()
    source_group_name = input("Enter the Source Group Name (where users are now): ").strip()
    destination_group_name = input("Enter the Destination Group Name (where users will be moved): ").strip()

    if source_group_name == destination_group_name:
        print("Error: Source and destination group names cannot be the same.")
        sys.exit(1)

    print("\n--- Starting Process ---\n")

    # 2. Get Authentication Domain ID
    auth_domain_id = get_auth_domain_id(auth_domain_name)
    if not auth_domain_id:
        print(f"Error: Could not find authentication domain named '{auth_domain_name}'.")
        sys.exit(1)
    print(f"✓ Found Authentication Domain ID: {auth_domain_id}\n")

    # 3. Get Group IDs
    source_group_id = get_group_id(auth_domain_id, source_group_name)
    if not source_group_id:
        print(f"Error: Could not find source group named '{source_group_name}'.")
        sys.exit(1)
    print(f"✓ Found Source Group '{source_group_name}' (ID: {source_group_id})")

    destination_group_id = get_group_id(auth_domain_id, destination_group_name)
    if not destination_group_id:
        print(f"Error: Could not find destination group named '{destination_group_name}'.")
        sys.exit(1)
    print(f"✓ Found Destination Group '{destination_group_name}' (ID: {destination_group_id})\n")

    # 4. Get users from the source group
    source_users = get_users_in_group(auth_domain_id, source_group_id)
    if not source_users:
        print(f"No users found in the source group '{source_group_name}'. Nothing to do.")
        sys.exit(0)
    print(f"Found {len(source_users)} user(s) to move.")

    # 4a. Validate if any source users already exist in the destination group
    print("\n--- Validating Users ---")
    destination_users = get_users_in_group(auth_domain_id, destination_group_id)
    
    source_users_map = {user['id']: user for user in source_users}
    destination_user_ids = {user['id'] for user in destination_users}
    
    duplicate_users = []
    for user_id in source_users_map.keys():
        if user_id in destination_user_ids:
            duplicate_users.append(source_users_map[user_id])
    
    if duplicate_users:
        print("\nError: Validation failed.")
        print("The following users from the source group are already present in the destination group. We can't proceed further with duplicate users:")
        # Sort by email for consistent, readable output
        for user in sorted(duplicate_users, key=lambda u: u['email']):
            print(f"- ID: {user['id']}, Email: {user['email']}")
        print("\nExiting script. No changes were made.")
        sys.exit(1)
    
    print("✓ Validation successful: No overlapping users found.\n")

    # 5. Move users
    print("--- Performing User Move ---\n")
    
    user_ids_to_move = [user['id'] for user in source_users]

    # Step 5a: Add users to the new group first to avoid access loss
    add_success = add_users_to_group(destination_group_id, user_ids_to_move)
    if not add_success:
        print("\nProcess stopped. Users were NOT removed from the source group due to errors.")
        sys.exit(1)
    print(f"✓ Successfully added users to '{destination_group_name}'.\n")

    # Step 5b: Remove users from the old group
    remove_success = remove_users_from_group(source_group_id, user_ids_to_move)
    if not remove_success:
        print("\nWarning: Users were added to the destination group, but could not be removed from the source group.")
        sys.exit(1)
    print(f"✓ Successfully removed users from '{source_group_name}'.\n")

    # 6. Final summary
    print("--- Summary ---")
    print(f"Successfully moved {len(source_users)} user(s) from '{source_group_name}' to '{destination_group_name}'.")
    print("Process complete.")

if __name__ == "__main__":
    main()