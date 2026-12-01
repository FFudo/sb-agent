---
description: Commands for the SilverBullet note agent (installed by `agent setup`).
---
# Agent commands

Run them from the command palette while a page is open:

* **Agent: Fix this page** – sets `{{flag_key}}: fix`; the agent corrects spelling, grammar and
  formatting within a minute and removes the flag again. A backup is kept on the agent machine.
* **Agent: Leave this page alone** – sets `{{flag_key}}: off`; the agent will never change the page.
* **Agent: Allow this page** – removes the flag again.

Every change the agent makes is listed in the monthly `Agent/Log` pages.

```space-lua
-- Set (or with value == nil, remove) a top-level frontmatter key in the open page.
local function agentSetFlag(value)
  local key = "{{flag_key}}"
  local text = editor.getText()
  local fm, rest = string.match(text, "^%-%-%-\n(.-\n)%-%-%-\n(.*)$")
  if fm == nil and string.sub(text, 1, 8) == "---\n---\n" then
    fm, rest = "", string.sub(text, 9)
  end
  local line = value and (key .. ": " .. value) or nil
  local newText
  if fm ~= nil then
    local body = "\n" .. fm
    local replaced, n = string.gsub(body, "\n{{flag_key_pattern}}:[^\n]*", line and ("\n" .. line) or "", 1)
    if n == 0 and line then
      replaced = body .. line .. "\n"
    end
    if replaced == "\n" or replaced == "" then
      newText = rest
    else
      newText = "---" .. replaced .. "---\n" .. rest
    end
  elseif line then
    newText = "---\n" .. line .. "\n---\n" .. text
  else
    newText = text
  end
  if newText ~= text then
    editor.setText(newText)
  end
end

command.define {
  name = "Agent: Fix this page",
  run = function()
    agentSetFlag("fix")
    editor.flashNotification("The agent will fix this page shortly.")
  end
}

command.define {
  name = "Agent: Leave this page alone",
  run = function()
    agentSetFlag("off")
    editor.flashNotification("The agent will not change this page.")
  end
}

command.define {
  name = "Agent: Allow this page",
  run = function()
    agentSetFlag(nil)
    editor.flashNotification("The agent may work on this page again.")
  end
}
```
