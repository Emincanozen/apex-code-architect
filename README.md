# Apex Code Architect

[![CI](https://github.com/Emincanozen/apex-code-architect/actions/workflows/ci.yml/badge.svg)](https://github.com/Emincanozen/apex-code-architect/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**What breaks if I change this file?** An agent skill, and a small script that also works alone, to answer that before a multi-file edit and to check it again after.

The script reads imports in Python, JavaScript, TypeScript, Vue and Svelte (tsconfig aliases and workspaces included), lists the files and tests that depend on the one you are about to change, and writes nothing. It needs Python 3.10 or later and no package.

## Example

Run on [tiktok-live-arena](https://github.com/Emincanozen/tiktok-live-arena), before touching `src/store.js`:

```console
$ python3 scripts/ast_blast_radius.py ../tiktok-live-arena --file src/store.js
Scanned 14 source files in `/work/tiktok-live-arena`.

## src/store.js
- Direct dependents (2): `server.js`, `src/leaderboard.js`
- Indirect (0): none found
- Tests that reach it (0): none found

Static view only: dynamic imports, dependency injection, HTTP routes, SQL and config strings are invisible here. Search the changed names as text too.
```

"Tests that reach it: none" is the useful line here: the smoke test starts the server as a separate process, so no import links it to this file.

## Install the skill

```bash
npx skills add Emincanozen/apex-code-architect
```

Or clone it into the skills folder of your agent, for example `~/.claude/skills/apex-code-architect` (Claude Code) or `~/.agents/skills/apex-code-architect` (Codex). [`SKILL.md`](SKILL.md) tells the agent how to order the edits, what to test before and after, and how to report what was not checked.

## Use the script alone

| Command | Answer |
|---|---|
| `python3 scripts/ast_blast_radius.py REPO` | The most depended-on files, the most complex functions, broken imports |
| `… REPO --file src/a.ts` | Dependents and tests of one file (repeatable) |
| `… REPO --changed` | The same for every file changed since `HEAD`, or `--changed main` |
| `… REPO --changed --strict` | Exit code 1 if an import broke, a file no longer parses, or a function you changed went over the limit and got worse |

`--max-complexity` sets the limit (12 by default) and `--format json` gives the same report for another program.

## Limits

- It sees imports. It cannot see HTTP routes, SQL, JSON keys, configuration strings, dynamic imports or a client in another repository. Search the names as text too.
- JavaScript is read with patterns, not with a full parser: its complexity figures are approximate, and inline callbacks count in the function around them.

## Changed in December 2026

The script was rewritten. `--file`, `--changed`, aliases, workspaces and the list of tests are new. `--strict` no longer fails on complex functions that were already there. The "blast radius score" is gone, and the JSON fields have changed.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
