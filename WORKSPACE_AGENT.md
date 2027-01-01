# ByteFlow workspace automation

The workspace agent uses the same local model transport and SQLite task
checkpoints as the browser agent. It is an opt-in, local-only capability for
researching a selected project or document folder, and creating a reviewed report.

```shell
byteflow workspace create ./my-project "Read the project documentation and draft a release summary" --output report.md
byteflow task list
byteflow workspace run TASK_ID --model qwen2.5-coder:1.5b
byteflow task show TASK_ID
```

The agent has four bounded tools: list visible text files, read one eligible
text file, search literal text, and prepare a new draft at the operator-selected
filename. Before writing the proposed content, the CLI displays the complete
draft and asks for confirmation. It then creates the new file (never overwrites)
and compares the stored text against the approved draft.

The model never receives shell execution, arbitrary desktop access, direct network
access, hidden paths, obvious credential filenames, traversal outside the selected
folder, symlinks or junctions. Do not select your home directory or whole disk;
choose a specific project folder. This is a scoped tool policy, not an OS-level
security sandbox. Existing ordinary project files could contain sensitive material;
choose your workspace carefully. The task will not use a remote model for
workspace content. SQLite checkpoints retain the task goal, selected folder,
output filename, step count and tool-action events, not file contents or draft text.
The resulting report stays in the selected workspace. Resume opens a fresh
tool context and does not replay writes or overwrite previously created files.

The browser and workspace agent use separate command entry points and share
`byteflow task list/show/cancel/recover`. A deterministic output read-back
verifies that the approved draft was created, not that every claim in the text is
factually correct; inspect its contents before sharing. This initial workspace
integration is tested with local fixture files and deterministic model proposals.
