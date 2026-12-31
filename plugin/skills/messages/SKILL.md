---
name: messages
description: Propose commit messages for what the user reviewed in diffmage
disable-model-invocation: true
allowed-tools: mcp__plugin_diffmage_diffmage__get_commit, mcp__plugin_diffmage_diffmage__propose_messages
---

Call the diffmage `get_commit` tool, then `propose_messages` with 3 to 5 clearly different messages in the style
of the recent ones. A short first line; add a body only where the reason is not obvious. Describe the change itself:
do not quote the chat, and add no trailers. Do not commit anything. Then say in one line that they are in diffmage.
