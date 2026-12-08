## Documentation

After every code change, check whether README.md is still accurate and update it in the same step.
This applies to new or changed commands, configuration, environment variables, features and behavior.
Pure refactorings, tests and internal fixes with no visible effect don't need a README entry.

## Explaining changes

I want to understand every change, not just receive it. After every code change, end your reply
with a detailed explanation in German:

- Go through the changed files one by one, in an order that builds understanding (foundations
  first, then what builds on them), with a clickable link to each file and the relevant lines.
- For each file: what changed, why it was needed, and how the new code works. Show the important
  lines as short code snippets instead of describing them abstractly.
- Explain the Python, library or SDK concepts the change relies on (e.g. context managers,
  ContextVar, asyncio locks, pytest fixtures) the first time they appear, briefly and with the
  concrete example from this code.
- Name the design decisions and trade-offs: which alternatives existed and why this one was chosen.
- Explain what the tests check and why those cases matter.
- Point out anything that is unfinished, risky, or that I should check or decide myself.
- Close with one or two sentences on the idea behind the whole change.
