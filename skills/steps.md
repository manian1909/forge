---
name: steps
description: requests with several steps in a row (X, then Y, after that Z)
triggers: \band then\b|\bafter (that|this)\b|\bafterwards\b|\bfollowed by\b|,\s*then\s+\w+|\bfirst\b.{3,}\bthen\b
---
This request has several steps. Do them one at a time, in exactly the order they are written, and see each result before
you start the next.

- Do not skip a step, merge two steps or reorder them, even if a later step looks easier.
- Only sleep, shut down, restart and sign out stop everything after them. If one is written before other steps, do the
  other steps first and say so in your answer. Locking the screen does not stop anything: do it where it is written.
- A step that needs the user's yes (sending a WhatsApp message) waits for it. If it is refused, say so and carry on with
  the steps after it.
- End with one line per step: what was done, or why it was not.
