---
name: explain
description: Explain local changes, named files or a pull request in diffmage
argument-hint: "[files or PR number]"
disable-model-invocation: true
allowed-tools: mcp__plugin_diffmage_diffmage__activate, mcp__plugin_diffmage_diffmage__get_change, mcp__plugin_diffmage_diffmage__put_explanations
---

If diffmage is not active in this session, call its `activate` tool first.

Call `get_change` (limit it to these, if any: $ARGUMENTS; a number is a pull request), then `put_explanations` for each
file. Also replace existing explanations that are outdated or fall short, by writing them again for the same lines.
Follow the returned `how_to_write`. For unchanged code, a pull request, or code this session did not write, explain
what and how, and leave why empty. Do not change any code.
