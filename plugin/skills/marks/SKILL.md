---
name: marks
description: Go through the places the user marked in diffmage
argument-hint: "[file or folder]"
disable-model-invocation: true
allowed-tools: mcp__plugin_diffmage_diffmage__get_marks, mcp__plugin_diffmage_diffmage__set_mark_handled
---

Call the diffmage `get_marks` tool, with your diffmage session_id if you have one: then it also returns the marks in
every other repository you edited in this session. If given, limit it to: $ARGUMENTS

Go through the marks one by one, leaving out those already handled. Read the surrounding code before answering.
Answer the question or judge the concern honestly, and suggest an improvement where one is worthwhile. Do not edit
code unless the user asks for it in this conversation. After answering a mark, call `set_mark_handled` with its id, path and your session_id. Marks are
cleared by the user, in diffmage.
