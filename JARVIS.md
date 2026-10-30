# jarvis: your local model as a terminal command

## One-time setup

```powershell
cd C:\Users\you\local-assistant
pip install -r requirements.txt          # rich + prompt_toolkit are the only new ones
python scripts\install_jarvis.py         # creates the `jarvis` command
```

Open a **new** terminal. That is all. `python scripts\install_jarvis.py --uninstall` removes it.

## Every day

```powershell
jarvis                                   # interactive session in the current folder
jarvis "fix the failing test in app.py"  # start with a task
jarvis -p "summarise notes.txt"          # run one task, print the answer, exit
jarvis --yes                             # autonomous: tools run without asking
jarvis --check                           # is the model server ready?
```

You do not have to start anything first. `jarvis` starts Ollama if it is not running, registers `forge` from the
Modelfile on first use, and loads the model into memory in the background.

The tools work in the folder where you typed `jarvis` (change it with `/ws <folder>`).

## The jarvis folder (sandbox)

jarvis works in `C:\Users\you\Downloads\jarvis` and nowhere else unless you tell it to. Windows itself enforces this:
every command and every piece of code it runs is started as a **low-integrity process** with your own account's token.

| | Allowed? |
|---|---|
| read files anywhere on the PC | yes |
| create, edit, delete files inside the jarvis folder | yes, without asking |
| run Python and PowerShell commands that work inside the folder | yes, without asking |
| write, delete or change anything outside the folder (also registry) | no: Windows answers "access denied" |
| administrator rights, installing software (`pip install`, `winget`, `Install-Module`...) | no: refused before running |

Because the limit is the operating system's and not a check of the command text, `> file`, child processes, Python,
`Set-Content` and so on are all covered. The first launch labels the folder (`icacls /setintegritylevel`, no admin needed).
If you launch with `--workspace X` or `--here`, that folder becomes the only writable one for that session.
`jarvis --no-jail` returns to the old behaviour (asks before each risky tool). `/mode ask` makes it ask even inside the folder.
Not covered: a Windows administrator (UAC) prompt that you click "Yes" on. jarvis refuses to request one, but if one ever
appears that you did not expect, click No.

## What it does

You describe a task; the model picks the tools (run Python, run PowerShell, read/write/list files, search the web,
fetch a page, call a web API), looks at the results and keeps going until it is done. By default it asks before anything that changes
the machine (`run_python`, `run_shell`, `write_file`): answer `y`, `a` (always for this tool this session) or `n`.
Reading and searching never ask. `/auto` switches to fully autonomous.

When an answer contains Python code it runs the code and checks the output before replying (`--no-verify` turns that
off). A reply is stopped after 15 minutes (`--turn-timeout`). Ctrl+C stops the current task and keeps the session.

## Commands inside jarvis

`/help` `/auto` `/mode ask|auto` `/reset` `/clear` `/ws <folder>` `/model <name>` `/stats` `/tools` `/save <file>`
`/remote` `/local` `/backend` (see REMOTE.md) `/exit`. Alt+Enter adds a new line; Up/Down browse history.

| Command | What it does |
|---|---|
| `/context` | how full the model's 8k-token window is, split into system prompt, tool definitions, your messages, replies and tool output |
| `/compact [focus]` | the model summarises the conversation and the summary replaces it. It also happens by itself at 85% full, so long sessions no longer lose their start silently |
| `/usage` (or `/cost`) | tokens read and generated this session, today and in total (kept in `~/.forge/usage.json`) |
| `/undo`, `/retry` | forget the last exchange; or ask the last request again |
| `/skills`, `/skill <name>` | list the how-to notes; force one into your next request |
| `/good`, `/bad`, `/learn on\|off` | keep or forget the last task as an example to copy; turn task memory on or off |
| `/key`, `/key NAME value`, `/key -NAME` | list, save or delete API keys |

## Files: PDF, Excel, Word, slides, charts

Ask in plain words ("make an Excel of my expenses with a total row and a chart", "turn this into a PDF invoice",
"5 slides about X"). The request's words pick a **skill**: a short recipe from `skills/` that is known to run
(reportlab, openpyxl/pandas, python-docx, python-pptx, matplotlib). It is added under your request only when needed,
once per conversation, and the recipe ends by reading the file back, so the model reports what is really in it.
Add your own skills as `.md` files in `~/.forge/skills/` (same header as the built-in ones; yours win on a name clash).

## Live data and web APIs

The `http_request` tool calls any web API (GET runs without asking; POST/PUT/PATCH/DELETE ask first). The `apis` skill
lists free, keyless sources that were checked to work: weather and air quality (Open-Meteo), exchange rates
(Frankfurter), crypto (CoinGecko), stocks and Nifty/Sensex (Yahoo), Indian mutual-fund NAVs (mfapi.in), Wikipedia,
GitHub, Hacker News, holidays, earthquakes, books, arXiv. For an API that needs a key: `/key OPENWEATHER_KEY abc123`.
The model writes `{{OPENWEATHER_KEY}}` and jarvis fills it in, so the key never enters the conversation and is masked
in the output.

## It learns from your tasks (no training)

When a task that used tools ends well, jarvis saves the steps that worked (`~/.forge/experience.jsonl`). When a similar
request comes later, the closest saved example goes with it, so the model copies a working pattern instead of
guessing. `/bad` removes the last one; `/good` keeps one the checks skipped. `python scripts\export_experience.py`
turns them into training rows that `data/build_dataset.py` adds to the next Kaggle run, without the notes, so the next
model does these tasks on its own.

## Long tasks: standby worker and memory sharing

`/bg <task>` (or `jarvis --bg "task"`) hands a task to the standby worker, a hidden background process. Your games
and apps come first:

- When free RAM drops below 1.2 GB, another program keeps the NVIDIA GPU over 15% busy for about 10 s (any game,
  read from `nvidia-smi`), a full-screen app is in front, or an app on your list runs (Genshin is on it by default;
  `/standby heavy game.exe` adds one), the worker stops the reply it is writing and tells Ollama to unload the model. That hands about 3.7 GB of
  RAM and the GPU back to your app.
- When 4.8 GB is free and things have stayed calm for 30 s, the model loads again and the task carries on. If it has
  to pause again within 5 minutes, it waits twice as long each time (up to 16 min), so it never ping-pongs.
- Before every model call, the whole conversation is saved to `~/.forge/tasks/<id>.json`. A pause, a crash, a killed
  process or a reboot only loses the reply being written. The next start resumes from the last finished step, and no
  tool call runs twice.
- If the server errors (Ollama restarting, say), the worker retries with a growing wait. It gives up only after 8
  errors in a row.

`/jobs` lists tasks, `/jobs 2` shows one with its log and answer, and `/cancel 2` stops one. Answers also go to
`~/Downloads/jarvis/results`. `/standby on` starts the worker when you log in (a script in your Startup folder, no
admin rights needed). `/standby` shows the current memory status and settings. The worker's log is
`~/.forge/tasks/worker.log`. To change the thresholds, set `"standby": {"pause_mb": 1200, "resume_mb": 4800}` in
`~/.forge/config.json`.

Normal chat tasks pause the same way, though they skip the full-screen rule, since jarvis itself is in front then.
`--no-governor` turns pausing off.

## Troubleshooting

- `'jarvis' is not recognized`: open a new terminal; if it still fails run `python scripts\install_jarvis.py` again.
- `Ollama has no model called 'forge'`: run `ollama create forge -f Modelfile` in the project folder.
- Slow first answer: the model is loading (5 GB). Later answers are quick. Typical speed is 7 to 9 tokens per second.
- To use the cloud GPU as well, see REMOTE.md and start with `jarvis --llm-mode auto`.

## Defaults you can change

- `/default auto` (inside jarvis) makes it always open in autonomous mode; `/default ask` goes back. Saved in `~/.forge/config.json`.
  `jarvis --ask` asks anyway for one session.
- Refusals are off by default: the model answers and warns instead. `jarvis --allow-refusals` brings the old behaviour back.
- Websites drawn by JavaScript (most modern sites) are read through a headless browser when Playwright is installed:
  `pip install playwright` then `python -m playwright install chromium-headless-shell`. Without it only the title and description are read.

## Speed

The model keeps 22 of its layers on your 4 GB GPU (`PARAMETER num_gpu 22` in the Modelfile). Ollama should run with
flash attention and an 8-bit KV cache, with one model loaded at a time. jarvis sets these when it starts Ollama itself, and
they are saved as user environment variables (`OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`,
`OLLAMA_MAX_LOADED_MODELS=1`) for the tray app. Measured on 2026-10-13 with uncached 1.2k-token prompts:

| Setup | Generation | Prompt reading |
|---|---|---|
| plain Ollama, 22 layers | 9.5 tok/s | ~580 tok/s |
| flash attention + q8_0 KV, 22 layers | 10.7 tok/s | ~590 tok/s |
| flash attention + q8_0 KV, 24 layers | 12.6 tok/s | ~136 tok/s (too little VRAM left for prompt batches) |

22 wins overall because tool results and skill notes are new text that must be read every step. If you see CUDA
out-of-memory errors, lower the number and run `ollama create forge -f Modelfile`.

## Lock, sleep, shut down

Type or say it: "lock my pc", "put the pc to sleep", "shut down my pc", "restart the pc", "sign out", "cancel shutdown".
These run at once with no model, from the terminal, by voice, from `/bg` and from the phone. **Shutdown, restart and
sign out wait 60 seconds**; say or send "cancel shutdown" (or "never mind" by voice) to stop them. "Don't shut down" never
shuts down, and "lock my pc and shut down" only locks. The model has the same thing as a `power` tool, and the shell refuses
`shutdown` and friends. Also instant: "what time is it", "battery", "screenshot" (saved in the jarvis folder).

## From your phone (Google Tasks)

Add a task titled `jarvis "lock my pc"` or just `jarvis play believer on my laptop`; quotes are optional. The task's notes
say "queued as job N" within 20 seconds. Simple commands (lock, play, open, "stop listening", "start listening", "exit")
run straight away without waiting for the model; anything else becomes a normal background job. A job for a PC action
where the model used no tool now ends **failed**, not done.

## Voice (it speaks, it does not listen)

Type `/speak` and jarvis reads each answer aloud. Code blocks are skipped ("the code is on your screen"), links and
markdown symbols are dropped, and speech starts after the first sentence is ready. A new question or Ctrl+C stops it.

- `/speak` toggles it (`/speak on`, `/speak off`, `/speak test`); `/nospeak` turns it off; `/mute` stops talking right now but keeps speak mode on; it is remembered for next time. `jarvis --speak` starts with it on.
- `/voice` lists the voices, `/voice 3` picks number 3 and plays a sample, `/voice rate faster|slower|normal|+10%` changes the speed.
- Two engines, switch with `/voice engine edge` or `/voice engine windows`:
  - **edge**: natural neural voices (US, UK, India, Australia; any name from `edge-tts --list-voices` works, e.g. `/voice en-IN-NeerjaNeural`).
    Needs the `edge-tts` package (`/speak` installs it for you the first time) and internet, and the text of each answer is sent to Microsoft's service to make the audio.
  - **windows**: the voices built into Windows. Fully offline, more robotic.


## Voice: say "Jarvis"

Running `jarvis` in the terminal starts listening at once (`--no-listen` turns it off). Say **Jarvis** and then what you want,
in one breath ("Jarvis, play next song") or after the beep ("Jarvis." ... "volume 60 percent").

- **Quick commands** run immediately and answer with a chime, with no model involved: next/previous song, pause, resume,
  volume up/down/"a bit"/exact ("vol 40%"), mute, "play <song>", "open <app or folder>".
- **Follow-ups:** for 8 seconds after a command you can keep talking without saying Jarvis ("volume down", "previous song").
  After a model answer, free-text follow-ups work in the same window.
- **Modes by voice:** everything you can do with a `/` command: "auto mode", "ask mode", "sandbox mode", "reset", "compact",
  "undo", "speak on", "stop speaking", "list jobs", "standby on", "use the open model", "learning off",
  "run this in the background ...", "exit". "Stop" or "never mind" interrupts a running task (Ctrl+C) or, with none
  running, pauses the music. Quick commands work even while the model is busy.
- **Anything else** becomes your next message in the chat, and the answer is read aloud.
- **Sending mail** is asked back out loud ("send an email to ... saying ... yes or no?").

**Listening on and off:** say "Jarvis, stop listening" (also "go to sleep", "stop the mic", "mute yourself") or type
`/listen off`: the microphone is released and the background service does **not** take it. `/listen on` or "start listening"
(from the phone: `jarvis start listening`) starts again; bare `/listen` shows the state. "Jarvis, exit" quits the chat;
"shut down jarvis" does too, but "shut down my pc" shuts the PC down (after 60 s). The background service obeys "exit" and
"stop listening" as well.

Starts at login: `jarvis --voice-autostart on` (a hidden script in your Startup folder, no admin; `off` removes it).
When you open the terminal chat it takes the microphone over from that background service and gives it back when you quit.

Wrong words are filtered in layers: a speech-detector that follows your room's noise level, a fast Whisper model that checks the
sentence starts with "Jarvis", a confidence check on the command (a doubtful one is dropped, not acted on), a filter for the
phrases Whisper invents from silence, and levelling of quiet microphones. If it cannot hear you: `jarvis --mic-test`
(shows the microphone, whether Windows has it muted, and a live level), `jarvis --list-mics`, `--mic "name"`.
While music plays loudly through speakers the microphone hears it too; say Jarvis a little louder or use a headset.
Playing a song reuses the YouTube / YouTube Music tab that is already open instead of opening a second one.

## Posting hunts without the search loop (`assistant/harvest.py`)

A repeating job that asks for postings in a sheet with a pay bar or a batch year ("find internships above 50,000 a month for
the 2028 batch, details as lines: ..., name the sheet as interns") no longer lets the model drive the search. Code reads the
sources and checks every result; the model is only asked to fill in the fields of one page, in a fixed JSON form.

- **Which jobs:** `/regular <task>` flags the job `harvest` when `harvest.applies(prompt)` is true. Jobs made before this
  keep the agent loop (they have no flag); `tasks.add(prompt, regular=True, harvest=False)` opts out.
- **Sources:** tier 1 (no model, a few seconds): Unstop's public JSON API and talentd.in (schema.org `JobPosting` data plus the
  "Takes batch ..." text). Tier 2: searches built by code (never the same twice), only single-posting addresses, JSON-LD or
  Internshala lines read by code, and at most 3 model calls per round for pages with no structure. Tier 3: up to 5 pages that
  need JavaScript are rendered in headless Chromium, at most 2 model calls. Pages are cached 6 h (`~/.forge/harvest_cache`).
- **Rules** (in code, `harvest.rule_problem`): the pay is a figure, compared per month, a range counts at its **lower** end,
  "above" is strict; the batch year must be stated by a phrase (an "all years" list does not count); the deadline has not
  passed; the role is technical or the eligibility mentions engineering/B.Tech (owner's call: eligibility is enough, so a
  design role that lists B.Tech counts). Then the old `tasks.content_problem` re-opens the link as the final check.
- **One row per round**, then a 60 s gap. A round with no match ends by 600 s with the closest postings (company, role, pay,
  batch, why not, link) in the job log, the notes file and `/jobs N`, then rests 30 min (its pages are cached anyway).
- **The model call** is the OpenAI-compatible `response_format: json_schema` route on Ollama 0.40 (checked with forge-open).
  The native `/api/chat` `format` route also works, but it needs `num_ctx` in `options`, and a value different from the
  server's reloads the model (252 s measured), so it is not used. A reply that is not JSON, lacks a role/company, has no
  pay figure, or quotes a pay text that is not on the page drops the page; it is never retried.
- **Check it live:** `python scripts/harvest_check.py "<prompt>"` runs one round in a scratch folder with a cold cache and
  prints a timeline and the time to the first row.
- **Measured 2026-10-30** (job 20's prompt, 3 cold runs): first row after **14.0 s, 13.9 s, 10.1 s** (median 13.9 s; limit
  120 s). All three filed Google's UX Design Intern (₹1L-1.5L a month, batch 2026-2029, B.Tech listed) from talentd after the
  final check re-opened the link. Unstop (150 postings read in 4-9 s) had no posting above ₹50,000.
