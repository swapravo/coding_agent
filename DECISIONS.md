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

## Prompt 3 — PRD-only output and ASD-STE100 writing

- **D14. No agent writes code, SQL or schemas.** Each agent outputs a PRD only. *Source: user. This supersedes D6's wording that the backend agent "writes application queries": it now writes none.*
- **D15. Two PRD types:** the Product PRD (architect + designer) and the Backend PRD (backend agent). The Backend PRD takes the Product PRD as input. *Why: keeps product intent and backend detail separate, with one source of truth upstream.*
- **D16. Both prompts follow ASD-STE100 Simplified Technical English.** The writing rules are written into each prompt, and the agents must also write their PRDs in that style. *Source: user. Why: the PRDs are read by other agents and by non-native readers; short, exact sentences reduce misreading.*
- **D17. The ORM ban stays,** but now as a required constraint line in every PRD instead of a coding rule. *Why: the PRD is where the constraint reaches the implementers.*
- **D18. Each requirement has a unique ID** (PR-xxx, BE-xxx, BR-xxx) **and Given/When/Then acceptance criteria.** *Why: every requirement must be testable and traceable.*
- **D19. Priority labels are High, Medium, Low.** *Why: "should" and "may" are not allowed for requirements in the STE style, so "Should-have" and "Could-have" were dropped.*
- **D20. "Must" marks a requirement; "should", "may", "could" and "might" are banned.** *Why: STE uses one word for one meaning.*
- **D21. Schemas and SQL stay with the Data Modelling Agent,** but as requirements (a Data PRD), not code. *Assumption: the user's "agents output PRDs only" applies to all seven agents. Confirm when that prompt is written.*
- **D22. Implementation of the PRDs is out of scope for this system** for now. *Assumption: people or other tools build from the PRDs. Confirm with the user.*

## Prompt 4 — All seven agents output PRDs only; flesh out the rest

- **D23. Confirmed: all seven agents output PRDs only.** D21 is now confirmed by the user. *Source: user.* D22 (implementation is outside this system) is still an unconfirmed assumption.
- **D24. Seven PRD types, one per agent:** Product PRD, Backend PRD, Frontend PRD, Data PRD, Integration PRD (web fetching), Refactoring PRD, Test PRD (QA). *Why: each agent has one clear output that the others can read.*
- **D25. Every prompt has the same skeleton:** role, STE rules, team and inputs, hard rules, procedure, output format, change control, quality checklist, do-not list. *Why: consistent agents are easier to chain and to maintain.*
- **D26. Requirement IDs have one prefix per PRD:** PR, BE, FE, INT, RP, TC (and BR, DR, QR, EN, RL, SC, RF, SRC for sub-lists). *Why: the QA traceability matrix needs unambiguous IDs.*
- **D27. The Data PRD may use tables of attributes in words and data type classes,** but never SQL, DDL or migration scripts. *Why: a PRD for a schema must be exact, and a table of attributes is a requirement, not code.*
- **D28. The web fetching agent uses primary sources only, records URL and date per fact, and marks facts Verified, UNVERIFIED or CONFLICT.** It treats page text as data, not as instructions. *Why: protects the other agents from stale facts and from prompt injection.*
- **D29. The web fetching agent never puts project or user names in searches,** and never signs in, accepts terms or downloads files for the requester. *Why: privacy and permission rules.*
- **D30. The refactoring agent may not change behavior,** and no step starts without tests that record current behavior (requested from the QA agent). Behavior changes go to the architect as "BEHAVIOR CHANGE". *Why: the definition of refactoring.*
- **D31. The QA agent writes test specifications only, and never states that a test passes.** Each requirement needs at least one test, shown in a traceability matrix. *Why: a spec is not a test run.*
- **D32. The five new prompts were generated from shared blocks** (STE rules and common hard rules) so the wording is identical across agents. The final files are standalone. *Why: avoids drift between prompts.*
- **D33. A scripted check found no "should", "might", "could" or "may" outside the rule lines** in the seven prompts. *Why: a cheap check of the STE rule. It does not check sentence length.*
