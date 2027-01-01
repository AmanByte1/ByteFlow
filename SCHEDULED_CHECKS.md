# Scheduled checks (experimental)

ByteFlow can run repeatable, bounded **local read-only** browser checks. This is
an explicit schedule, not background surveillance. You choose the URL, goal,
exact visible verification phrase, installed Ollama model, interval and run limit.

```shell
byteflow schedule create https://example.com "Check the published page" --expect "Example Domain" --model llama3 --every 3600 --max-runs 12
byteflow schedule list
byteflow schedule tick
byteflow schedule pause SCHEDULE_ID
byteflow schedule resume SCHEDULE_ID
```

Each tick runs **at most one** due occurrence with a fresh isolated browser.
If the verification phrase is visible immediately, no model inference is required; otherwise the configured local model is prepared on first use.
Schedule ticks can be executed manually or wired to a local OS scheduler by
the operator. ByteFlow does not install a service or wake a sleeping computer.
No remote API, logged-in profile, form submission, payment or arbitrary shell
command is available to the scheduled agent. A blocked/uncertain result pauses
the schedule (or finishes it at its explicit run cap) instead of silently repeating the action. Inspect `last_result`; finished does not itself mean verified. The default is to finish
when the expected exact visible text is observed; use `--keep-checking` to
continue until the explicit check cap. No catch-up bursts after downtime.

Use the shared local task database (`--db PATH` if desired). Each check receives
a fresh task ID; inspect it with `byteflow task show TASK_ID`. No page content,
model output or credentials are stored. Exact expected text observed verifies
only that condition; it does not establish factual correctness or a complete
search. Failure to find the text is not proof that it is absent.

If a process crashed after claiming a scheduled check, verify it has stopped,
then use `byteflow schedule recover SCHEDULE_ID`. An incomplete check is
recovered without replay and then paused; explicitly resume if appropriate.
The operator must configure an external scheduler to invoke `tick` periodically.
