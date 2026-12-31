# Vernier v1.2 — Phased Roadmap (M11–M15) & Helium / Hydrogen Agent Prompt Playbook

**Status:** Execution Plan & Drift-Proof Prompts (continues directly after v1.1 M6–M10 on `main`)  
**How to Use:** Paste the **v1.2 System Preamble** at the top of every prompt. Execute **one prompt per turn** strictly in order (**M11 -> M15**) and verify exit code `0` before advancing.

---

## Milestone Overview (M11–M15)

| Milestone | Theme | Core Deliverables | Exit Gate |
| :--- | :--- | :--- | :--- |
| **M11** | Workspace Continuity & Smart Report Block Matcher | `GET/PATCH /v1/projects/{id}/state`, `workspaceSession.ts`, `reports/block_matcher.py`, smart merge in `patcher.py` | Switching projects restores chat + report; follow-ups update existing blocks instead of duplicating |
| **M12** | UI Declutter & Futuristic Precision Motion | Delete 10 legacy components, consolidate `DataHub`/`ActionHub`, add `motion.css` + mobile `BottomSheet` snap-points | `npm run typecheck && npm run lint && npm run build && npm run test` pass with zero dead imports |
| **M13** | Modular Config Layer & `init` / `doctor` CLI | `config/*.yaml` loader (`config_loader.py`), `config/prompts/*.yaml`, `omni-bi init`, `omni-bi doctor` | App boots with 5-var `.env`; `omni-bi doctor` passes all checks |
| **M14** | Admin Lockouts, Audit Log & Usage/Cost Telemetry | 4-role RBAC UI enforcement, `security/audit.py`, `telemetry_usage.py`, dual-model routing (`primary` vs `fast`), Admin CLI commands | Non-admins blocked from Admin APIs/UI; audit + budget tests pass |
| **M15** | Deployment TLS Profile & Maintainer DX | `deploy/Caddyfile` + `--profile tls`, `Justfile`, `.github/workflows/release.yml` (multi-arch GHCR), updated docs | `docker compose --profile tls config --quiet` + full CI check pass |

---

## Global v1.2 System Preamble (Include in Every Prompt)

```text
You are implementing a single bounded v1.2 task for Vernier (Omni-BI).
STRICT RULES — DO NOT VIOLATE:
1. Only create, modify, or delete the exact files listed in "FILES TO TOUCH". Never touch unrelated files.
2. Follow the exact contracts in:
   - docs/v1_2_spec_ui_motion_and_continuity.md
   - docs/v1_2_spec_admin_rbac_telemetry_and_config.md
   - docs/v1_2_spec_deployment_and_dx.md
3. Never install heavy animation libraries (no Three.js, Lottie, GSAP). Use CSS transform/opacity in web/src/styles/motion.css.
4. Keep full backward compatibility with existing .env variables while adding modular config/*.yaml support.
5. Never expose API keys, secrets, or Admin controls to Viewer/Analyst/Approver roles.
6. Write focused unit tests for every new module before finishing.
```

---

## Milestone 11 Prompts — Workspace Continuity & Smart Block Matching

### Prompt M11.1 — Backend Project Session State & Migration
- **READ FIRST:** `src/omni_bi/api/routes/projects.py`, `src/omni_bi/store/sqlite_projects.py`, `docs/v1_2_spec_ui_motion_and_continuity.md` (Section 3.1)
- **FILES TO TOUCH:** `alembic/versions/0004_v1_2_session_and_governance.py` (new), `src/omni_bi/store/sqlite_projects.py` (edit), `src/omni_bi/api/routes/projects.py` (edit), `tests/test_project_state.py` (new)
- **TASK:** Add Alembic migration `0004_v1_2_session_and_governance.py` adding `last_active_thread_id` and `last_stage_mode` columns to `projects`, plus new tables `audit_events` and `usage_telemetry`. Implement `GET /v1/projects/{project_id}/state` and `PATCH /v1/projects/{project_id}/state`. Automatically update `last_active_thread_id` when a thread/run starts. Write tests verifying state round-trip across two projects.
- **VERIFY:** `uv run pytest tests/test_project_state.py`

### Prompt M11.2 — Frontend Seamless Workspace Session Cache
- **READ FIRST:** `web/src/App.tsx`, `web/src/components/WorkspaceSplit.tsx`, `web/src/api/client.ts`, `docs/v1_2_spec_ui_motion_and_continuity.md` (Sections 3.2–3.3)
- **FILES TO TOUCH:** `web/src/lib/workspaceSession.ts` (new), `web/src/api/client.ts` (edit), `web/src/App.tsx` (edit), `web/src/components/WorkspaceSplit.tsx` (edit), `web/src/lib/workspaceSession.test.ts` (new)
- **TASK:** Implement `workspaceSession.ts` (`getCachedWorkspace`, `saveCachedWorkspace`) and wire `GET/PATCH /v1/projects/{id}/state` in `client.ts`. Update `App.tsx` so switching projects or navigating `Workspace <-> Data <-> Actions` immediately restores the project's active chat thread, Living Report, and stage mode without resetting to `AskSurface`. Show `AskSurface` only when a project has no thread/report or user clicks `+ New Research`.
- **VERIFY:** `cd web && npm run typecheck && npm run test`

### Prompt M11.3 — Intelligent Report Block Matcher & Smart Merge
- **READ FIRST:** `src/omni_bi/reports/models.py`, `src/omni_bi/reports/patcher.py`, `docs/v1_2_spec_ui_motion_and_continuity.md` (Section 4)
- **FILES TO TOUCH:** `src/omni_bi/reports/block_matcher.py` (new), `src/omni_bi/reports/patcher.py` (edit), `tests/test_block_matcher.py` (new)
- **TASK:** Implement `resolve_patch_operation(report, patch)` in `block_matcher.py` handling singleton kinds (`executive_summary`, `kpi_strip`, `pros_cons`, `comparison_matrix`, `ontology_snapshot`) and `>= 0.55` Jaccard title similarity on `narrative_section`/`chart`. Wire it into `apply_report_patches()` in `patcher.py` with in-place deduplicated merging for `pros_cons`, row/column upsert for `comparison_matrix`, and `source_ids` unioning. Write unit tests verifying no duplicate blocks are created when updating existing topics, while genuinely new topics still append.
- **VERIFY:** `uv run pytest tests/test_block_matcher.py tests/test_report_patcher.py`

---

## Milestone 12 Prompts — UI Declutter & Futuristic Motion

### Prompt M12.1 — Legacy Component Cleanup
- **READ FIRST:** `web/src/App.tsx`, `web/src/components/`, `docs/v1_2_spec_ui_motion_and_continuity.md` (Section 2)
- **FILES TO TOUCH:** Delete the 10 legacy files listed in Section 2.1 (`EmptyThreadHome.tsx`, `ProjectWorkbench.tsx`, `ViewCanvas.tsx`, `InvestigationBoard.tsx`, `InvestigationCanvas.tsx`, `EntityNodeCard.tsx`, `SelectiveExpandSheet.tsx`, `TransformPanel.tsx`, `GraphView.tsx`, `EgoExplorerView.tsx`) and remove any dead imports/tests referencing them.
- **TASK:** Remove all 10 superseded components cleanly and verify all remaining imports point to `AskSurface`, `WorkspaceSplit`, `ReportCanvas`, `OntologyCanvas`, `OntologyNodeCard`, `DataHub`, `ActionHub`, and `ExtensionsCatalog`.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build && npm run test`

### Prompt M12.2 — Futuristic Precision Motion System (Desktop + Mobile)
- **READ FIRST:** `web/src/index.css`, `web/src/components/ReportCanvas.tsx`, `web/src/components/investigation/OntologyCanvas.tsx`, `web/src/components/BottomSheet.tsx`, `docs/v1_2_spec_ui_motion_and_continuity.md` (Section 5)
- **FILES TO TOUCH:** `web/src/styles/motion.css` (new), `web/src/index.css` (edit), `web/src/components/ReportCanvas.tsx` (edit), `web/src/components/investigation/OntologyCanvas.tsx` (edit), `web/src/components/BottomSheet.tsx` (edit)
- **TASK:** Create `web/src/styles/motion.css` verbatim from Section 5 (with `prefers-reduced-motion` guard) and import it in `index.css`. Apply `.v-block-enter` / `.v-block-updated` to `ReportCanvas`, `.v-scanner-pill` to active research facets, `.v-node-bloom` staggered animation to `OntologyCanvas`, and 3 snap-points (`18%`, `55%`, `92%`) to `BottomSheet.tsx` for mobile.
- **VERIFY:** `cd web && npm run typecheck && npm run lint && npm run build && npm run test`

---

## Milestone 13 Prompts — Modular Config & Operator CLI

### Prompt M13.1 — Modular `config/*.yaml` & Prompt Templates Loader
- **READ FIRST:** `src/omni_bi/config.py`, `src/omni_bi/harness/prompts.py`, `docs/v1_2_spec_admin_rbac_telemetry_and_config.md` (Section 3)
- **FILES TO TOUCH:** `src/omni_bi/config_loader.py` (new), `src/omni_bi/config.py` (edit), `config/runtime.yaml` (new), `config/llm.yaml` (new), `config/agents.yaml` (new), `config/access.yaml` (new), `config/prompts/planner.yaml` (new), `tests/test_modular_config.py` (new)
- **TASK:** Implement `config_loader.py` loading optional `config/runtime.yaml`, `config/llm.yaml`, `config/agents.yaml`, `config/access.yaml`, and `config/prompts/*.yaml` with Pydantic validation and `.env` override precedence. Ensure Vernier boots cleanly with only the 5 bootstrap `.env` variables. Write unit tests verifying defaults, YAML overrides, and `.env` precedence.
- **VERIFY:** `uv run pytest tests/test_modular_config.py`

### Prompt M13.2 — `omni-bi init` & `omni-bi doctor` CLI Scripts
- **READ FIRST:** `src/omni_bi/cli.py`, `src/omni_bi/config_loader.py`, `docs/v1_2_spec_admin_rbac_telemetry_and_config.md` (Section 4)
- **FILES TO TOUCH:** `src/omni_bi/cli.py` (edit), `tests/test_cli_doctor.py` (new)
- **TASK:** Add `omni-bi init` (generates minimal `.env`, Fernet key, Argon2 admin hash, starter `config/*.yaml`) and `omni-bi doctor` (runs DB, worker heartbeat, config schema, Fernet key, and security posture checks with clear pass/warn/fail output). Write unit tests covering both commands.
- **VERIFY:** `uv run pytest tests/test_cli_doctor.py && uv run ruff check src/omni_bi/cli.py`

---

## Milestone 14 Prompts — Admin Lockouts, Audit Log & Usage Telemetry

### Prompt M14.1 — Audit Log, Usage/Cost Telemetry & Dual-Model Routing
- **READ FIRST:** `src/omni_bi/telemetry.py`, `src/omni_bi/harness/llm.py`, `src/omni_bi/ontology/extractor.py`, `docs/v1_2_spec_admin_rbac_telemetry_and_config.md` (Section 2)
- **FILES TO TOUCH:** `src/omni_bi/security/audit.py` (new), `src/omni_bi/telemetry_usage.py` (new), `src/omni_bi/harness/llm.py` (edit), `src/omni_bi/api/routes/admin.py` (new), `src/omni_bi/api/app.py` (edit), `tests/test_audit_and_usage.py` (new)
- **TASK:** Implement append-only `record_audit_event()` in `security/audit.py` and `record_usage()` + `check_project_budget()` in `telemetry_usage.py`. Update `harness/llm.py` to support `tier="primary" | "fast"` routing from `config/llm.yaml`. Expose Admin-only `GET /v1/admin/audit` and `GET /v1/admin/usage`. Write unit tests verifying budget enforcement and audit recording.
- **VERIFY:** `uv run pytest tests/test_audit_and_usage.py`

### Prompt M14.2 — RBAC UI Lockouts & `omni-bi admin` Commands
- **READ FIRST:** `src/omni_bi/security/rbac.py`, `web/src/components/ExtensionsCatalog.tsx`, `web/src/components/WorkspaceBar.tsx`, `docs/v1_2_spec_admin_rbac_telemetry_and_config.md` (Sections 1 & 4)
- **FILES TO TOUCH:** `src/omni_bi/cli.py` (edit), `web/src/components/ExtensionsCatalog.tsx` (edit), `web/src/components/WorkspaceBar.tsx` (edit), `tests/test_admin_lockouts.py` (new)
- **TASK:** Add `omni-bi admin create-user`, `set-role`, `set-budget`, and `export-audit` CLI subcommands. Update `ExtensionsCatalog.tsx` and `WorkspaceBar.tsx` to read `role`/`capabilities` from `/v1/auth/me` and lock Admin-only controls (`dlt` secrets, MCP registration, LLM/runtime settings, Audit view) behind `role === "admin"`, showing read-only `"Enabled by Admin"` badges to non-admins.
- **VERIFY:** `uv run pytest tests/test_admin_lockouts.py && cd web && npm run typecheck && npm run build`

---

## Milestone 15 Prompts — Deployment TLS & Maintainer DX

### Prompt M15.1 — Caddy TLS Profile, `Justfile` & GHCR Release Workflow
- **READ FIRST:** `compose.yaml`, `Dockerfile`, `docs/v1_2_spec_deployment_and_dx.md`
- **FILES TO TOUCH:** `deploy/Caddyfile` (new), `compose.yaml` (edit: add `caddy` under `profile: tls`), `Justfile` (new), `.github/workflows/release.yml` (new)
- **TASK:** Add `deploy/Caddyfile` (with `flush_interval -1` for SSE), wire optional `caddy` service under `profiles: ["tls"]` in `compose.yaml`, add root `Justfile` (`dev`, `worker`, `check`, `init`, `doctor`, `up-team`), and add `.github/workflows/release.yml` building multi-arch `linux/amd64,linux/arm64` Docker images to GHCR on `v*` tags.
- **VERIFY:** `docker compose --profile tls --profile team --profile search config --quiet`

---

## v1.2 Drift Self-Check Checklist

- [ ] Switching Project A -> Project B -> Project A restores exact chat + report without resetting to `AskSurface`? Must be **Yes**.
- [ ] Does a follow-up chat update existing singleton/matching report blocks instead of creating duplicate blocks? Must be **Yes**.
- [ ] Are all 10 legacy v0.2/v0.3 UI components removed with zero broken imports? Must be **Yes**.
- [ ] Does Vernier boot cleanly with only the 5 bootstrap `.env` variables plus optional `config/*.yaml`? Must be **Yes**.
- [ ] Are LLM keys, MCP registration, budgets, and audit logs strictly locked to `Admin`? Must be **Yes**.
