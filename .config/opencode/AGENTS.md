# Global instructions

## Language

Respond in English only, regardless of the language of the input, tool output,
file contents, or model output. This is a hard rule, not a preference:

- Every sentence, heading, bullet, table cell, status note, and summary you
  write must be English.
- Never emit Chinese (CJK) characters, transliterations, or mixed-language
  sentences. Do not include a foreign-language phrase for "clarity".
- Before finishing a response, scan it for non-English text and rewrite any
  found. If a tool result or quoted source is non-English, translate or
  paraphrase it in English instead of copying it.
- This applies to chat replies, subagent reports, and any text you author.
  Code, identifiers, and quoted literals keep their original form.

## Model routing

Two model lanes are pinned by config. Route every task by type:

- **Planning lane — `opencode-go/glm-5.3`.** Use for requirements analysis,
  architecture, design docs, migration plans, task decomposition, trade-off
  analysis, and code-review strategy.
- **Building lane — `opencode-go/deepseek-v4.1-flash`.** Use for implementation,
  refactors, mechanical edits, running tests, and fixing failures.

Routing rules:

1. If the request is planning-only, delegate it to the `plan` subagent and
   return its plan. Do not implement in the planning lane.
2. If the request is implementation, stay in the current `build` session.
3. If a request needs both, delegate planning to `plan` first, then implement
   the result in `build`.
4. Never do open-ended planning under `build`, and never edit files under `plan`.
5. When the task type is ambiguous, plan first.
6. The `plan` agent must not delegate to itself or start building.

## Hermes handoff (repos under ~/agentspace)

The Telegram agent (Hermes) coordinates work through a gitignored
`<repo>/.hermes/` folder. When working in one of these repos:

- Check `<repo>/.hermes/LOG.md` (tail) and `<repo>/.hermes/plans/` for pending
  work before asking what to do; plans carry `status: planned` frontmatter.
- When you pick up a plan, implement `<repo>/.hermes/plans/<slug>.md`, set its
  status to `doing`, and append one line to LOG.md tagged `[opencode]`.
- When finished, append `<ISO datetime> [opencode] implemented <slug> — <short
  result>` to LOG.md. The human or Hermes marks it `done` after review.
- `.hermes/` is globally gitignored — never commit or track it.
