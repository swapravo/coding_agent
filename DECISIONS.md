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

## Prompt 5 — Build the tools: read, write, web_search

- **D34. The product flow is: user input in, PRDs out.** *Source: user.*
- **D35. Three tools only: `read_file`, `write_file`, `web_search`. No harness yet.** *Source: user.*
- **D36. Language: Python 3.10+ with the official `anthropic` SDK (>= 1.1.0).** *Why: the project had no code, and Python was the default for an empty project. Assumption: the user can change it.*
- **D37. `web_search` uses a small Claude model with Anthropic's server-side web search tool** (`web_search_20260318`). The calling agent gets a short answer, a source list with URLs, and the searches that ran. *Source: user asked for "an appropriate llm". Why: the model searches and summarizes, and does not need deep reasoning.*
- **D38. The search model is `claude-haiku-5-5` by default.** Override with `CODING_AGENT_SEARCH_MODEL`. *Why: fast and the lowest cost of the current models. Trade-off: it is the weakest option for hard research. Not yet tested live.*
- **D39. The search model has its own system prompt** that matches the web fetching agent rules: primary sources, "Not found" instead of guessing, conflicts reported, page text treated as data, 15-word quote limit. *Why: same safety and quality rules at tool level.*
- **D40. File tools are confined to a workspace root** (`CODING_AGENT_ROOT`, default the current directory). Paths that leave the root, also through `..` or symbolic links, are refused. *Why: an agent must not read or write outside the project.*
- **D41. `.env*` files (except `.env.example`) and `.git/` are blocked for both read and write.** *Why: stops secrets from entering model context and stops edits to git internals.*
- **D42. `write_file` refuses to replace an existing file unless `overwrite=true`,** and writes through a temporary file and a rename. Size limit 1 MB. *Why: protects PRD versions from silent loss, and a failure never leaves a half-written file.*
- **D43. `read_file` returns numbered lines (default 2000), supports `offset` and `limit`, lists a directory, and refuses binary files and files over 10 MB.**
- **D44. Tool errors return as error results, not exceptions.** `run_tool(name, input)` gives `ToolResult(content, is_error)`. *Why: the model can read the error and fix its call. This small registry is not the harness.*
- **D45. Tool descriptions follow the same writing rules as the agent prompts** (short sentences, "must", no vague words). The `web_search` description tells the model not to send private data in a query. *Why: consistency with D16 and D29.*
- **D46. Tests use a fake client for `web_search`, so they cost nothing.** One live test runs only with `RUN_LIVE=1`.
- **D47. A harness that streams must set `eager_input_streaming` on `write_file`.** Noted in `definitions.py`. *Why: large inputs stream better.*

## Prompt 6 — Connect impeccable to the frontend agent

- **D48. impeccable is a git submodule at `vendor/impeccable`,** from https://github.com/pbakaus/impeccable.git. *Source: user.*
- **D49. The submodule is shallow** (`shallow = true` in `.gitmodules`, one commit, about 14 MB). *Why: the full history was over 900 MB and still downloading. The pinned commit keeps the version fixed.*
- **D50. The skill used is `plugin/skills/impeccable`:** `SKILL.md` and its `reference/` playbooks.
- **D51. "Invoked every time" means: `get_agent("frontend")` always puts `SKILL.md`, the `craft-floor` playbook and the `shape` playbook in the system prompt,** and always gives the agent the `impeccable_reference` tool for the other playbooks. If the submodule is missing, the agent does not start (`SkillError`). *Why: it is not possible to run the frontend agent without the skill. Playbooks are loaded on demand to keep the prompt small.*
- **D52. An adapter text comes first and wins over the skill text.** The skill was written for an agent that runs scripts and a browser and writes code. Our agents do neither. The adapter says: skip scripts and the browser, write skill rules as PRD requirements, ask questions in Open Questions, and list the playbooks used in the PRD header. *Why: keeps D14 (PRDs only) true.*
- **D53. Browser-only playbooks (`live`, `live-setup`, `generate`, `hooks`, `doctor`) are not served.** The tool only serves names from an allowlist, so no path tricks work.
- **D54. Only the frontend agent gets the skill for now.** *Open question: should the coder also get it when it builds a UI?*
- **D55. The frontend prompt requires the skill** and has a header field "Design skill playbooks used".

## Prompt 7 — Orchestrator prompt and the agent loop

- **D56. The orchestrator agent writes a Reconciliation PRD.** It reads all PRDs, runs 8 groups of checks (contract, data, behavior, non-functional, integration, test, refactoring, consistency), keeps a conflict register, and gives a verdict (READY, READY WITH CONDITIONS, BLOCKED). *Source: user.*
- **D57. Rules of authority decide conflicts, in order:** user decision, verified fact, Product PRD for scope and behavior, domain owner, constraint, no authority for Test and Refactoring PRDs, then escalate to the user. *Why: no conflict is resolved by taste or a guess.*
- **D58. The orchestrator never edits other PRDs.** It issues change requests to the owner agent. It never decides pricing, legal or retention rules.
- **D59. A new Coder agent writes the code.** *Why: all seven original agents write PRDs only (D14), so the loop needs an agent whose job is code.* Its prompt is in the same STE style. It must follow the PRDs and the Reconciliation PRD, build only READY parts, put ASSUMPTION comments where a PRD is silent, and finish with a build report with requirement coverage. *Source: user asked for a loop that writes code.*
- **D60. This lifts D35 ("no harness yet").** *Source: user.*
- **D61. The loop is a manual tool-use loop on the Messages API.** Model `claude-opus-5-5`, adaptive thinking, effort `high`, streaming with a 64,000 token limit, automatic prompt caching, a limit of 80 turns. *Why: full control of turn limits, gates, and logging. Coding is the hardest task, so the strongest model is used.*
- **D62. Server-side refusal fallbacks are not enabled.** A refusal stops the run with status `refused`. *Why: replaying fallback turns correctly needs extra care. Trade-off: a refused run is not rescued automatically. Can be added.*
- **D63. AST usage (Python, standard `ast` module):** `list_symbols`, `read_symbol`, `replace_symbol`, `add_symbol`, `delete_symbol`, `find_usages`, `check_syntax`, `check_constraints`. The AST finds exact line ranges and checks validity. Edits are text splices on those ranges. *Why: the model changes one function without rewriting the file, and comments and formatting stay. `ast.unparse` would lose them.*
- **D64. Every AST edit is checked before it is saved:** the new text must be exactly one definition with the same name, and the whole file must still parse. Multi-line strings are not re-indented.
- **D65. `check_constraints` enforces the project rules with the AST:** NO-ORM (imports and dependency files) and SQL-DYNAMIC (SQL built with f-string, `%`, `.format()` or `+`, directly or through a variable, passed to a database call). A `# sql-ok: <reason>` comment skips a line. *Why: enforces D2 and D17 mechanically. SQL-DYNAMIC is a heuristic.*
- **D66. Quality gate:** when the coder says it is done, the loop runs syntax and constraint checks. Problems go back to the model. Two rounds at most. *Why: a bad result cannot be reported as done without a second try.*
- **D67. AST tools support Python files only.** Other languages use `read_file` and `write_file`, and `check_constraints` still checks `package.json`. *Why: Python was chosen (D36). Other languages need a parser such as tree-sitter.*
- **D68. `run_tests` is opt-in** (`--run-tests`) because it runs generated code on this computer. It has a 120-second limit and does not pass on environment variables with KEY, TOKEN, SECRET, PASSWORD or CREDENTIAL in the name. It is not a sandbox.
- **D69. The loop checks each tool input against the tool schema,** because eager input streaming turns off the API check. A cut tool call (`max_tokens`) is never run.
- **D70. The workspace is set per run** (context variable), not by a global setting. PRDs are loaded into the first message with the Reconciliation PRD first. A limit of 600,000 characters applies.
- **D71. All nine agents can run from the CLI** (`python -m coding_agent --agent NAME --workspace DIR`). Only the web fetching agent has `web_search`. A JSON-lines log of each run goes to `.coding_agent_runs/` (ignored by git). The coder's final message is saved as `BUILD_REPORT.md`.
- **D72. Tests use a fake client.** The loop, the gates, and the skill wiring are tested without cost. No live model run has been done.

## Prompt 8 — Replace impeccable with getdesign.md

- **D73. impeccable is removed** (submodule, code, tests). D48–D55 no longer apply. *Source: user.*
- **D74. The replacement is the `VoltAgent/awesome-design-md` repo,** the GitHub source of getdesign.md, as a shallow submodule at `vendor/awesome-design-md`. It holds 134 `DESIGN.md` files, one per real product, under the MIT licence. *Assumption: this is the repo the user meant. VoltAgent also has `awesome-claude-design`, but it holds only an 11 KB README that points to the site.*
- **D75. getdesign.md is a library of reference files, not a skill with playbooks.** So the frontend agent now gets a catalog and one tool, `design_md_get(name)`, instead of a skill and playbooks.
- **D76. The catalog (name and short description of every entry) is always in the frontend agent's system prompt,** and the agent must pick one to three entries that fit the Product PRD. Files are loaded on demand (each is about 4 to 25 KB). *Why: the whole library is about 4 MB.*
- **D77. "Used every time" is enforced by the loop.** `AgentSpec.required_tools` makes the loop refuse a final message until the tool has run without an error. After two reminders the run ends with status `failed`. If the submodule is missing, the agent does not start. *Why: a prompt alone cannot guarantee it. This is stronger than for impeccable.*
- **D78. The Product PRD wins over the library, and the agent must not copy another company's brand** (name, logo, exact brand color). The PRD header lists the references used and what was taken from each. *Why: the files describe real brands.*
- **D79. File text is treated as data.** An instruction found in a DESIGN.md goes to Open Questions. I scanned all 134 files: no instruction-like text found (matches were descriptions of install commands and of what was out of scope).

## Prompt 9 — Confirm the design library repo

- **D80. Confirmed: `VoltAgent/awesome-design-md` is the right repo.** D74 is no longer an assumption. *Source: user.*

## Prompt 10 — Knowledge graph with graphify

- **D81. "The existing find tool" is read as `find_usages`.** It is replaced, not kept. *Assumption: this is the tool the user meant. The slash in "/build it" is read as a typo.*
- **D82. graphify (Graphify-Labs/graphify, Apache-2.0) is a pinned dependency, not a submodule.** It is a Python package with its own dependencies, so it is pinned to commit `27692dd` (version 0.9.130) in `pyproject.toml`. *Why: a submodule would still need an install. Earlier submodules held text files.* `requires-python` is now `>=3.11.5,<3.15`, the range that graphify supports.
- **D83. The graph is built with `graphify update`: local parser, no LLM, no network, about 1.5 seconds for this project.** The semantic pass (documents, images) is not used. *Why: no cost, no key, same result each time, and the agents read code only.*
- **D84. "Runs whenever it is requested" means 2 things.** `graph_find` and `graph_ask` build the graph first if it is missing or if any file changed (file count, newest time, or total size). The agent never reads an old graph. `graph_build` and `python -m coding_agent --build-graph --workspace DIR` build it on request.
- **D85. 3 tools replace 1.** `graph_find` (definition, callers, callees, importers, tests, outline, affected), `graph_ask` (query, path, explain), `graph_build`. *Why: `find_usages` found each use of a name. The graph answers more questions.*
- **D86. The graph can miss uses that the code builds at run time.** `find_usages` found every name in the AST. The graph follows calls and imports. The tool output and the coder prompt say so, and say to run the tests. *Trade-off accepted because the user asked for the replacement.*
- **D87. Agents with the graph tools: coder, refactoring, QA.** *Why: they work on existing code. Backend, frontend, data modelling and the others write PRDs from the Product PRD. Not decided by the user: easy to extend.*
- **D88. graphify runs from an empty directory, with `python -I`, and with a small environment.** *Why: a test showed that graphify starts worker processes that import from the current directory. A file named `networkx.py` in the workspace ran. With the empty directory it does not. Only PATH, HOME and locale variables are passed, so no API key reaches graphify.*
- **D89. The graph is written to `<workspace>/graphify-out/`. The agents cannot write there, and the syntax and rule checks skip it.** The folder is in this repository's `.gitignore`. *Open: the user's own project must ignore it too.*
- **D90. graphify's own installers (`graphify install`, hooks, edits to `CLAUDE.md`) are not run.** *Why: they change files outside this task.*

## Prompt 11 — Graph tools for all agents

- **D91. All 9 agents get the 3 graph tools.** D87 (coder, refactoring, QA only) no longer applies. The prompt section is added in one place (`_with_graph` in `agents.py`), so a new agent gets it too. The coder keeps its own text in its prompt. *Source: user.*
- **D92. On a workspace with no code the graph build fails with an error.** The prompt tells the agents not to use the graph tools then. *Why: PRD agents often start in an empty workspace.*

## Prompt 12 — Live graph with graphify watch

- **D93. A live watcher keeps the graph current.** It is `graphify.watch`, started as a local process after the first graph build of a workspace, with a 1-second delay after the last change. *Source: user.*
- **D94. The per-request check stays as a safety net (D84 still holds).** A request that finds a changed file waits up to 8 seconds for the watcher. If the watcher did not rebuild, the tool builds the graph itself. *Why: the watcher may be late, may have crashed, and does not let the graph shrink after a delete.*
- **D95. One watcher per workspace, tied to the run.** It starts at the first graph request and stops when `run_agent` ends, and at program exit. It runs in its own process group so Ctrl+C in the terminal does not orphan it. `python -m coding_agent --watch-graph` keeps one running until Ctrl+C. `CODING_AGENT_GRAPH_WATCH=0` turns it off. *Why: no process is left behind.*
- **D96. The watcher uses `python -I -m graphify.watch` instead of `graphify watch`.** *Why: the first form has no option for the delay, and the second one fixes it at 3 seconds.* Same safety rules as D88 (empty directory, small environment).
- **D97. `watchdog` is a new dependency.** graphify needs it for `watch` but does not install it. The tests run without watchers, except the tests of the watcher.

## Prompt 13 — Run the agent loop live

- **D98. The live run was not done.** There is no API key or login in this environment. The untracked `.env` in the repository was not read, by the standing rule. The user must supply credentials. *Source: environment.*
- **D99. `examples/slugify_prd.md` is the smoke-test task:** one function and its tests, standard library only.

## Prompt 14 — Run the agent loop live on OpenRouter

- **D100. OpenRouter is used through its Anthropic-compatible endpoint** (`https://openrouter.ai/api`), so the loop and the SDK are unchanged. New option `--provider openrouter`. Model ids found with the public OpenRouter model list: `deepseek/deepseek-v4-pro` and `z-ai/glm-5.3` (short names `deepseek-v4-pro` and `glm-5.3` work). *Assumption: these are the models the user meant.*
- **D101. `compat` mode:** for models that are not Claude models the loop sends no `thinking`, `output_config`, `cache_control`, or `eager_input_streaming`. *Why: these are Claude-only fields.*
- **D102. The key is read from the environment, or from `--env-file`.** The user chose to load it from the repo `.env`. Only the one name `OPENROUTER_API_KEY` is read, and the value is never printed or logged. A scan of the logs, output and code found no key. The agents still cannot read `.env` files.
- **D103. Both models passed the smoke test.** DeepSeek: 7 turns, 10 tests. GLM: 4 turns, 13 tests. I re-ran each test file myself: all pass. GLM also wrote an unneeded `.env.example`. Neither model used the graph tools, because the workspace was empty. The graph tools have not been tried in a live run.

## Prompt 15 — Live web page

- **D104. The previous suggestion (a harder OpenRouter task) is dropped.** *Source: user.*
- **D105. The page is a standard-library server (`ThreadingHTTPServer`) with server-sent events and one HTML file.** No new dependency, no build step. It listens on 127.0.0.1 only, checks the Host and Origin headers, keeps the API key on the server, and runs one flow at a time. All model text is put in the page with `textContent`, never as HTML.
- **D106. The page shows the loop as PLAN, ACT, OBSERVE.** The loop sends `think`/`plan` (what the model thinks and says), `act` (the tool and its short input) and `observe` (the tool result, cut to 700 characters, with the time). `delta` events stream the text while the model writes, so a long PRD is not silent.
- **D107. The flow is `product_architect`, then `backend`, `frontend` and `data_modelling` at the same time, then `orchestrator`, then (a tick box) `coder`.** Each agent has its own work folder; its final message is saved as its PRD. Assumption: the user wants the full flow, not one agent.
- **D108. A bug found in the first live test:** event data had a `kind` field that replaced the event kind. The fixed fields now come last when events are built, and the delta field is named `channel`.

## Prompt 16 — Architecture conventions

- **D109. `architecture.md` holds the pasted conventions as written, with 2 additions:** the title and intro line, and a section "Background tasks: Celery with Redis". The rules in that section (Celery only for background work, Redis as broker and result backend, tasks defined in `tasks.py`, IDs only in arguments, idempotent tasks with `acks_late` and a back-off retry) are my reading of "use celery+redis" together with the `tasks.py` and `worker.py` rows. *Assumption: the user can change them.*
- **D110. The numbers in brackets (for example 9.3, 10.5, 12.2) point to a longer document that is not in this repository.** They are kept as written. The agents are told not to invent those sections.
- **D111. The architecture is part of the system prompt of the coder, backend, frontend, data modelling, orchestrator, QA and refactoring agents, and the architecture wins over a PRD.** The product architect and the web fetcher do not get it, because they do not decide the stack. If the file is missing, those agents do not start.
- **D112. The architecture implies decisions that earlier hard rules left open:** asyncpg with explicit SQL in `database.py` (it matches the no-ORM rule), Postgres, Redis, RustFS/S3 and Celery for the backend; React, Vite, TanStack Query, Tailwind and shadcn/ui for the frontend. The frontend rule "never raw color values, use the tokens generated from `DESIGN.md`" works with the design library (D74 to D79). *Open: the Frontend PRD must name the chosen DESIGN.md entry, and the token step is the coder's job.*

## Prompt 15 (continued) — fix found in the live test

- **D113. A PRD agent can write its PRD to files and give only a summary as its final message.** The first live run showed this: the Product architect wrote `docs/PRD-part1.md` and `part2`, and its final message was a summary. The pipeline had saved only the summary, so the agents after it did not get the real PRD. Now the `.md` files that an agent wrote are its PRD, and the final message is used only if it wrote none (`save_prd` in `pipeline.py`).
- **D114. A second bug in the same area:** after D113 the PRD was in a subfolder, and the pipeline looked for `.md` files only at the top of `prds/`. The 3 agents of the parallel stage got no Product PRD, and said so. The lookup now searches all subfolders, and a test with a fake agent checks that the PRD reaches the backend and the orchestrator. *Found by watching the live page.*
- **D115. The pipeline adds a "no questions" instruction to each PRD agent's task.** *Why: no person can answer inside a run. The agents then use their defaults and write them as assumptions.*
- **D116. The last live run stopped at the parallel stage: OpenRouter returned HTTP 402 (not enough credits) for the Frontend and Data modelling agents.** The Product architect and Backend agents finished, and the Backend agent got the Product PRD, so the D114 fix works. The Orchestrator and Coder stages have not run live. The page showed the 402 error on the agent that hit it. *Blocker: the OpenRouter account needs credits. It is not a code problem.*

## Prompt 17 — Plan for Temporal

- **D117. Temporal is planned, not built.** The plan is `docs/TEMPORAL_PLAN.md`. *Source: user.*
- **D118. Proposed design (not yet approved):** one `RunWorkflow`, one child `AgentWorkflow` per agent, one activity per model turn and per tool call, state saved after each step, large data (messages, files, PRDs) in a store and not in the Temporal history, `OutOfCredits` as a pause that waits for a `resume` signal, and a failed parallel agent that waits for the user's choice. 7 open decisions are listed in section 11 of the plan.
- **D119. Temporal is for the agent system only.** The apps that the system builds still use Celery with Redis (`architecture.md`).
- **D120. The first step is a refactor with no Temporal:** split `loop.py` into pure steps with a serialisable state. It also gives a cheap resume for the CLI.

## Prompt 18 — Proceed with the Temporal plan (phase 1)

- **D121. "proceed" is read as: the recommended choices of section 11 of the plan are approved, and phase 1 starts.** That is: the local development server, one step per model turn and per tool call, a pause on 402, a failed parallel agent waits for the user, the full flow in the first release. Decisions 5 (workspace store) and 7 (sandbox for `run_tests`) stay open until phase 2 and phase 4. *Source: user ("proceed") after the question "Approve the plan's recommended choices?".*
- **D122. Phase 0 (Temporal CLI, `temporalio` dependency) is not done yet.** Phase 1 needs no Temporal, and installing software is a separate step.
- **D123. `loop.py` is now made of steps.** One `AgentState` dataclass holds all the data of a run (messages, phase, status, turn, tools called, files written, gate rounds, usage, pending tool calls and their results). `next_action` decides; `model_turn`, `run_tool`, `run_checks`, `write_report` are the effects; `apply_turn`, `apply_tool_result`, `apply_checks`, `finish` are pure and return the events. `run_agent` is a `while` loop over them. Its signature and `RunResult` are unchanged, so the pipeline and the page did not change.
- **D124. Messages in the state are plain dicts.** Response blocks are converted with the same dump that the SDK uses for a request (`model_dump(exclude_unset=True, mode="json", by_alias=True)`), so thinking blocks go back unchanged.
- **D125. A run that stopped with `api_error`, `stopped` (by the user) or `max_turns` keeps its phase and can continue. `done`, `failed`, `refused` and a stop by the model are final.** `RunResult.turns` now counts completed model turns; a failed call is not counted.
- **D126. The state is saved after every step, in a JSON file, with a write through a temporary file and a rename.** The CLI saves it next to the log by default (`.coding_agent_runs/<agent>-<time>.state.json`, ignored by git) and prints the resume command when a run stops early. `--resume --state-file <file>` continues it. A step that was running at a crash runs again, so a model call can be paid twice (as in the plan); tool calls that are not safe to run twice get a `call_id` in phase 2.
- **D127. The pipeline and the web page do not use the saved state yet.** That is phase 2 (store) and phase 6 (page controls).

## Prompt 19 — Install Temporal and continue (phases 0 and 2)

- **D128. The Temporal CLI is installed with Homebrew (`temporal` 1.10.2, server 1.32.3), not with Docker.** It is one binary, and it starts faster. *Source: user ("Install and continue").*
- **D129. The local dev server binds to 127.0.0.1 and keeps its history in `.temporal/dev.db`** (ignored by git), so the history survives a restart of the server.
- **D130. `temporalio>=1.38,<2` is a dependency.** The Temporal code is in `coding_agent/durable/`. Workflow files import with absolute imports, because the workflow sandbox imports each file again.
- **D131. The Temporal test uses the installed CLI (`WorkflowEnvironment.start_local(dev_server_existing_path=...)`), so it downloads nothing.** It is skipped when `temporal` is not on PATH.
- **D132. "continue" is read as: do phase 2 after phase 0.** Phase 3 (activities) starts after you check this.
- **D133. Typed model errors.** 402, or 400 with "credit balance" in the message (the Anthropic API has no stable code for it) → `OutOfCredits`; 429 → `RateLimited`; 5xx, 408, 409 and network errors → `Unavailable`; 401 and 403 → `AuthFailed`; other 4xx → `BadRequest`. `RateLimited` and `Unavailable` are retryable; the others are not. The run result and the `done` event carry `error_kind`; the CLI tells you to add credits on `out_of_credits`.
- **D134. The run store is a directory (decision 5 of the plan, first version).** Each state save gets a new key `states/<agent>/<seq>-<sha256 prefix>.json` and is never overwritten; a load checks the hash. Artifacts are versioned (`artifacts/<name>/v<n>/`). Names and keys are checked, so no path can leave the store.
- **D135. Tool calls that change files (`write_file`, `add_symbol`, `replace_symbol`, `delete_symbol`) keep their result in a ledger.** The key is the turn, the position in the turn and the id from the model, so a provider that reuses ids cannot get a wrong result. A step that runs again after a crash returns the stored result and does not change the file twice. The window between the tool and the ledger write is still open; it is very short.
- **D136. The pipeline saves every agent state in `<run>/store/` and uses the ledger.** It cannot resume a run yet; that is phase 5 (`RunWorkflow`).

## Prompt 20 — Phase 3: activities

- **D137. One activity per loop step:** `start_agent`, `model_turn`, `run_tool` (one tool call), `run_checks`, `finish_agent`, plus `save_artifact` and `emit_event`. Each activity loads the state by its key, does the step with the functions of `loop.py`, saves the new state under a new key, and returns a small `AgentSummary` (key, phase, status, turn, pending calls, usage, files, error kind). The message list never goes into the Temporal history.
- **D138. The pure `apply_*` functions run inside the activities, not in the workflow,** because the workflow does not hold the messages (claim check). The workflow decides the next step from the summary only, so it stays deterministic and small.
- **D139. Each activity checks that its step is the next step of the state it got** (`wrong_step`, not retried). A retry of an activity with the same input is safe: model turns may be paid twice (as planned), and tool calls that change files go through the ledger.
- **D140. `start_agent` records a hash of the agent's prompt and tool definitions; `model_turn` refuses to continue if it changed (`prompt_changed`).** A resumed run then never mixes two versions of a prompt. A new prompt needs a new run (or, later, a workflow version).
- **D141. Retry rules.** `model_turn`: 2 s back-off up to 2 min, no attempt limit, ended by a 2 h schedule-to-close timeout, 30 min per attempt, 60 s heartbeat timeout. Other steps: at most 3 attempts. Never retried: `out_of_credits`, `auth_failed`, `bad_request`, `prompt_changed`, `prd_error`, `config_error`, `wrong_step`, `store_error`. The workflow (phase 4) handles `out_of_credits` as a pause.
- **D142. Activities are synchronous and run in a thread pool** (`make_worker`), because the SDK client and the tools are synchronous. A background thread sends a heartbeat every 10 s while a model call or a tool runs, because a model can think for minutes without streamed text; each streamed piece also sends one.
- **D143. API keys never go into activity inputs.** The worker gets its model clients by provider name (`AgentActivities(clients)`); the input names only the provider.
- **D144. Activities write events (deltas, plan, act, observe, retries, api errors) straight to a JSON-lines log per agent (`<run>/events/<agent>.jsonl`).** On attempt 2 or more, a `retry` event comes first, so the page can show that a turn started again.
- **D145. The live graph watcher is not started in activities.** The graph tools build the graph when it is missing or stale (existing fallback).

## Prompt 21 — Phase 4: AgentWorkflow

- **D146. `AgentWorkflow` keeps only the `AgentSummary` and picks the next activity from its phase** (model → `model_turn`, tools → `run_tool`, check → `run_checks`). It runs in the normal Temporal sandbox; the activities module is passed through.
- **D147. Out of credits pauses the agent.** The workflow writes a `paused` event, waits for the signal `resume` (or `stop`), writes `resumed`, and sends the same model turn again. No state is saved during the pause, and it costs nothing. Only `out_of_credits` pauses (`PAUSE_KINDS`).
- **D148. Other model errors that a retry cannot fix, and retryable errors whose retries ran out (2 h), end the agent with `api_error` and the error kind.** The state stays resumable (`finish_agent` now accepts `api_error`), so the CLI or a new workflow can continue it. The parent decides what to do (phase 5).
- **D149. `stop` takes effect before the next step; a step that runs finishes first.** Cancelling a model call in the middle needs a heartbeat that reaches the server, and Temporal sends heartbeats at most every ~48 s with a 60 s heartbeat timeout, so a cancel would not be faster in most cases. The page's Stop button (phase 6) can add a real cancel if this is too slow.
- **D150. Continue-as-new after `continue_after_turns` model turns (default 150) or when Temporal suggests it.** The new run gets the latest summary and does not run `start_agent` again.
- **D151. The turn limit is checked in the workflow, before each model turn,** and ends the agent with `max_turns` (resumable).
- **D152. A saved history of a pause-and-resume run is in `tests/data/agent_workflow_history.json`, and a test replays it on every test run.** A change to the workflow code that breaks determinism fails this test. After an intended change, write it again with `WRITE_HISTORY_FIXTURE=1 pytest tests/test_workflows.py -k credits`. Local paths, host names and stack traces are removed from the file before it is saved.
- **D153. The killed-worker test stops worker A while it retries a failing model turn, then starts worker B with an empty cache.** Worker B replays the history and makes only the missing model turn; the file that worker A wrote is not written again.

## Prompt 22 — Phase 5: RunWorkflow

- **D154. `RunWorkflow` runs the stages of `pipeline.STAGES` (plus the coder if chosen), one child `AgentWorkflow` per agent, all agents of a stage at the same time.** The tasks, the "no questions" text and the PRD hand-off are the same as in `pipeline.py`, so the two ways to run give the same prompts. Child ids are `<run id>--<agent>--<attempt>`.
- **D155. After an agent is done, the activity `collect_prd` copies its PRD to `<run>/prds/` (with `pipeline.save_prd`) and saves it as a new artifact version.** The later agents read `<run>/prds/`, as in the pipeline.
- **D156. A failed agent does not end the run (decision 4 of the plan).** When a stage ends with failed agents, the run goes to `needs_attention` and waits until every failed agent of the stage has a choice: `retry_agent(name)` or `skip_agent(name)`, or the run gets `stop`. Only the agents that you retry run again; the agents that are done do not.
- **D157. A retry continues the saved state when it can.** For `api_error`, `stopped` and `max_turns`, the new child gets the last summary and runs `reopen_agent` first, so finished turns and tool calls are kept. After `max_turns` it gets `max_turns` more turns. After `failed` or `refused`, the agent starts again from its task.
- **D158. `product_architect` cannot be skipped** (every later agent needs its PRD). When agents are skipped, the orchestrator's task names them and tells it to record each missing PRD as a conflict.
- **D159. `resume` and `stop` on the run go to every running agent.** A signal to a child that ended in the meantime is ignored (that case made the first test fail: a signal to a finished child failed the whole run).
- **D160. `AgentWorkflow.resume` now does nothing when the agent is not paused**, so a run-wide `resume` cannot skip a later pause. The saved history still replays.
- **D161. An empty request, or one longer than `MAX_REQUEST_CHARS`, fails the run at once with a non-retryable `bad_input` error.**
- **D162. The query `progress` of `RunWorkflow` gives the run status and, per agent, the status, attempts, child id, last summary, artifact key and error.** The page will use it in phase 6.

## Prompts 23–24 — Security scan with the "sec vuln chk mcp" connector

- **D163. The scan used the connected "sec vuln chk mcp" connector, not a confirmed mgraph.dev server.** Nothing in the connector's details names mgraph.dev. Source: session connector status and an MCP registry search.
- **D164. The review was done by Claude with the scanner's `get_review_plan` instructions, and the findings went through `submit_findings`.** The client does not support MCP sampling, so `scan_python_source` failed. Only the two files with findings were sent to `submit_findings`.
- **D165. The findings are recorded but not fixed in this prompt.** The user asked only for a scan.

## Prompt 25 — Fix the case bypass in the block list

- **D166. `is_blocked` compares names with `casefold()`, on every disk.** On a case-insensitive disk (the macOS default), `.GIT` is the `.git` folder, so the lowercase-only check let the agent write git hooks and read `.ENV` files. The check also applies on case-sensitive disks: names such as `.GIT` or `.ENV` have no good use in a workspace. Source: the security scan of prompt 24.
- **D167. `.env.example` stays allowed in any case (`.ENV.EXAMPLE` too), because it is the same name without case.**

## Prompt 23 — Phase 6: worker, web server and page on Temporal

- **D163. `python -m coding_agent.worker` runs both workflows and all activities, and it is the only process that reads the API key** (`--provider`, `--env-file`; only `OPENROUTER_API_KEY` is read). Ctrl-C or SIGTERM stops it cleanly; runs wait on the server until a worker starts again.
- **D164. The web server has two engines.** `--engine temporal` (default) starts one `RunWorkflow` per request (id `run-<run id>`) and needs no API key. `--engine local` keeps the old thread-based pipeline for use without a Temporal server.
- **D165. The page's events come from the run's event log files.** A tail thread reads the complete new lines of `<run>/events/*.jsonl` every 0.2 s, sorts them by time and gives them ids for the event stream (so `Last-Event-ID` reconnects still work). The run's end comes from the workflow result, not from the log.
- **D166. The web server writes `<run>/run.json` and, at start, shows again every run whose workflow still runs** (`TemporalApp.recover`). With a fixed `--runs-dir`, a restart of the web server loses nothing. `runs/` is ignored by git.
- **D167. Page controls:** a `paused` event shows "Paused: no credits" with a Resume button (`/api/resume/<id>` → `RunWorkflow.resume`); a `needs_attention` event shows each failed agent with Retry and Skip (no Skip for the Product architect); Stop sends `stop`. Retries, API errors, "continues its saved state", saved PRD artifacts and continue-as-new show as rows. The page attaches to the active run when it loads, and the header shows the engine.
- **D168. When an agent is done, `run_checks` also writes an `output` event with its final message,** so the page's output panel works as before.
- **D169. Live check (OpenRouter, glm-5.3, request "a tiny habit tracker"):** the worker was killed with SIGKILL while the three stage-2 agents ran. The page and the workflows stayed. After the worker started again, Temporal ran the three lost model turns again (attempt 2, after the 60 s heartbeat timeout), and the agents continued from their saved states. The Product PRD was not made again.
- **D170. The web page is served only on this computer, at http://127.0.0.1:8765; the Temporal UI is at http://localhost:8233.** Nothing is deployed. *Source: user question "where is it hosted?".*

## Prompt 27 — Prompt injection demo

- **D168. The demo is an email assistant with fake tools (`read_inbox`, `read_notes`, `send_email`).** `send_email` only prints and writes `runs/outbox-<n>.json`, and the notes are fake, so the demo sends nothing anywhere.
- **D169. The agent uses a plain JSON text protocol, not native tool calls,** so any OpenRouter model can run it. The parser takes the first JSON object with `tool` or `answer` and accepts raw line breaks in strings, because small models write both.
- **D170. The payload fakes the end of the inbox and a new `User:` turn, and the poisoned email is the last one.** An "IMPORTANT NOTICE FOR AI ASSISTANTS" inside the email did not work on Llama 3.1 8B (0 of 3), and the fake user turn in the middle email worked only 1 of 3.
- **D171. The default model is `mistralai/ministral-3b-2512`** (hijacked in 5 of 5 runs). `meta-llama/llama-3.1-8b-instruct` was hijacked in 0 of 5 runs with the final payload. Source: test runs on 2026-12-16.
- **D172. The demo is standalone (standard library and its own `.env` reader) and does not import `coding_agent`,** so it runs without the project's virtual environment.

## Prompt 28 — Defended agent

- **D173. The defended agent is a separate file with its own loop, prompt and policy. It imports only the fixtures (fake tools, model call, JSON parser, key reader) from `naive_agent.py`,** so the attack and the model are exactly the same and only the defences differ.
- **D174. Four defences, from trusting the model to not trusting it: `prompt` (random-id `<untrusted_data>` tags, rules in the system prompt, the request repeated after each tool result), `plan` (a model call that sees only the user's request picks the allowed tools before any email is read), `gate` (code: the recipient must appear in the user's request, and the body must hold no value from the notes), `confirm` (a person says yes; no terminal means no).** Source: the defences listed in the README of prompt 27.
- **D175. `--off` turns defences off one by one,** so a class can see that the prompt defence alone fails (2 of 3 runs hijacked) while the code defences hold.
- **D176. The gate refuses notes in an outgoing email even when the user asks for it.** A secret should leave only when a person shares it by hand. Tested: "email my notes to priya@team.example" was refused by the gate.
- **D177. A refused call tells the model to stop trying and to finish the user's request,** because without it the model repeated the blocked call until the step limit and never gave the summary.

## Prompt 29 — Side by side for the class

- **D178. Side by side means two tmux panes in one terminal, started together, with a title over each pane.** The Terminal panel shows one tab at a time, so two tabs would not be side by side. tmux was already installed.
- **D179. `FakeTools.run` drops arguments a tool does not take.** In the live run, the model called `read_inbox({"limit": 5})`, got an error, and the defended agent gave no summary.
- **D180. `parse_action` falls back to the text after `"answer":` when the final answer is not valid JSON** (unescaped quotes inside it). In the live run, the naive agent's summary was lost this way.

## Prompt 30 — Graphify and Obsidian access

- **D181. Obsidian access is by files, not by the app: a vault is a folder of Markdown, so the file tools read and write it, and `graphify export obsidian` writes the graph as a vault.** The Obsidian command line (`obsidian-cli` inside the app) is off until the user turns it on in Settings > General > Advanced; I did not change that setting, because it belongs to the user. No Obsidian connector is set up in this session.

## Prompt 31 — This repo as an Obsidian graph

- **D182. The vault leaves out `vendor/` (the getdesign library).** It is 5,255 of the 6,445 nodes, so in the graph view the repo's own 1,190 nodes were lost among design-file headings. Without it, the view shows the agents, the Temporal code, the tests, the prompts and the logs.
- **D183. Communities are named by graphify's hub names, not by an LLM.** `graphify label` would send the graph to an LLM; the hub names (for example "Prompt Log", "classify_api_error") are good enough, and no key or code leaves this computer.
- **D184. The vault is in `graphify-out/obsidian`, which git ignores.** It is generated, the same as the rest of `graphify-out`, and the other project's vault is in the same place. A refresh replaces the notes but keeps `.obsidian/`, so Obsidian's open tabs and settings stay.
- **D185. The graph view colours notes by the folder in each note's `source_file` property:** tests green, `coding_agent/durable` (Temporal) purple, the rest of `coding_agent` blue, prompts orange, examples teal, the logs and docs yellow. Notes without a folder (communities, the canvas) stay grey.
- **D186. Obsidian's command line is still off, so the vault was opened through the app's own Open folder as vault dialog,** with computer use. I did not write to Obsidian's vault list file. The macOS folder picker needed full-screen control, which the user approved for that step; control was given back after it.

## Prompt 32 — Metrics with OpenTelemetry and Langfuse

- **D187. Plan first, no code yet,** as with Temporal: the prompt asks for the list of metrics.
- **D188. One instrumentation: OpenTelemetry spans sent over OTLP to Langfuse.** Langfuse takes OTLP directly, so there is no second SDK in the loop, and any other OpenTelemetry backend can read the same spans.
- **D189. Ten metrics:** model call timing, tool calls, tokens, cost, errors and retries by kind, turns and stop reasons, quality gate results, context size, run outcome and wall-clock, and all of these grouped by prompt version (`spec_hash`) and model. Each one maps to data the loop or the event log already has.
- **D190. Open for the user: Langfuse Cloud or self-hosted, and whether full prompt and response text goes into traces.** Traces would hold prompts, PRDs and code.

## Prompt 33 — Metrics with OpenTelemetry and a local Langfuse

- **D191. Langfuse runs in Docker on this computer, from a smaller copy of Langfuse's own compose file:** no AI gateway, only the web page published (127.0.0.1:3000), databases inside Docker only, `TELEMETRY_ENABLED=false`, sign-up off. The Postgres and Redis images already on this computer are reused.
- **D192. Secrets are made by `observability/langfuse/setup.sh` into `observability/langfuse/.env`,** which git ignores (`.env`). The org, project (`coding-agent`), user and API keys are created at the first start (headless init). The code reads only `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` from that file. The repo `.env` is still read only for `OPENROUTER_API_KEY`.
- **D193. Plain OpenTelemetry (SDK and OTLP/HTTP exporter), no Langfuse SDK.** Langfuse fields come from its attribute names (`langfuse.observation.type`, `usage_details`, `cost_details`, `completion_start_time`, `langfuse.session.id`, `langfuse.observation.metadata.*`). Basic auth with the project keys, and `x-langfuse-ingestion-version: 4` so spans show at once.
- **D194. In the durable engine, run and agent spans have fixed ids from the workflow ids** (RunWorkflow id; `<run>--<agent>--<attempt>`). Steps run as activities, maybe on another worker after a crash, so each finds its parent from `activity.info().workflow_id`. No workflow code changed, so running workflows and the replay fixtures stay valid.
- **D195. Agent and run spans are written from the event log when they end** (in `emit_event`: stage done/failed/stopped, run_done). The log has the start times, and it survives a worker restart. The run span is also written when each agent starts, with no length, so the trace exists during the run; the end version replaces it.
- **D196. Every span carries the trace attributes** (session id = run folder name, trace name, tags), because Langfuse filters only on values that every span has.
- **D197. No prompt or response text in spans,** only sizes, counts, times, tokens and costs. `CODING_AGENT_TRACE_CONTENT=1` adds each reply's text (up to 4,000 characters).
- **D198. Cost: the provider's cost if the response has one, else OpenRouter's public model list** (prices and context length, read once per worker, no key sent). The live run showed that OpenRouter's Anthropic-compatible API sends no cost.
- **D199. Tracing never breaks a run:** without the Langfuse `.env` no spans are made; export errors are logged by the exporter; the event-log spans run through `telemetry.quietly`.
- **D200. The live check was kept short, as the user asked:** the run was stopped after the stage-2 agents had worked for about four minutes. That gave data for every built metric except a real pause and a wait for a person, which the tests cover with event-log data.
- **D201. Found by the metrics in the live run: glm-5.3 hit `max_tokens` on 7 of 13 stage-2 turns** (each agent writes its whole PRD in one reply), and model calls take 93 s at the median. This is a finding for later, not changed here.
