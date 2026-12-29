# Security

Please report security problems privately with GitHub's **Report a vulnerability** button on this
repository's Security tab, not in a public issue.

## What the plugin can reach

- **Its own data folder**, `plugin-data/omnia-tasks` in your Hermes profile. On macOS and Linux the folder
  and its files are readable only by your user account. The data is not encrypted.
- **`api.todoist.com`**, only after you choose **Sync with Todoist**. The backend refuses redirects, so the token
  is never passed to another address.
- **Todoist's file servers**, when you view a task whose attachment came from Todoist. This includes tasks you
  copied into Local. There is no telemetry and no updater.
- **Your Todoist API token**, only through Hermes's own secret lookup for the active profile. The plugin
  does not read `.env` files, does not log the token, and does not store it in its database.

The page's requests go through Hermes, which handles sign-in. The plugin runs no shell commands and adds no
tools to your agent.
