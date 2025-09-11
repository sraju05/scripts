# New Relic User Group Mover
## 1. Overview
This Python script automates the process of moving users from one group to another within a specific New Relic authentication domain. It is designed to be run interactively from the command line.

The script performs the following key actions:

Prompts the user for an authentication domain, a source group, and a destination group.

Fetches the unique IDs for the domain and groups.

Retrieves all users from the source group.

Validates that none of the users in the source group are already present in the destination group. If any duplicates are found, the script will list them and exit safely without making any changes.

Adds the users to the destination group.

Removes the users from the source group.

** NOTE: ** This script does move the Account access or Group access or Administrative settings across the groups.

## 2. Prerequisites
Before running this script, you will need:

Python 3.x installed.

The requests library for Python. If you don't have it, install it using pip:

pip install requests

A New Relic User API Key. This is a specific type of API key required for user management operations.

## 3. Setup
For security, the script is designed to read your New Relic User API Key from an environment variable. You must set this variable in your terminal session before running the script.

On macOS / Linux:

export NEW_RELIC_API_KEY="YOUR_API_KEY_HERE"

On Windows (Command Prompt):

set NEW_RELIC_API_KEY="YOUR_API_KEY_HERE"

On Windows (PowerShell):

$env:NEW_RELIC_API_KEY="YOUR_API_KEY_HERE"

Replace "YOUR_API_KEY_HERE" with your actual New Relic User API key.

## 4. How to Run the Script
Save the script as move_nr_users.py.

Open your terminal or command prompt.

Set the NEW_RELIC_API_KEY environment variable as described in the Setup section.

Navigate to the directory where you saved the script.

Run the script using the following command:

python move_nr_users.py

The script will then prompt you to enter the following information:

Authentication Domain Name: The exact name of the New Relic authentication domain containing the groups.

Source Group Name: The name of the group you want to move users from.

Destination Group Name: The name of the group you want to move users to.

The script will provide progress updates as it finds the domain, groups, and validates the users before performing the move.

## 5. Script Workflow
The script follows a safe procedure to ensure users do not lose access during the transition:

Fetch & Validate: It gathers all necessary IDs and checks for duplicate users.

Add First: It adds all users from the source group to the destination group. This ensures that even if the script fails on the next step, users will have the new permissions.

Remove Last: Only after successfully adding the users to the new group does it remove them from the original source group.

If any errors occur during the process, the script will stop and provide a message detailing the issue.
