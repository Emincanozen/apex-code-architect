---
name: apex-code-architect
description: "Before changing shared code: \"what breaks if I change this?\", \"refactor\", \"rename everywhere\", \"move this module\". Lists the dependent files and tests with a script, orders the edits, then proves nothing broke. Not for reviewing a finished diff or a one-file fix."
---

# Change impact before a multi-file edit

Answer in the language the request is written in.

The bundled script answers one question well: which files, and which tests, depend on the file about to change. Everything else here is what to do with the answer.

`SKILL` below is this skill's folder. The script needs Python 3 only, reads Python and JS/TS (aliases and workspaces included) and writes nothing.

## 1. Before editing

```bash
python3 SKILL/scripts/ast_blast_radius.py REPO --file path/to/file.ts   # repeat --file as needed
python3 SKILL/scripts/ast_blast_radius.py REPO                          # overview of an unknown repo
```

Then search the names you will change as plain text (`rg -n "oldName" .`). The script sees imports. It cannot see HTTP routes, SQL, JSON keys, config strings, dynamic imports, templates, or a client living in another repo.

| What you find | What to do |
|---|---|
| No dependents, no text match | Edit directly |
| Dependents reached by tests | Run those tests first. Without a green run before, a red run after proves nothing |
| Dependents without tests | Write one test at the caller's level that records today's behaviour, see it pass, then edit |
| Broken imports already listed | Note them now, so they are not blamed on your change later |

## 2. Choose the order of the edits

- **Private code**: change it and its callers in one step.
- **A contract someone else reads** (exported signature, JSON shape, database column, event name, URL): add the new form beside the old one, move the callers, remove the old form last. Each step must work alone, because the old mobile app, the cached page or the second server is still running the previous version.
- **Database column**: add nullable, write both, backfill, read the new one, stop writing the old one, drop it in a later release.
- Never rename and change behaviour in the same step: when a test turns red, you could not tell which one did it.
- Do not mix in cleanups nobody asked for. List them at the end.

## 3. After editing

```bash
python3 SKILL/scripts/ast_blast_radius.py REPO --changed --strict       # against HEAD, or --changed main
```

Exit 1 means an import broke, a file no longer parses, or a function you touched went over the limit and got worse. Then run the tests it listed, the type check and the build.

- Complexity: 12 is a signal, not a goal. Only the difference counts. Do not split a readable function just to please the number, and do not touch an old complex function you did not need to change. In JS the count is approximate and inline callbacks count in the enclosing function, so large React components score high.
- If a check fails, fix the cause. After two failed attempts at the same failure, stop and show the exact error: a third guess usually hides the problem.
- No `TODO`, stub, swallowed exception or hard-coded secret in delivered code.

## 4. Report

In the user's language. Brief on what went well, complete on what did not:

1. What changed, and the order used.
2. Dependents: how many, which ones were edited, which were checked and left alone.
3. Commands run and their real result, including anything already broken before.
4. For each remaining risk (routes, config, another repo, a phone build): what could break, and why the checks cannot see it.
5. How to go back (commit or file), and the next step if the old form still has to be removed.

If a check was not run, write "not run" and why. Without access to the repo, give the plan and the exact commands, and say that the dependents are still unknown.
