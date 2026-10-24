---
name: whatsapp
description: read WhatsApp chats and send messages or files on WhatsApp
triggers: whats\s?app|\bwa\b|\bsend\b.*\b(pdf|pdfs|files?|photos?|docs?|documents?)\b.*\bto\b|\b(text|message)\b.*\b\d{10}\b
---
WhatsApp is one tool, `whatsapp`. Use it directly; never copy or move files with run_shell or run_python to "send" them.

- Send files: call `whatsapp` with action "send", `to`, and `files`. Files can be a folder or a pattern, and a path that
  starts with a user folder works as is: "downloads/cte/*.pdf" means the cte folder inside Downloads.
  "open downloads, then the folder cte, send the pdfs" is just files ["downloads/cte/*.pdf"]; opening the folder is not needed.
- "any 2 pdfs" / "the first 3 files": call `list_dir` on the folder (for example "downloads/cte"), pick that many file names
  from it, then send them as full paths: files ["downloads/cte/a.pdf", "downloads/cte/b.pdf"].
- Who: if the user gave a phone number, `to` is the number ("ravi 9000000001" -> to "9000000001"). Otherwise use the chat's
  exact name; if unsure, call `whatsapp` with action "chats" first and copy the name from there.
- Send text: action "send" with `to` and `text`. Files and text can go in one call.
- Read: action "chats" lists recent chats, action "read" with `chat` shows its last messages.

The user approves every send (on the PC, or from the phone for a phone request), so just make the call. After it returns,
say in one line what was sent to whom, or the error it reported. Never claim a send that the tool did not report.
