# Joget MCP server

Lets an AI assistant read a Joget DX app and make guarded changes to forms, datalists, userviews and processes, create new apps and forms, edit API Builder APIs, and write and deploy plugins, through MCP.

## Start (for each developer)

1. Install Python 3.10 or newer, and clone this repository.
2. Mac: double-click `start.command`. Windows: double-click `start.bat`.
3. The first time, it installs what it needs and asks whether you use Claude or OpenAI, and for that API key.
4. Connect your VPN if the Joget server needs it, then add your project in the browser.

After a `git pull`, just start it the same way.

## Tools

| Group | Tools |
|---|---|
| Apps | `list_apps`, `list_app_versions`, `joget_server_info` |
| Forms | `find_forms`, `list_forms`, `list_form_columns`, `get_form_definition`, `get_form_element` |
| Datalists | `find_datalists`, `list_datalists`, `get_datalist_definition` |
| Userviews | `list_userviews`, `get_userview_definition`, `list_userview_menus`, `get_userview_menu` |
| Processes (mappings) | `get_process_design`, `get_process_part`, `preview_set_process_mapping`, `preview_replace_process_mapping` |
| Process flow | `preview_set_route_condition`, `preview_rename_step`, `preview_insert_step`, `preview_remove_step`, `preview_add_branch` |
| New items | `preview_create` (app, form, datalist, userview, api) |
| API Builder | `list_apis`, `get_api_definition`, `preview_replace_api` |
| Plugins | `read_plugin_file`, `preview_plugin_file`, `preview_deploy_plugin` |
| Cases and tasks | `list_running_cases`, `list_my_tasks`, `get_task`, `get_case_variables`, `preview_start_case`, `preview_complete_task`, `run_case_action` |
| Explore | `get_definition_part`, `joget_get` |
| Preview a change | `preview_set_form_property`, `preview_add_form_element`, `preview_replace_form_element`, `preview_replace_form`, `preview_set_datalist_property`, `preview_replace_datalist`, `preview_set_menu_property`, `preview_set_userview_property`, `preview_replace_menu`, `preview_add_menu` |
| Save and undo | `apply_change`, `list_backups`, `preview_restore_backup` |

## How changes work

1. A `preview_*` tool shows a diff and returns a change id. Nothing is written.
2. After you approve, `apply_change` checks the item is unchanged, writes a backup, saves and reads it back.
3. To undo, use `list_backups`, then `preview_restore_backup`, then `apply_change`.

Tested against Joget DX 9 forms. Datalists are less tested. Userview and process mapping saves have not yet been tried against a live server. Flow changes redeploy the workflow as a new process version. Branches can be added but not removed, except by restoring a backup. Flow changes have not been tried live.

## Keys and passwords

Values that look like keys or passwords are replaced with `__SECRET_...__` before the AI model reads them. When the model sends a placeholder back in a change, the real value is put back on your machine. This catches common shapes (fields named password, token, API key and so on, bearer tokens, passwords inside connection addresses). It is not a guarantee: a secret stored under an unrelated name still reaches the model. Your own task text and Jira ticket text are not masked, so don't put secrets in them.

## New apps and forms

`preview_create` adds an empty app, form, datalist or userview; fill it with the other preview tools. A new app gets version 1. It cannot delete anything, so remove unwanted items in Joget. Not yet tried against a live server.

## New processes

Ask for a process in plain words, for example "create a process Leave Request: the employee submits, the manager approves or sends it back". The agent prepares the whole workflow (steps, roles, forms, branches) and you approve it once. Forms must already exist (the agent can create empty ones first). Tell it which group or user fills each role; an unassigned role gets no tasks. Only human steps are made: add tool steps, emails and deadlines in Joget's builder. Restoring the backup removes the process again.

## Users and groups

Turn on the **Users** switch (`JOGET_ALLOW_USERS=true`), with **Saving**, and ask for example "create group LEAVE_CHECKER and add ravi and neha". The agent can create groups and ordinary users and add or remove group members, each after approval. It never sets passwords (set them in Joget), gives admin rights, deletes or deactivates anyone, or touches administrator accounts. Joget has no custom roles: use groups. User names are sent to the AI provider when you search for them. It needs a Joget administrator login and does not work when users come from LDAP or SSO.

## BeanShell scripts

The agent can add or change BeanShell binders in forms (and scripts elsewhere in a definition). The approval shows a warning and the script line by line. This code runs on your Joget server and the agent cannot test it: review it, and try the form on a test server.

## Plugin code

The agent writes Java, XML and similar source files into `~/joget-plugins/<plugin>/` on your machine (change with `JOGET_PLUGIN_DIR`), after you approve the diff. Writing files does not build or upload them, and nothing tests them.

## Plugin deployment

`preview_deploy_plugin` then `apply_change` builds the plugin with Maven and uploads the jar to Joget. It is off by default and needs both the **Saving** and **Plugins** switches (`JOGET_ALLOW_WRITE=true`, `JOGET_ALLOW_DEPLOY=true`), plus Java and Maven on your machine and a Joget admin login. Read the code and `pom.xml` before approving: building runs what `pom.xml` says on your machine, and a plugin has full access to the whole Joget server. A jar with the same name is replaced and no backup is kept, so use a test server. Not yet tried with a real build or server.

## API Builder

Needs the API Builder plugin on the Joget server. The agent lists, reads and changes API definitions, with the usual backup and undo, and creates empty ones. API keys and access settings stay manual. Reading was checked on a live server; saving and creating were not.

## Several projects

Run one server process per project, each with its own URL, login and `JOGET_PROJECT_ID`. Backups and the audit log are then kept apart under `_projects/<id>/`.

## Cases and tasks

`run_case_action` starts a case or completes one of the connected user's tasks. It needs `JOGET_ALLOW_RUN=true` (the **Cases** switch on the web page) and your approval each time. It cannot be undone. Not yet tried against a live server.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Run the agent

Copy `env.example` to `.env`, fill it in, then:

```bash
python agent.py
```

Type a task. The agent reads the app and prepares the change, shows you the diff, and saves only if you type `yes`. It saves nothing unless `JOGET_ALLOW_WRITE=true`.

## Web page

```bash
python web.py
```

Open http://127.0.0.1:8000, create an account and add a Joget project. Each save needs a click.

Work is organised as **project → app → chat**:

- The left list shows the project's apps as Joget reports them. **+** starts a chat about that app; **General** is for questions that are not about one app.
- A chat holds many messages, and the agent keeps the thread between them. Each message is one task with its own activity. The pipeline (Request, Investigate, Prepare, Approve, Apply, Verify) shows while a task runs and for tasks that prepared a change.
- Chats are kept in `~/.joget-agent/agent.db` on your computer, including the diffs you saw. If you come back to an older chat, a short recap of it is sent to the AI provider with your next message.
- One task runs at a time. You can read other chats meanwhile. Reloading or closing the page stops a running task; anything not approved is not saved.

### Changing the interface

The page is a React app in `frontend/`. Its build is committed in `static/`, so running the app needs no Node. After editing:

```bash
cd frontend
npm install
npm run build
```

**Jira:** connect your Jira Cloud site with your email and an API token *without scopes*. Then type a ticket key (and an optional note) beside the message box. The agent works on the ticket, and you edit and post the comment yourself. This is for your own team only: Atlassian does not allow public apps to collect API tokens.

Accounts and projects are stored in `~/.joget-agent/`. Account passwords are hashed and Joget passwords are encrypted with the key in `secret.key` there. That protects a copied database, not someone who can read the whole folder. Keep it on your own computer: it has no HTTPS or sign-up limits yet.

## Connect to Claude desktop

Add this under `mcpServers` in the Claude desktop config. See `env.example` for all settings.

```json
{
  "mcpServers": {
    "joget": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["/absolute/path/to/server.py"],
      "env": {
        "JOGET_BASE_URL": "http://localhost:8080/jw",
        "JOGET_USERNAME": "...",
        "JOGET_PASSWORD": "...",
        "JOGET_ALLOW_WRITE": "false"
      }
    }
  }
}
```

The server runs over stdio only.

## Tests

```bash
python -m unittest discover tests
```

## What is remembered per project

- Notes (`memory.json`): short facts the agent saves, such as which form you mean by a name. It reads them at the start of a conversation. View, add and delete them on the project's chat page.
- Name lists (`cache.json`): forms, datalists and userview menus, kept for an hour and cleared after a save. Only used for searching; previews and saves read the current definition.

Both are plain files in the project's backup folder and are deleted when you remove the project on the web page. Notes are sent to the Claude API with the conversation. They are not encrypted, so do not put passwords or customer data in them.

## Monthly timesheet

On the projects page, open **Monthly timesheet**, choose a month, type your name and any holidays, and download the Excel file (`UNCIA_TIMESHEET_<MONTH>_<YEAR>.xlsx`, it also opens in Google Sheets). Columns: Date, Task Details, Hours, Total.

- Tasks are the changes saved through this web page and the Jira tickets worked on. Manual edits in Joget, testing, analysis, the command-line agent and case actions are not included.
- Every day of the month is listed. Weekends without work say Week Off; other days without recorded work are blank for you to fill in.
- Each day with work is 8 hours, split in half hours between that day's tasks across all projects. Check it before you submit it.
- Tickets are recorded from the day this feature was installed. It covers only your own computer and account. Removing a project removes its work from the timesheet.

## Claude or OpenAI

The web app works with either. Put `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` in `.env`; with both, set `AGENT_PROVIDER` to `anthropic` or `openai`. `OPENAI_MODEL` changes the OpenAI model (default `gpt-6.2-sol`). The approval rules are the same. App definitions read during a task are sent to whichever provider you use, so check that the client allows it. The command-line agent (`agent.py`) uses Claude only, and no cost is shown for OpenAI.

