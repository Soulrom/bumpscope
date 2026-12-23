# Design: `bumpscope check` v0.3, a report for coding agents

This is the source of truth for building v0.3. Read it before starting any step.
Each step is its own branch, PR and GitHub issue in the v0.3 milestone; every PR says
`Closes #N`.
Terms in **bold** are defined in [`CONTEXT.md`](../../CONTEXT.md).

## Context

Much code is now written by a coding agent on the user's behalf. When it updates a package, the
agent works from what it remembers of the API, which may be older than the release, or spends
time searching for it. bumpscope already knows which changes touch the project. v0.3 gives
that to the agent in a form it can act on.

The v0.2 report says what was removed and where it is used. It does not say what the API looks
like now, so the agent still has to search for that.

The principles stay the same: bumpscope calls no model, needs no API key and never edits code.
The user's agent runs bumpscope and reads its output.

### What was checked before writing this

- griffe gives the signature of a function in both versions (`Function.signature()`). Both are in
  the wheels `diff` already downloads. For `httpx.Client` 0.24.1 -> 0.28.0, the new signature has
  one parameter the old one lacks: `proxy: ProxyTypes | None = None`.
- The new signature of `httpx.Client` is about 750 characters, so signatures are shown once per
  changed object, not once per **Usage**.
- `check httpx --from 0.24.1 --to 0.28.0` works after the update too: exit code 1 while the code
  still passes `proxies`, 0 once it is fixed.

## Settled decisions

### Content

1. **Facts only.** The report never suggests a fix. "`proxies` was removed, `proxy` was added" is a
   fact; "replace `proxies` with `proxy`" is a guess static analysis cannot prove.
2. **For each Breaking change with an Impact**, the report shows:
   - the change, by its **Public path**;
   - for a function, method or class call that still exists: the new signature, and the
     parameters added since the **From version**;
   - for a removed object: the public names added to the same module or class, at most 10. They
     help with renames but may invite a wrong guess, so step 5 decides whether they stay;
   - every **Usage**: file, line and the source line itself.
3. **What was not checked is always stated**: **Unchecked packages**, **Unparsed files** and the
   limitation note. An agent takes "no impact found" at face value more easily than a person.
4. **Only affected packages get details.** Packages without Impacts are one line, as in v0.2.
5. **No changelog text.** It explains why an API changed, but it is third-party prose that could
   carry instructions aimed at the agent. Revisit after the measurement in step 5.

### Format

6. **`--format agent`** on `check`, next to `text` and `markdown`: plain text, no colors, no
   wrapping, UTF-8, no spinner. Grouped by package, then by change, then Usages, so a change
   used in 30 places is described once.
7. **Layout**:

   ```text
   bumpscope: 1 of 14 updates affects this code

   ## httpx 0.24.1 -> 0.28.0

   httpx.Client(proxies): parameter was removed
     added parameters: proxy: ProxyTypes | None = None
     new signature: httpx.Client(*, auth: AuthTypes | None = None, ..., trust_env: bool = True)
     used in:
       app/client.py:5: client = httpx.Client(proxies=PROXIES)

   recheck after editing: bumpscope check httpx --from 0.24.1 --to 0.28.0

   ## Not checked

   internal-sdk 2.1.0: not installed from PyPI
   app/old.py: line 3: invalid syntax
   Method calls on instances are not analyzed, so run the project's tests as well.

   ## No impact found (12)

   rich 13.7.0 -> 15.0.0, click 8.1.7 -> 8.3.0, ...
   ```

   The `...` in the signature is only for this document: signatures are printed in full.
8. **Size cap** of about 25,000 characters, because agents cut long command output, and not
   always visibly. NO IMPACT FOUND is trimmed first, then Usages, then whole changes from the end,
   each ending with "and N more". "Not checked" is never cut. The report then names the command
   that shows one package in full.
   `text` and `markdown` do not show signatures in v0.3.
9. **Exit codes** stay as they are: `1` Impacts, `2` something was not checked, `0` otherwise.

### Checking again after the update

10. **The report prints the command for a Recheck** with both versions. It is needed because,
    after the update, `.venv` holds the new version and a plain `check` says "up to date" even if
    the code was not fixed. When the project is not the current folder, the command includes
    `--project`: without it, the wrong folder would be checked and could look clean.
11. **A remaining Impact is not always a mistake.** Some match rules cannot see a fix: a call that
    passes a moved positional parameter in its new place still matches. The report says so for the
    kinds this applies to.

### Reaching the agent

12. **Publish on PyPI**, so an agent can run `uvx bumpscope check` without cloning. The name
    `bumpscope` was free on 2026-12-23.
13. **A short instruction** in the README that users copy into `AGENTS.md` or `CLAUDE.md`: run the
    check before updating a package, fix the Impacts, run the recheck command and the tests.
14. **Not in v0.3**: an MCP server and a JSON format. Agents can already run commands. Add JSON when
    a program, not a model, needs the report.

### Roadmap

15. v0.3 becomes the agent report. v0.4 stays accuracy on real update pull requests. Scheduled runs
    and chat notifications move to v0.5.

## Steps

Before step 3: #26 (extra paths in `diff`) and #25 (uses that are not detected). A missed use
matters more when an agent acts on the report.

1. **Design docs**: this file, the README roadmap, **Recheck** in `CONTEXT.md`.
2. **Publish on PyPI**: release workflow, README install instructions.
3. **Signatures in the model**: `apidiff.Change` gets the new signature, the added parameters and,
   for a removed object, the names added next to it. No output changes.
4. **`--format agent`**: `render_agent(report)` in `report.py`, the source line in `Usage`, the size
   cap and the recheck command.
5. **Measure**: the same updates done by Claude Code with and without the report, several runs
   each, on three to five open-source projects with a real breaking update and a test suite.
   Compare whether the tests pass, tokens used and searches made. Adjust the layout from the
   results, then add the README instruction.
