# Decisions

Every decision made in this project, in order, with the reason. Updated and committed after each prompt.

## Prompt 1 — Project kickoff and first two agent prompts

- **D1. The system has seven agents:** frontend, backend, data modelling, web fetching, product architect + designer, refactoring, QA/test generation. *Source: user.*
- **D2. No ORM anywhere.** The data modelling agent owns schemas and SQL; other agents use plain drivers and explicit SQL. *Source: user.*
- **D3. Only the backend and product architect + designer prompts are built now,** and nothing else (no code, no scaffolding). *Source: user.*
- **D4. Agent prompts are stored as markdown files in `prompts/`,** one file per agent. *Why: easy to version, diff and load into an agent runtime later.*
- **D5. Product architect is upstream of all agents and its spec is the source of truth.** It writes specs, not code. *Why: contract-first handoffs stop the specialists from guessing.*
- **D6. The backend agent never authors schemas or migrations.** It requests them from the data modelling agent and writes only application queries. *Why: keeps one owner for the data layer.*
- **D7. Third-party APIs are never used from memory.** Both agents route verification through the web fetching agent. *Why: API docs go stale.*
- **D8. Both prompts require a fixed handoff format** so agents can pass work to each other predictably.
- **D9. The architect asks at most 5 questions, in one batch, each with a default.** *Why: avoids stalling on back-and-forth.*

## Prompt 2 — Logging and commit workflow

- **D10. `PROMPT_LOG.md` records each user prompt verbatim,** plus what it produced. *Interpretation: "every prompt that we write" is read as the prompts given in this project's conversation; the agent prompts themselves already live in `prompts/`.*
- **D11. `DECISIONS.md` records every decision with its reason and source.**
- **D12. After every prompt: update both logs, commit, and push to `origin/main`.**
- **D13. Add `.gitignore` excluding `.env`.** *Why: an untracked `.env` was sitting in the repo and must never be committed or pushed.*
