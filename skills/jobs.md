---
name: jobs
description: questions about your own earlier jobs and whether they worked
triggers: \b(last|previous|prev|earlier|that|the) (job|task|request)\b|\bjob\s*#?\d+\b|\b(did|have|has) (you|u|it|jarvis)\b.{0,40}\b(send|sent|do|done|finish|finished|fill|filled|find|found|make|made|save|saved)\b|/jobs\b
replaces: pdf,excel,whatsapp,charts,word,slides
---
This is a question about work you already did, not a request to do it again.

1. Call `jarvis_jobs` (with `number` for one job, for example the last one in the list) and read its status, answer
   and latest log lines.
2. Answer from that: what the job did, and whether it worked. Quote the tool's result line when it says what was sent,
   saved or found. If the log shows an error or the job failed, say so plainly.
3. Do not redo the job, write new files or send anything unless the user then asks for that.
