# Jarvis: a personal AI assistant that lives on your laptop

Jarvis is a full personal assistant built around **Forge**, a model I fine-tuned myself (Qwen3-8B, QLoRA) and run
offline on an ordinary gaming laptop with a **4 GB RTX 3050**. You talk to it, type to it in a terminal, or message it
from your phone on WhatsApp. It acts on the PC, runs jobs in the background for days, researches topics on its own,
and learns from its own mistakes.

No cloud subscription, no data leaving the machine unless a tool you asked for needs the internet.

## At a glance

| | |
|---|---|
| Model | Forge 3: Qwen3-8B fine-tuned with QLoRA on Kaggle (free T4), 5 GB `Q4_K_M` GGUF, runs in Ollama or llama.cpp |
| Hardware | i5-12450H, 16 GB RAM, RTX 3050 Laptop 4 GB VRAM, Windows 11 |
| Speed | about 9 tok/s generation, 8k context, flash attention + q8_0 KV cache |
| Reliability | **98.0%** on a 1,665-case stress bench (forge3; 85.4% with no help from the agent's safety nets) |
| Tools | 29 tools the model can call |
| Code | about 18,000 lines of Python, 743 tests (742 pass; one timing-flaky voice test), 280+ commits |
| Ways in | voice ("Jarvis, ..."), terminal (`jarvis`), WhatsApp from the phone, Google Tasks, scheduled routines |

## Services and what each one does

### 1. Talking to it

- **Voice wake word** (`voice.py`): say "Jarvis" and the request, in one breath or after a beep. Utterances are cut by
  room noise level, a fast Whisper model checks for the wake word, a larger one transcribes.
- **Your own words** (`vocab.py`): Whisper leans towards your app names, folders, contacts and songs, and corrects
  them after transcription.
- **Speaking back** (`speech.py`): natural neural voices (edge-tts) with an offline fallback.
- **Voice modes** (`voicemodes.py`): "auto mode", "ask mode", "speak on", "run this in the background".
- **Face** (`avatar.py`): a small always-on-top window that listens, talks (moving mouth, blinking) and hides during
  games and full-screen video.
- **Terminal UI** (`tui.py`, `chat.py`): `jarvis` for a session, `jarvis -p "..."` for one task. `/context`, `/compact`,
  `/usage`, `/undo`, `/retry`, `/auto`, `/key`, `/bg`, `/jobs`, `/cancel`, `/standby`, `/listen`.

### 2. Acting on the PC

- **Code and shell** (`tools.py`): run Python and PowerShell, read/write files, list folders. Python, shell and file
  writes ask first unless auto mode is on.
- **Sandbox** (`jail.py`): commands run as a Windows low-integrity process that can read everything but write only
  inside its folder. New write folders are approved once and remembered.
- **Desktop** (`desktop.py`, `media.py`, `pc.py`): open sites, apps and folders, play a song, control volume and media
  keys, read the clipboard, read the screen with a vision model, type into the app in front, press keys, find your
  files by what they are about.
- **Power** (`desktop.power`): lock, sleep, shutdown, restart, sign out. Shutdown waits 60 s so "cancel shutdown"
  always works; "don't shut down" is understood as not a shutdown.
- **Quick commands with no model** (`commands.py`): "next song", "vol to 40%", "play <song>", "lock", "battery", "time"
  run instantly; the 8B model is only used when needed.
- **Office files** (`skills/`, `assistant/pylib`): Word, Excel (formulas baked in, real charts), PDF, slides, charts,
  from tested recipes the model is shown next to the request.
- **Lecture PDFs** (`explain.py`, `vision.py`): explain a PDF in the chat, figures included (described by a vision
  model, because Forge is text-only).

### 3. Your day

- **Alarms and reminders** (`alarms.py`): "wake me up at 6:30", "remind me in 10 minutes to drink water". They ring
  even when Jarvis is closed, and can **call your phone** (`phonecall.py`, Twilio).
- **Timetable** (`timetable.py`): today's lectures for "good morning", an alarm before each class.
- **Memory** (`memory.py`): "remember that my exam is on Friday" is kept and used in later answers.
- **Routines** (`routines.py`): one phrase runs several steps ("good night" -> lights off, alarm, music).
- **Email, Google Tasks, WhatsApp messages, radio, VPN** as tools.

### 4. From the phone

- **WhatsApp inbox** (`wa_inbox.py`, `whatsapp.py`): write `jarvis <request>` in your own "Message yourself" chat; the
  standby worker runs it and replies there. Approvals are asked in the chat (`jarvis yes` / `jarvis no`). A stuck
  browser is detected and restarted on its own.
- **Google Tasks inbox** (`gtasks.py`): the same through a task list.
- **Phone extras** (`phone_extras.py`): `jarvis claude <request>` hands a request to Claude Code on the PC;
  `jarvis switch model to forge3` changes the local model.
- Files Jarvis made are sent back to the phone.

### 5. Background jobs that always finish

- **Standby worker** (`tasks.py`): a queue on disk. The whole conversation is saved before every model call, so a
  crash, reboot or pause resumes exactly where it stopped.
- **Governor** (`governor.py`): Jarvis shares the laptop politely. It steps aside for games, heavy apps, other GPU
  users and low RAM, unloads the model to free about 4 GB, and carries on when there is room again. A full-screen
  browser (a video) does not stop it.
- **Repeating jobs**: "regular job: ..." runs for ever, one round then a rest. Several repeating jobs **take turns**.
  A message typed in the terminal always goes first.
- **Posting hunts** (`harvest.py`): "find internships for 2027 into a sheet" reads job boards and APIs with code,
  checks each posting against your rules, and only asks the model to fill one form per page.

### 6. Research jobs

`research.py`, `catalog.py`. "Research X and write it up", or "regular job: research papers on Y".

- **Wide sweeps with no model**: several searches per topic each round, each one going a result page deeper (up to 8),
  across several search engines; a site cannot fill a round on its own.
- **Real papers**: arXiv, Semantic Scholar and OpenAlex when the request is about papers, plus the **citations** and
  **references** of every paper it keeps (where the overlooked good ones are).
- **Nothing found is lost, nothing is stored twice**: one SQLite catalog per job. The address, the paper's title and
  a fingerprint of the page text are indexed, so "have I seen this?" is one lookup; one arXiv paper counts once
  whether it turns up as abs, html, pdf or DOI. Full-text search (FTS5, bm25) ranks what to read next.
- **The model only judges**: one small JSON form per page or abstract ("is this close, what is it, how does it relate").
- **It never runs dry**: when the model has no new search ideas, code makes new angles (web-style for the web,
  paper-style for papers), then searches seeded by what was kept ("open source alternatives to OpenJarvis"), and
  links named in a kept page are followed.
- **Cheap filter first**: a paper sharing under 2 words with the topic is set aside by code, with no model call.
- **The write-up** (Markdown or Word): what was read and judged close, then every other find, best match first.
- Measured on a real 7-hour run (running LLMs faster on a 4 GB GPU): **7,418 unique items collected, 448 read,
  265 kept**, mostly real papers (speculative decoding, quantization, offloading, edge LLMs). See the research judge
  bench below for how good the keep/drop decision is.

### 7. Getting better on its own

- **Experience** (`experience.py`): tool-using tasks that worked are remembered and the closest one is shown next time.
  `/good`, `/bad`, `/learn`.
- **Failure diary** (`failures.py`): every time the agent had to push the model (it promised instead of acting, gave
  up after an error, refused), the turn is saved. `daily.py` checks Jarvis once a day and sends what it got wrong
  to the next training round.
- **Research judge data** (`scripts/export_research_judge.py`): every research verdict is logged; hand-labelled pages,
  including the ones the model got wrong with the right answer, become training rows.
- **Training pipeline** (`data/`, `training/`, `kaggle/`): teacher-generated tool-use data run with real tools, quality
  filters, a 2,650-case training set disjoint from the stress set, one-cell Kaggle training, GGUF export.

### 8. Safety nets in the agent

`agent.py`: the model is pushed when it only announces an action, stalls ("one sec"), thinks aloud, promises with no
tool call, or says "couldn't find it" without opening a page. Tool gating gives each request only the tools it needs.
Shape-only skill examples are not run as code. Power commands cannot go through the shell. Customer-service closing
lines are cut by code.

### 9. Hybrid and remote

- `router.py`: local model by default, an OpenAI-compatible remote API for what the laptop cannot do.
- `remote/`, `REMOTE.md`: use the laptop's Jarvis from elsewhere.
- `cluster/`, `scripts/train_round.py`: training rounds on a remote GPU machine.

## Measured

| Bench | Result |
|---|---|
| Stress bench, 1,665 generated cases, real agent, stand-in tools (`python -m bench.stress`) | forge3 **98.0%**, forge-open 87.0% |
| Outcome bench, 76 real tasks graded by result (`bench/`) | Forge 88%, same as stock qwen3:8b |
| Held-out set, never tuned on | 88% (30/34) |
| Research judge, 80 hand-labelled abstracts (`python -m bench.research_judge`) | precision 71.7% to **80.0%**, recall 97.1% to **94.1%**, 27 s to **12 s** per item (see below) |

### How the research judge was tuned (2026-11-27, every version measured on the same 80 labelled abstracts)

| Version | Change | Precision | Recall | s/item |
|---|---|---|---|---|
| v1 | original prompt | 71.7% | 97.1% | 27.2 |
| v2 | stricter: other fields, broad overviews are a no | 76.3% | 85.3% | 21.2 |
| v3 | verdict written last, after "what" and "how it relates" | 43.6% | 100% | 20.7 |
| v4 | verdict first again, surveys allowed | 73.3% | 97.1% | 23.9 |
| **v5** | **v4 + code skips papers sharing under 2 words with the topic** | **80.0%** | **94.1%** | **12.2** |
| v6 | v5 + "would someone doing exactly this use it?" | 86.7% | 76.5% | 11.4 |

v5 is in use: the best balance, and half the model time. Lessons: an 8B talks itself into "relevant" once it has
written how a page relates; a direct yes/no question makes it drop good papers; a cheap code filter beats prompt
wording. All 80 labels (13 of them the model's earlier mistakes, with the right answer) and every failed search plan
are exported as training rows (`data/out/research_judge.jsonl`), so the next Forge learns the judgement itself.

## Run it

```powershell
python scripts\install_jarvis.py      # once
jarvis                                # terminal
jarvis --bg "regular job: research papers on ..."   # background job
```
