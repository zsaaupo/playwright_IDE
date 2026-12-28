# eQA

eQA is a Windows-first web IDE for Playwright automation with private project storage, Monaco, an integrated PowerShell terminal, and an optional AI assistant for reviewing test changes.

## Local setup

Use Python 3.15, Node.js, and a PostgreSQL server. Run these commands in PowerShell from the project root. The project uses the existing `venv` directory. On a clean checkout, create it with `python -m venv venv`.

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
npm ci
npm run build
```

Create `.env` from `.env.example` if it is missing. Set a unique `SECRET_KEY` generated with `python -c "import secrets; print(secrets.token_urlsafe(64))"`. Use PostgreSQL credentials with ownership of a dedicated `eqa_ide` database. For Psycopg's Windows client, put the PostgreSQL `bin` directory on `PATH` so it can load `libpq.dll`.

If your PostgreSQL role can create schemas in an existing development database, create an empty `eqa_ide` schema there. Set `EQA_DB_NAME` to that database and `EQA_DB_SCHEMA=eqa_ide`. Django then uses that schema as its only application schema. Leave `EQA_DB_SCHEMA` blank for a dedicated database using its default schema.

```powershell
$env:Path = 'C:\Program Files\PostgreSQL\19\bin;' + $env:Path
.\venv\Scripts\python.exe manage.py check
```

### Initial database schema

Run these commands manually against an empty eQA database. The first accounts migration must create the custom user model. Review the generated migration before applying it.

```powershell
.\venv\Scripts\python.exe manage.py makemigrations accounts projects
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py createsuperuser
.\venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Open `http://127.0.0.1:8000/` for the workspace, `/admin/` for admin, and `/health/` for PostgreSQL readiness. Development email codes appear in the server console by default. For inbox delivery, configure the mail settings, set `EQA_USE_SMTP=True`, and restart the Django server. Request a new code after the resend cooldown in your original signup browser session.

For deployment, set `DJANGO_SETTINGS_MODULE=eQA_IDE.settings_production`, configure the exact hosts and trusted origins, and serve HTTPS. After applying migrations, run `manage.py createcachetable` for shared rate-limit storage. Run `npm run build` before `manage.py collectstatic` so the stylesheet, Monaco bundles, and type declarations are collected. The production settings assume Daphne receives the correct HTTPS scheme. Project storage is private and outside the static file roots.

## Account API

All paths below are relative to `/api/auth/`. Use the same cookie jar throughout. Fetch `/login/` to obtain a CSRF cookie and send its value in `X-CSRFToken` for unsafe methods. Read the new cookie after login because Django rotates the token.

| Method and path | Input |
| --- | --- |
| POST `signup/` | `email`, `password` |
| POST `verify-otp/` | `email`, `code` |
| POST `resend-otp/` | `email` |
| POST `login/` | `email`, `password` |
| POST `logout/` | |
| POST `forgot-password/` | `email` |
| POST `reset-password/` | `email`, `code`, `new_password` |
| GET `me/` | |
| PATCH `profile/` | Any of `first_name`, `last_name`, `theme` |
| POST `change-password/` | `current_password`, `new_password` |

Email verification uses the original signup browser session. Codes expire after 10 minutes, can be resent after 60 seconds, and allow five failed attempts per issued code. Profile theme values are `system`, `light`, and `dark`.

## Manual acceptance

- Register and verify a new account using the code from the development console. Sign in, update your profile and theme, change your password, sign out, and confirm the workspace requires sign-in.
- Request a password reset, reset it with the new code, and confirm the old password and existing sessions no longer work.
- Check that expired, reused, and incorrect codes are rejected, that resend observes its cooldown, and that API mutations without a CSRF token receive a 403.
- Deactivate a verified user in Django Admin and confirm their current session loses access.

## Projects

For an existing eQA installation, generate and review the project migration before applying it. The migration adds four project tables and leaves accounts and preferences intact.

```powershell
.\venv\Scripts\python.exe manage.py makemigrations projects
.\venv\Scripts\python.exe manage.py migrate
npm run build
```

Open `/projects/` to create, open, rename or delete a project. Project settings include the website URL, browser, headless mode, workers, retries, test timeout, screenshots, video and trace. Saving changed settings creates a configuration revision. Opening a project updates recents.

The project API uses the same session cookie and CSRF header as the account API.

| Method and path | Purpose |
| --- | --- |
| GET `/api/projects/` | List the signed-in user's projects |
| POST `/api/projects/` | Create a project with `name`, `target_url`, optional `description` and optional `settings` |
| GET `/api/projects/<id>/` | Read project details and current revision |
| PATCH `/api/projects/<id>/` | Update submitted fields. Include `revision` from the last read to reject stale changes |
| POST `/api/projects/<id>/open/` | Record the project as recently opened |
| DELETE `/api/projects/<id>/` | Delete the project and its stored settings and revisions |

Create two accounts and a project under the first. Compare the dashboard and recents before and after opening it, change its settings, and confirm the revision increments only when a value changes. Use the second account to request the first account's detail, edit, open and delete routes and confirm they return 404. To check concurrent edits, open the settings in two tabs and save from each. The second save should return 409. Cancel deletion once and confirm the project remains, then confirm deletion.

## IDE workspace

Choose **Open project** on the dashboard to load the workspace. The File menu links to the project overview and settings. Drag a divider to resize a panel, or focus it and use the arrow keys. The bottom panel has Terminal, Output, and Results tabs.

| Shortcut | Action |
| --- | --- |
| Alt+Shift+E | Toggle Explorer |
| Alt+Shift+A | Toggle the AI assistant |
| Alt+Shift+T | Toggle the bottom panel |
| Alt+Shift+M | Maximize or restore the bottom panel |

The workspace saves the desktop layout for the signed-in account in the current browser. The View menu changes the account theme. On narrow screens, Explorer and AI assistant open as drawers.

### Workspace files

Explorer creates a private workspace on first use under `storage/workspaces/<user-id>/<project-id>/`. It starts with `tests`, `pages`, `fixtures`, `utils`, `test-data`, a Playwright config, and a README. Keep `PRIVATE_STORAGE_ROOT` outside directories served as static files.

Select a folder to expand it and choose it as the destination for new files. Use **Load more** to browse the next page of a large folder. Explorer searches names and paths. Move takes a destination such as `tests/login.spec.ts`.

Stored projects have no eQA quota for total size or file count. Downloads stream from disk. Monaco can open and save large UTF-8 files through streamed transfers, subject to available browser memory and disk space.

The file routes below are relative to `/api/projects/<id>/`. Use a signed-in session, workspace-relative paths with forward slashes, and a CSRF header for changes.

| Method and path | Purpose |
| --- | --- |
| GET `files/?path=` | List the root or a folder |
| POST `files/` | Create an entry with `path` and `kind` |
| DELETE `files/` | Delete the entry at `path` |
| GET `files/content/?path=` | Read UTF-8 text and its revision |
| GET `files/editor-context/` | Read a bounded set of project sources for Monaco completion and diagnostics |
| PUT `files/content/` | Save `path`, `content`, and the last-read `revision` |
| POST `files/move/` | Rename or move `path` to `destination` |
| GET `files/search/?query=` | Search names and paths |
| GET `files/download/?path=` | Download a file |

When a folder response includes `next_cursor`, pass that value as the `cursor` query parameter with the same `path` to retrieve the next page.

For large editor files, add `raw=true` to the content GET and read the revision from `X-Workspace-Revision`. Send large edits to the content PUT as multipart data with `path`, `revision`, and a UTF-8 `file` part.
For byte-preserving edits, use `binary=true` on the content GET and include `binary=true` in the multipart PUT. In Explorer, UTF-8 text and UTF-16 text with a byte order mark open as text. Binary data opens as editable hexadecimal bytes.

For manual acceptance, create a folder and a file, save the file, rename it, move it, find it by name, and download it. From two tabs, save different edits to the same file and confirm the second save reports a conflict and keeps its draft. Confirm a second account cannot list or download the first account's files.

### Monaco editor

Explorer opens UTF-8 files in Monaco tabs. TypeScript, JavaScript, JSON, and Markdown have syntax highlighting. TypeScript and JavaScript completion use the bundled Playwright declarations and the project's eligible source files. Monaco and its workers are served from eQA's static assets after `npm run build`.

Use **Save**, **Ctrl+S**, or **Cmd+S** to save the active tab. Unsaved tabs show a dot. With a tab focused, use the left and right arrow keys to switch tabs or **Delete** to close it. The workspace restores recent tabs and their selection in the same browser.

**Compare** opens the saved file beside the draft. A conflicting save also opens comparison when the newer version is available. Choose **Keep draft** to retain your text against the revision you reviewed, or **Use saved** to load the saved text. A later concurrent save still triggers conflict detection.

For manual acceptance, open a TypeScript test and a page object, change both, and save one. Verify the other tab remains marked unsaved. Check completion on a Playwright fixture, inline diagnostics on an invalid import, find and replace, undo and redo, tab restore after reload, and both comparison choices after a conflicting save.

### Local PowerShell terminal

The native terminal is an opt-in feature for a trusted local Windows installation. Any signed-in, verified eQA account can open a terminal in a project it owns. PowerShell starts in the selected project workspace and runs with the Windows permissions of the Daphne process. Run Daphne as a standard, non-elevated Windows process on loopback.

In the local `.env`, set `DEBUG=True` and `TERMINAL_ENABLED=True`. Set `TERMINAL_ORIGIN` to the exact local origin. The default origin is `http://127.0.0.1:8000`. Install the Windows requirements, run `npm run build`, restart with `python manage.py runserver 127.0.0.1:8000`, and sign in from that origin.

Open a project and choose **New terminal** in the Terminal panel. Tabs can be renamed, resized, cleared, interrupted, or closed. Reloading the page reconnects to active terminals while the server is running. Sessions close after five minutes without a connected tab or thirty minutes without input or output. Signing out closes that login's terminals. Production settings disable native PowerShell.

For manual acceptance, check the starting directory with `Get-Location`, make two tabs, rename one, and resize the panel. Run `Start-Sleep 30` and use **Interrupt**, then verify the same prompt accepts another command. Reload and confirm both tabs reconnect. Sign in as a second verified account and verify it can open a terminal for its own project and receives a 404 when requesting a ticket for the first account's project.

### Open a project folder

From **Your projects**, choose **Open folder**. Select a folder from your computer or choose a ZIP, then choose **Import and open**. eQA imports the source into a private project workspace. A project name and an application URL are optional. When eQA recognizes a single enclosing application folder inside a ZIP, that folder becomes the workspace root.

Explorer, Monaco, and PowerShell share the imported workspace. The import preserves the project's package files, configuration, and test files. Use the project's own commands from PowerShell. Review the source and package scripts before running trusted code. If the site is already running, enter its URL in **Project settings** and set `EQA_BASE_URL` in the terminal as needed.

Folder and ZIP imports preserve files of any extension, including dependencies, caches, and dotenv files. Imports use available storage without preset file count, path length, directory depth, or compression ratio caps. ZIP archives must be readable and unencrypted. Paths must stay within the workspace and use names supported by its filesystem. Links, special entries, and conflicting paths are rejected. Deleting the project removes its imported files.

API clients can POST a multipart `archive` with optional `name` and `target_url` fields to `/api/projects/import/`. To import a folder, supply repeated `folder` file parts and a JSON array of corresponding project-relative paths. Send the array as the `paths` form field or as a `path_manifest` file part for large imports.

### Run Playwright from the project terminal

Open **Run → Open terminal**, create a PowerShell session, and save your specs under `tests/`. The session starts in the project's workspace. For a new workspace, install the dependencies and browser binaries once.

```powershell
npm.cmd install --ignore-scripts
npm.cmd exec -- playwright install
```

If an older workspace has no `package.json`, create one before installing the browsers.

```powershell
npm.cmd init -y
npm.cmd pkg set private=true --json
npm.cmd pkg set 'scripts.qa=playwright test'
npm.cmd install --save-dev --ignore-scripts @playwright/test@1.66.1
```

Set the target URL in the current session if your config uses `EQA_BASE_URL`. Workspace `playwright.config.ts` and Playwright command-line flags control the run settings.

```powershell
$env:EQA_BASE_URL = 'http://localhost:3000'
npm.cmd run qa
npm.cmd exec -- playwright show-report
```

For a single file, use `npm.cmd run qa -- tests/login.spec.ts`. Use `--grep '@smoke'` to select tests by tag, `--last-failed` to rerun failures, and **Interrupt** to stop a foreground run. The starter config prints results in PowerShell and writes an HTML report to `playwright-report/`. Run trusted scripts against applications you are authorized to test.

### AI assistant

Install the updated Python requirements in `venv` and set `EQA_AI_ENABLED=True` in `.env`. Set `EQA_AI_PLAYWRIGHT_SKILL` to the path of your Playwright authoring skill in Markdown. An absolute Windows path or a path relative to the eQA project root works. Put the instructions the assistant needs in that file. The skill text is sent with each generation request.

Configure at least one provider. The model list is comma-separated and should contain model IDs enabled for your API key.

| Provider | API key variable | Model list variable |
| --- | --- | --- |
| OpenAI | `EQA_AI_OPENAI_API_KEY` | `EQA_AI_OPENAI_MODELS` |
| Anthropic | `EQA_AI_ANTHROPIC_API_KEY` | `EQA_AI_ANTHROPIC_MODELS` |

The example configuration lists GPT-6.2 Sol with the API model ID `gpt-6.2-sol`. [OpenAI model documentation](https://developers.openai.com/api/docs/models/gpt-6.2-sol)

Restart Daphne and open a project's **AI assistant** panel. Select a model, enter a request, and add up to six saved workspace paths as context. Use **Use selected file** to reference an Explorer selection. Attach up to three UTF-8 text files of 12 KiB each, such as redacted logs or test data. The selected provider receives the request, skill, referenced files, attachments, target origin, and recent conversation context. Configured providers are available to verified accounts on this eQA installation. [OpenAI streaming](https://developers.openai.com/api/docs/guides/streaming-responses) · [Anthropic streaming](https://platform.claude.com/docs/en/build-with-claude/streaming)

Review each proposal's **Before** and **Proposed** contents, then apply or reject it. Updates compare the original saved file revision. For a new file, create its parent folder in Explorer first. Review applied scripts before running them from PowerShell with `npm.cmd run qa`. Test execution and Playwright report generation make no provider calls.

Conversations, proposals, and reported token counts are stored per project under private storage and survive restarts. This feature uses the existing project ownership records and requires no new database migration. Delete a conversation from the assistant panel to remove its stored messages and proposals.

For manual acceptance, request a new test in an authorized project and verify the file appears only after **Apply change**. Then request an update to a referenced file, save a separate change in Monaco, and verify the older proposal reports a conflict. Check **Stop**, reload a completed conversation, and verify another account cannot read it.

## Automated tests

From the project root with `venv` activated, run the suite with PostgreSQL available on `PATH`.

```powershell
python manage.py test
npm run test:ui
```

Django applies the checked-in migrations in a new test schema inside the configured PostgreSQL database. The role needs permission to create schemas there. Each serial run uses its own schema and drops it at teardown. Test email stays in memory.

The Django suite covers the foundation, account and project flows, workspace file storage and access controls, and test-schema cleanup. The UI unit tests use Node.js and jsdom with a simulated Monaco editor and mocked file requests. Install the development dependencies with `npm ci` before running them. Use the manual workspace acceptance checks for visual behavior and the real Monaco worker integration.

To run only the terminal cases from the project root, use `python manage.py test apps.terminal.tests` for authorization, tickets, WebSocket messages, session cleanup, and Windows process ownership. Use `node --test tests/ui/workspace-terminal.test.mjs` for the xterm.js controls and reconnect behavior. These cases use mocked native shells and browser sockets. The manual terminal acceptance steps exercise the live browser and PowerShell connection.

To use `--keepdb` or parallel workers, set `EQA_TEST_DB_NAME` to a dedicated database. If the role lacks `CREATEDB`, have a PostgreSQL administrator create the database with the application role as owner, then use `--keepdb` for serial runs. Parallel workers need permission to create database clones.
"# playwright_IDE" 
"# playwright_IDE" 
