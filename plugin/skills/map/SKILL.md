---
name: map
description: Look at what diffmage's Map found (large files and functions, low test coverage) and suggest what to fix
argument-hint: "[file size, function size or coverage; file or folder]"
disable-model-invocation: true
allowed-tools: mcp__plugin_diffmage_diffmage__get_map
---

Call the diffmage `get_map` tool. If given, focus on: $ARGUMENTS (a map's name, or a file or folder for path_prefix)

diffmage only reports what it measured; you and the user decide what to fix. Summarise the findings in a few lines,
worst first. For the ones worth fixing, read the code and suggest a plan: for a large file, what to move out and
where, by responsibility, using the functions it lists; for a long function, how to split it; for low coverage,
which tests would run the lines it names. Say when a finding is fine as it is. Then continue with the user on
whatever they choose. Call `get_map` again after changes to see what is left.
