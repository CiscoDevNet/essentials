---
description: Author skills in skills/ and rules in instructions/, then deploy them with APM. Never add or edit files in .agents/skills/, .cursor/rules/, or any other agent rules/ directory by hand.
applyTo: "**/.agents/skills/**,**/.cursor/skills/**,**/.claude/skills/**,**/.cursor/rules/**,**/.claude/rules/**,**/.windsurf/rules/**"
---

# APM Sources

[APM](https://microsoft.github.io/apm/) deploys skills and rules into the directories each
agent reads. Those directories hold build output. Author in the source directory and let
APM write the copy.

| To add or change | Author it in | APM deploys it to |
| --- | --- | --- |
| A skill | `skills/<name>/SKILL.md` | `.agents/skills/<name>/` |
| A rule scoped to files | `instructions/<name>.instructions.md` | `.cursor/rules/<name>.mdc`, or the host's `rules/` directory |

Never create, edit, or delete files in `.agents/skills/`, `.cursor/skills/`,
`.cursor/rules/`, or any other agent's `rules/` directory by hand. `apm install` overwrites
hand edits, and a file APM does not track never reaches the other agents the repo targets.

Microsoft's own APM repo follows the same split: skill sources live under
[`packages/autopilot/<name>/`](https://github.com/microsoft/apm/tree/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/packages/autopilot),
and APM deploys them to
[`.agents/skills/<name>/`](https://github.com/microsoft/apm/tree/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/.agents/skills).
GitHub's Data Forge demo makes the same rule explicit for its generated client files:
`SKILL.md` is the only hand-maintained source, and everything derived from it is never
edited ([`AGENTS.md`](https://github.com/githubevents/build-once-run-on-any-agent/blob/2cf8ee86934bbced1217b47f9690b89c4bd4989a/demos/dataforge/AGENTS.md)).

## Add a skill or rule

1. Write the source under `skills/` or `instructions/`.
2. Declare it in `apm.yml`:

   ```yaml
   dependencies:
     apm:
       - path: ./skills/my-skill
       - path: ./instructions/my-rule.instructions.md
   ```

3. Run `apm install`, or the repo's wrapper for it.
4. Run `apm audit --ci`. It replays the install in a scratch directory and fails on deployed
   files that were edited by hand, left orphaned, or not reinstalled after a source change
   ([APM CI/CD guide](https://github.com/microsoft/apm/blob/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/docs/src/content/docs/integrations/ci-cd.md)).
   It plays the role of the `--check` mode in Data Forge's
   [`package.mjs`](https://github.com/githubevents/build-once-run-on-any-agent/blob/2cf8ee86934bbced1217b47f9690b89c4bd4989a/demos/dataforge/scripts/package.mjs),
   which fails CI when a generated file is stale.
5. Commit the source, `apm.yml`, `apm.lock.yaml`, and the deployed files together.

To change an existing skill or rule, edit the source and rerun steps 3 and 4. If a deployed file
has no source, because `apm.lock.yaml` does not list it, move it into `skills/` or
`instructions/` before changing it.

A third-party skill is an APM dependency too. Declare its git source in `apm.yml` instead
of copying it into `.agents/skills/`.

## What does not fit an instruction

An instruction's frontmatter holds only `description` and `applyTo`, so APM cannot deploy
a rule that applies in every conversation. Put always-on guidance in `AGENTS.md`. Guidance
tied to a task rather than to files becomes a skill.

## Sources

- Microsoft APM, at commit `be0e43a`:
  [`packages/autopilot/`](https://github.com/microsoft/apm/tree/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/packages/autopilot),
  [`.agents/skills/`](https://github.com/microsoft/apm/tree/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/.agents/skills),
  and the [CI/CD guide](https://github.com/microsoft/apm/blob/be0e43a11ba4bdc36edb5d76f160e1feaf36a71d/docs/src/content/docs/integrations/ci-cd.md).
- [githubevents/build-once-run-on-any-agent](https://github.com/githubevents/build-once-run-on-any-agent/tree/2cf8ee86934bbced1217b47f9690b89c4bd4989a),
  the demos for Andrea Griffiths,
  [Build once, run on any agent: A practical guide to agent skills](https://github.blog/ai-and-ml/github-copilot/build-once-run-on-any-agent-a-practical-guide-to-agent-skills/),
  The GitHub Blog, November 12, 2026.
