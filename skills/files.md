---
name: files
description: make a file in one of the user's folders, run a .bat/.cmd/.ps1/.py file, use one file with another
triggers: \.(bat|cmd|ps1)\b|\bbat(ch)? file\b|\b(txt|text) file\b|\bin (the |my )?\w+ folder\b|\b(desktop|documents|downloads)\b.*\b(make|create|save|write)\b|\b(make|create|save|write)\b.*\b(in|to|on) (the |my )?(desktop|documents|downloads|[a-z]:)
---
Files in the user's own folders:

- ~ is the user's home: Desktop is ~/Desktop, Downloads ~/Downloads, Documents ~/Documents. list_dir "downloads/zeel"
  finds a folder by name; look with list_dir first if you are not sure where the folder is.
- To make a file there, call write_file with the full path, e.g. write_file path="~/Desktop/test/notes.txt".
  The first file in a new folder asks the user for a yes; after that the folder stays open. If the answer is no, do not
  try another folder: say it was not done.
- To run a .bat or .cmd file with that file, call run_shell with the call operator, $HOME and backslashes, in double quotes:
  run_shell command="& \"$HOME\Desktop\test\run.bat\" \"$HOME\Desktop\test\notes.txt\""
  A .ps1: run_shell command="powershell -ExecutionPolicy Bypass -File \"$HOME\Desktop\test\script.ps1\" \"$HOME\Desktop\test\notes.txt\""
  A .py file: run_shell command="python \"$HOME\Desktop\test\script.py\" \"$HOME\Desktop\test\notes.txt\""
- If the .bat file does not exist yet and the user asked you to make it, write it with write_file first (plain text, lines
  like @echo off and type "%~1").
- Report what the program printed. If it printed an error, say so; do not claim it worked.
