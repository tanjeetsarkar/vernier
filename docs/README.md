# Vernier Documentation

Documentation is organized by audience so you can jump straight to what you need.

## Guides (Start Here)

| Document | Audience | What's Inside |
| :--- | :--- | :--- |
| [User Guide](guides/user_guide.md) | Analysts, Researchers, Journalists, Admins | 60-second Starter Briefs, Living Briefs, Connections graph, Playbooks & Packs visual builders, Fact-Check Export, Settings & Governance, integrations, and full screenshots. |
| [Unified CLI Guide](guides/cli_guide.md) | Operators & Developers | Complete manual for the single Python CLI (`vernier` / `omni-bi`): `compose`, `k8s`, `cloud`, `--dry-run` previews, backup, smoke testing, and clean teardown. |
| [Developer Guide](guides/developer_guide.md) | Engineers & Coding Agents | Local setup, codebase map (`omni_bi`, `vernier_contracts`, `vernier_harness`, `vernier_sandbox`, `ops`, `onboarding`), writing plugins, testing, and keeping guides in sync. |

## Operations & Deployment

| Document | Scope |
| :--- | :--- |
| [Kubernetes Local (`kind`), Debugging & Production Guide](operations/kubernetes_local_and_prod_guide.md) | Helm v4 architecture, `kind` setup, debugging runbook, secret isolation, GCP GKE deployment & cost tiers, and the **complete stop / data-wipe / cloud-teardown ladder** for Docker Compose, `kind`, and production Kubernetes. |

## Architecture & Contracts

| Document | Scope |
| :--- | :--- |
| [v2.0 / v2.1 Distributed Architecture](architecture/v2_architecture.md) | As-built distributed Core / Harness / Sandbox / Worker topology, Postgres + `pgvector`, Redis Streams/PubSub, S3/MinIO, Core LLM gateway, and 5-layer grounded prompts. |
| [Core Schemas & Plugin Spec](architecture/core_schemas_and_plugins_spec.md) | Authoritative domain models, plugin protocols, SSE event types, and `/v1/*` REST API surface. |
| [v1 Behavioral Architecture](architecture/architecture.md) | Original 5-stage Hybrid BI behavioral loop and evolution path. |
| [Technical Glossary & Decisions](architecture/technical_glossary_and_decisions.md) | Design decisions and upgrade triggers across releases. |

## Specifications

- **v2.1 (Active):**
  - [Product & Architecture Spec](specs/v2_1/vernier_v2_1_product_and_architecture_spec.md)
  - [Implementation Plan & Engineering Contracts](specs/v2_1/vernier_v2_1_implementation_plan_and_contracts.md)
- **v2.0 (Baseline):**
  - [Harness & Kubernetes Spec](specs/v2_0/v2_harness_k8s_spec_and_plan.md)
  - [Coding-Agent Reference](specs/v2_0/vernier_v2_agent_reference.md)
  - [v2.0 RFC Proposal](specs/v2_0/vernier_v2_proposal.md)

## Archive

Historical v0.2–v1.2 specs, roadmaps, and agent prompt playbooks live in [archive/](archive/README.md).
