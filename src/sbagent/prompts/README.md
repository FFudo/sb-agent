# LLM prompt templates

One file per task. Copy this folder, edit, and point `paths.prompts_dir` at the copy to tune
prompts without rebuilding the image. Files missing from your folder fall back to these.

Format: everything before the line `### USER` is the system prompt, everything after it the user
message. `{{name}}` placeholders are filled in by the program; the expected JSON answer is
enforced separately by a JSON schema, so prompts only need to describe the *meaning* of fields.

| File | Task | Placeholders |
|---|---|---|
| `summarize.md` | one-sentence summary for the map | `page`, `content` |
| `tags.md` | suggest tags for a note | `content`, `current`, `vocabulary`, `max_new`, `rules` |
| `links.md` | pick related pages to link | `page`, `content`, `candidates`, `rules` |
| `place.md` | choose a folder for an imported note | `title`, `content`, `folders`, `rules` |
| `fix.md` | fix spelling, grammar and formatting of one chunk | `content` |
