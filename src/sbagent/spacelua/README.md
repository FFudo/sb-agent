# Pages the agent installs into SilverBullet

`agent setup` creates these pages if they don't exist (the service does it on start, too).
`agent setup --force` replaces the commands page with the current version (a backup is kept).

| File | Page (config) | Purpose |
|---|---|---|
| `Commands.md` | `pages.commands` (`Library/Agent/Commands`) | Space Lua commands: *Agent: Fix this page*, *Agent: Leave this page alone*, *Agent: Allow this page* |
| `Rules.md` | `pages.rules` (`Agent/Rules`) | Your free-text guidance for filing, tagging and linking; never changed by the agent |

`{{flag_key}}` is replaced with `fix.flag_key` when installing.
