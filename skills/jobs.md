---
name: jobs
description: questions about your own earlier jobs and whether they worked
triggers: \b(last|previous|prev|earlier|that|the) (job|task|request)\b|\bjob\s*#?\d+\b|\b(did|have|has) (you|u|it|jarvis)\b.{0,40}\b(send|sent|do|done|finish|finished|fill|filled|find|found|make|made|save|saved)\b|/jobs\b|^(?=.*\b(?:jobs?|ur|your|u)\b).*\b(?:pace|speed|rate|success|fail(?:ure)?s?|how (?:long|fast|many)|average|avg|stats?|progress)\b
replaces: pdf,excel,whatsapp,charts,word,slides
---
This is a question about work you already did, not a request to do it again.

1. List each thing the user asked as a separate question (status, count, pace, time per entry, success rate...).
2. Call `jarvis_jobs` with `number`: -1 for "the last job", -2 for the one before, or the job's own number ("job 15" -> 15).
   Call it again on every follow-up; never reuse an earlier answer, the numbers have moved on.
3. Answer each question in order, one line each, quoting the numbers from its result (started, rounds, searches,
   candidates, filed, averages, top reasons). If a number is not there, say "not recorded". If the log shows an error
   or the job failed, say so plainly.
4. No filler: no "if you need further assistance", and do not restate the task text.
5. Do not redo the job, write new files or send anything unless the user then asks for that.
