# Changelog

## 0.2.1 (2026-12-29)

- When the agent you are using does not have Omnia Tasks, the page now says so and tells you what to do. It used
  to show "backend unavailable" and "No Todoist token".

## 0.2.0 (2026-12-29)

First public version.

- Task manager page for Hermes Desktop: Inbox, Today, Upcoming, projects with sections, list, board and
  calendar layouts, sub-tasks, labels, filters, comments, attachments, reminders and completed history.
- Local mode is the default. Todoist sync starts only after you choose it, even if a token is already saved.
- Local changes are safe when several Hermes processes use the same profile.
- Repeating dates support `starting <date>` and `until <date>`, and monthly tasks return to the 29th, 30th
  or 31st after a shorter month.
- Deleting a local task also deletes its comments, reminders, attachments and history.
