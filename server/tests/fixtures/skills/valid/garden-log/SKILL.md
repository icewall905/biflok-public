---
name: garden-log
description: Record what was planted, sowed or watered in the kitchen garden.
triggers:
  - \b(planted|sowed|watered)\b
  - garden bed
tools: [notes.append, notes.read]
---

Record what changed in the kitchen garden with `notes.append`, naming the bed
and the date. Read the checklist under references before answering.
