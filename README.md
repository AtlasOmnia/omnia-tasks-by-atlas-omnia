# Omnia Tasks, by Atlas Omnia

A task manager page for [Hermes Agent](https://github.com/NousResearch/hermes-agent) Desktop. Your tasks stay
on your own computer, or sync both ways with Todoist if you choose that.

An independent community plugin, not made by Nous Research. Not created by, affiliated with, or supported by
Doist. Todoist is a trademark of Doist.

![The Today view with overdue and due tasks](docs/images/today.png)

<sub>Photos show the real plugin with made-up tasks, in a test page outside Hermes.</sub>

## What it does

- **Inbox, Today and Upcoming**, plus projects with sections. Each project can be a list, board or calendar.
- **Quick add in plain words:** `Water plants every day until jan 10 #Home @quick p2`
- **Sub-tasks, priorities, labels, comments, attachments and reminders.**
- **Filters** such as `(today | overdue) & #Work`.
- **Completed history**, with reopen for tasks that don't repeat.
- **Drag and drop** to reorder, change section or change day.
- **Keyboard:** `q` add, `/` search, `g` then `i`, `t`, `u` or `v` for Inbox, Today, Upcoming or Filters.

It is a page for you. It does not give your agent any tools to read or change tasks.

### Quick add

Type the date, project, label and priority in one line. The parts it understands are highlighted.

![Quick add reading a repeating date, project, label and priority from one line](docs/images/quick-add.png)

### Board and calendar

![A project shown as a board with three columns](docs/images/board.png)

![Upcoming tasks on a month calendar](docs/images/calendar.png)

### Task details

![A task with sub-tasks, a comment, a due time and a reminder](docs/images/detail.png)

### Light and dark

It follows your Hermes theme.

![The Today view in a dark theme](docs/images/today-dark.png)

## Install

```sh
hermes plugins install AtlasOmnia/omnia-tasks-by-atlas-omnia --enable
```

Then turn on its page: in Hermes Desktop, press Cmd+K (Ctrl+K on Windows and Linux), type `omnia-tasks`, choose the
**Desktop plugins** result and switch on **Desktop**. Hermes keeps new plugin pages off until you do this. No restart
is needed.

Open **Omnia Tasks** from the left menu or the command palette. It needs Hermes
1.0.3 or later; see [what has been tested](#what-has-been-tested).

Each Hermes agent has its own copy and its own tasks. To use it with another agent, install it there too:
`hermes -p <agent> plugins install AtlasOmnia/omnia-tasks-by-atlas-omnia --enable`.

After updating from the command line, switch the plugin off and on once in Hermes Desktop so the running app
loads the new version.

## Local or Todoist?

| | Local only (default) | Sync with Todoist |
| --- | --- | --- |
| Account | None | Your Todoist account |
| Where tasks live | The computer running Hermes | Todoist, with a copy on that computer |
| Offline | Always works | Changes wait, then send |
| Reminders | A message inside Hermes, only while it is open | Sent by Todoist, if your plan includes them |
| Repeating dates | Common patterns ([list](#repeating-dates-in-local-mode)) | Anything Todoist understands, typed in the **Date** box |

Each choice keeps its own tasks. Switching does not copy, merge or delete anything.

![Settings, with Local only selected and Todoist sync waiting for a token](docs/images/settings.png)

### Turn on Todoist sync

1. In Todoist, open **Settings > Integrations > Developer** and copy your API token.
2. In Hermes, open **Settings > Plugins > Omnia Tasks** and paste it into **Todoist API token**.
3. In Omnia Tasks, click the gear beside your name, choose **Sync with Todoist**, then **Switch to Todoist sync**.

If Todoist refuses a change, Omnia Tasks shows what you typed so you can copy it, try again or dismiss it.

Your token gives full access to your Todoist account. Changes you make here, including deletions, are made in
Todoist too. After the first sync, the same window can copy your open Todoist tasks into Local.

## Repeating dates in Local mode

- `every day`, `every weekday`, `every 2 weeks`, `every month`, `every year`
- `every mon, fri`, `every 15th`, `every last day`, `every jan 5`
- With a time: `every monday 9am`
- With limits: `every day starting jan 5 until mar 1`
- `every! 3 days` counts from the day you finish it

Omnia Tasks tells you when it can't follow a rule, such as `every 3rd tuesday`. In quick add, a rule it can't
follow stays in the task name instead of being guessed at. That is true in both modes; with Todoist sync, type
such a rule in the **Date** box and Todoist reads it. Dates are in English, and
`10/12` means October 12.

## Your data

Everything is in `plugin-data/omnia-tasks` inside your Hermes profile (usually `~/.hermes`):

| File | Contents |
| --- | --- |
| `local.sqlite` and `files/` | Local tasks and their attachments |
| `cache.sqlite` | The copy of your Todoist data |
| `settings.json` | Whether you chose Local or Todoist |

- **Network:** Local mode sends nothing. Todoist sync talks to `api.todoist.com`. Attachments that came from
  Todoist load from Todoist's servers, including in tasks you copied into Local.
- **Backup:** quit Hermes, then copy the whole folder.
- **Turn sync off:** switch to Local, then remove the token in **Settings > Plugins > Omnia Tasks**. The
  Todoist copy stays until you quit Hermes and delete the `cache.sqlite` files.
- **Change Todoist accounts:** quit Hermes and delete the `cache.sqlite` files before saving the new token.
  Changes that have not synced yet are lost.
- **Remove everything:** `hermes plugins remove omnia-tasks`, then delete the folder.

## Known limits

- Local reminders do not repeat, and any that come due while Hermes is closed are not shown later.
- Quick add reads a time only together with a day: `tomorrow 3pm`, not `at 3pm`.
- Completed local tasks are kept until you delete them. The Completed page shows up to 1,000 at a time.
- A Local task copied from Todoist with an unsupported repeating rule can't be completed until you change its date.
- If several people share a Hermes profile, they share its tasks.

## What has been tested

- **Automated tests** pass on macOS (Python 3.14), Windows 11 (3.14) and Linux (3.11 and 3.14).
- **In Hermes on Windows** (a December 2026 development build, with this plugin's minimum version lowered for the
  test because that build reports an older number), Hermes loaded the plugin and its own web server
  handled sign-in, adding, attachments and deleting.
- **The page** was tested in Chrome with the real backend in a test page, and a shorter check was done in Hermes
  Desktop on macOS: quick add, editing, completing, a repeating task and switching to Todoist sync.
- **Todoist sync** was checked with one live account: first sync, adding in both directions, completing, and
  archiving and restoring a project. Errors and refused changes are tested against a stand-in for Todoist.

## Develop

```sh
python -m pip install pytest fastapi httpx
python -m pytest -q tests
```

The tests never use the network or a real token. The page is one plain file, `desktop/plugin.js`, with no
build step. The backend is `dashboard/omnia_tasks/`, which uses only the Python standard library and Hermes's own FastAPI.

## License

[Apache-2.0](LICENSE)
