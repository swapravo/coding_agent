# Prompt Log

Every prompt given in this project, recorded verbatim, in order, with what it produced. Updated and committed after each prompt.

## 1. Project kickoff and first two agent prompts

**Prompt:**

> in this project we will build a multi agent coding system.
>
> it will have the following agents:
>
> 1. frontend agent -- UI and UX
> 2. backend agent
> 3. Data Modelling Agent -- schemas and the SQL code ( do not use an ORM)
> 4. web fetching agent for reading updated  documentation for APIs
> 5. product architect + product designer  agent
> 6. refactoring agent
> 7. q/a / test generation agent
>
> build the backend and product architect+designer agent
>
> just build me the prompts for these agents and nothing else

**Produced:**
- `prompts/backend_agent.md`
- `prompts/product_architect_designer_agent.md`

## 2. Logging and commit workflow

**Prompt:**

> for every prompt that we write, note that to a file, note every decision to another file and commit and push after every prompt.

**Produced:**
- `PROMPT_LOG.md` (this file)
- `DECISIONS.md`
- `.gitignore` (keeps `.env` out of git)
- First commit, pushed to `origin/main`

## 3. PRD-only output and ASD-STE100 writing

**Prompt:**

> one change -- we dont want the agents to write the code -- we want them to output just very well defined Prds.
>
> for the prompts, please follow asd-ste100 writing scheme.

**Produced:**
- `prompts/backend_agent.md` rewritten: the agent now writes a Backend PRD only.
- `prompts/product_architect_designer_agent.md` rewritten: the agent now writes a Product PRD only.
- Both prompts are written in ASD-STE100 Simplified Technical English.
- `PROMPT_LOG.md` and `DECISIONS.md` updated.

## 4. All seven agents output PRDs only; flesh out the rest

**Prompt:**

> yes all seven do, flesh it out.

**Produced:**
- `prompts/frontend_agent.md` (Frontend PRD)
- `prompts/data_modelling_agent.md` (Data PRD)
- `prompts/web_fetching_agent.md` (Integration PRD)
- `prompts/refactoring_agent.md` (Refactoring PRD)
- `prompts/qa_test_agent.md` (Test PRD)
- All seven prompts now exist, all PRD-only, all in ASD-STE100 style.

## 5. Build the tools: read, write, web_search

**Prompt:**

> we take user input and build PRDs out of it.
>
>
> 1. lets build out tools -- read, write, web_search
>
>
> just build the tools -- and their descriptions and use an appropriate llm for web search
>
>
> do not the build the harness yet.

**Produced:**
- `coding_agent/tools/` package: `read.py`, `write.py`, `web_search.py`, `paths.py`, `definitions.py`, `__init__.py`
- `tests/` (17 tests pass, 1 live test skipped), `pyproject.toml`, `.gitignore` additions
- No harness (no agent loop, no prompt loading, no PRD pipeline).
