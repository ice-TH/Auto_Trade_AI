# Workspace Documentation & Update Log Rule

When working in this repository (`Auto_Trade`):

1. **Keep `PROJECT_MAP.md` up-to-date:**
   - Whenever you create, rename, or remove a notable top-level file, guide (`.md`/`.txt`), folder, skill (`.agents/skills/`), rule (`.agents/rules/`), or utility script (`scripts/`), update `PROJECT_MAP.md` in the same task so the user never loses track of what exists in the project.
2. **Record major updates in `updates/`:**
   - Whenever a change modifies trading logic, risk management, regime/sideway detection, chart rendering, or bumps `STRATEGY_VERSION` in `config/settings.py`, add a concise Thai update log in `updates/YYYY-MM-DD_vYYYYMMDD-n_<topic>.md` (following the template in `updates/README.md`) and add a row to the index table in `updates/README.md`.
   - Do **not** create a duplicate `changelog/` folder; `updates/` is the single source of truth for human-readable update logs.
