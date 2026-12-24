# Omni-BI User Guide

This guide walks you through using the Omni-BI workbench: adding your data, asking questions, watching the app work in real time, reviewing visuals, approving actions, and auditing decisions.

> **Keeping this guide current.** Every screenshot here is produced by `web/e2e/guide.shots.ts` (`cd web && npm run build && npm run screenshots`). `tests/unit/test_docs.py` fails if a setting, plugin, CLI command, step kind or step status is missing from this guide. The rules are in [developer_guide.md §14](developer_guide.md#14-keeping-the-guides-in-sync).

## Contents
1. [What Omni-BI does](#1-what-omni-bi-does)
2. [Getting started](#2-getting-started)
3. [A tour of the workbench](#3-a-tour-of-the-workbench)
4. [Adding data](#4-adding-data)
5. [Asking a question](#5-asking-a-question)
6. [Watching the app work](#6-watching-the-app-work)
7. [Views: charts, tables, graphs, briefs](#7-views-charts-tables-graphs-briefs)
8. [Approving actions](#8-approving-actions)
9. [Answers and citations](#9-answers-and-citations)
10. [The decisions log](#10-the-decisions-log)
11. [Public web search and privacy](#11-public-web-search-and-privacy)
12. [Limits, cancelling, and security](#12-limits-cancelling-and-security)
13. [What the app can do (plugins)](#13-what-the-app-can-do-plugins)
14. [Command line reference](#14-command-line-reference)
15. [Configuration reference](#15-configuration-reference)
16. [Troubleshooting and FAQ](#16-troubleshooting-and-faq)

---

## 1. What Omni-BI does

Omni-BI is a local-first business-intelligence workbench. You give it **structured data** (CSV, Parquet or JSON tables) and **unstructured information** (news feeds, web pages). You then ask questions in plain English. For every question, the app:

1. **Decides where to look.** It works out what kind of question you asked, checks which of your datasets, documents, the public web (only if you allow it) and connected MCP tools could answer it, and tells you why it chose or skipped each one.
2. **Investigates.** It runs read-only SQL over your datasets, searches your documents and fetches pages. Every step appears live in the timeline.
3. **Shows its work.** It produces charts, tables, relationship graphs and cited briefs.
4. **Recommends and asks before acting.** It records a decision with its evidence. Anything with a real-world side effect, such as exporting a report or calling a webhook, waits for your approval.

Everything runs on your machine. Data lives in the `data/` folder (SQLite, DuckDB and files), and nothing leaves the machine except calls to the model you configure and web access you explicitly enable.

## 2. Getting started

### Install and start
You need Python 3.12+ with [uv](https://docs.astral.sh/uv/), Node 20+ (only to build the UI), and an OpenAI-compatible model. The default is local [Ollama](https://ollama.com).

```bash
cp .env.example .env                           # then edit if you use a cloud model
ollama pull qwen2.5:3b && ollama pull nomic-embed-text
uv sync
(cd web && npm install && npm run build)
uv run omni-bi serve                           # open http://localhost:8000
```

For a generic OpenAI-compatible endpoint, keep `LLM_PROVIDER=openai` and set these in `.env`:
- `LLM_BASE_URL`, for example `https://api.openai.com/v1`
- `LLM_API_KEY`
- `LLM_MODEL`
- `EMBEDDING_MODEL` and `EMBEDDING_DIM`, which must match the embedding model's output size

### Use OpenRouter
Create an [OpenRouter API key](https://openrouter.ai/settings/keys) and set the following in `.env`, replacing the Ollama values:

```dotenv
LLM_PROVIDER=openrouter
LLM_API_KEY=<your OpenRouter API key>
LLM_MODEL=openai/gpt-4.1-mini
EMBEDDING_MODEL=openai/text-embedding-3-small
EMBEDDING_DIM=1536
```

Restart `uv run omni-bi serve`. You don't need Ollama for this setup: chat and embeddings both use `https://openrouter.ai/api/v1`, regardless of `LLM_BASE_URL`. You can choose a different [tool-capable chat model](https://openrouter.ai/models?supported_parameters=tools) or [embedding model](https://openrouter.ai/api/v1/embeddings/models); match `EMBEDDING_DIM` to the embedding model's output size.

To keep OpenRouter for chat while running embeddings locally with Ollama, set `EMBEDDING_BASE_URL` (and optionally `EMBEDDING_API_KEY`; your `LLM_API_KEY` is never sent to a different host):

```dotenv
LLM_PROVIDER=openrouter
LLM_API_KEY=<your OpenRouter API key>
LLM_MODEL=openai/gpt-4.1-mini
EMBEDDING_BASE_URL=http://localhost:11434/v1
EMBEDDING_MODEL=nomic-embed-text
EMBEDDING_DIM=768
```

If you're switching embedding models, set `OMNI_DATA_DIR` to a new directory and re-ingest your sources there. Existing document vectors aren't compatible with a different model, even if the dimensions match. OpenRouter receives prompts, relevant context (including tool results), and text being embedded. Use a local model if this data must stay on your machine.

### Try it without a model (demo mode)
A scripted demo model replays a fixed investigation, which is useful for learning the UI:

```bash
uv run omni-bi ingest local_dataset --params '{"path": "tests/fixtures/sample_sales.csv"}'
uv run omni-bi ingest rss_news      --params '{"path": "tests/fixtures/sample_news.xml"}'
LLM_PROVIDER=mock OMNI_MOCK_SCRIPT=tests/fixtures/mock_script_northeast.json OMNI_MOCK_DELAY_MS=600 \
  uv run omni-bi serve
```

Then type the scripted question: *Why did Q3 revenue dip in the Northeast region, visualize the monthly trend, and recommend whether to shift supplier allocation?* (any question, including a starter chip, plays the same scripted run). The demo script plays once per server start. Restart the server to replay it.

## 3. A tour of the workbench

![The empty workbench](images/workbench-empty.png)

The screen has a header and three panes:

| Area | What it is for |
| :--- | :--- |
| **Header** | Switch projects, create or rename one, and set *Include Global Knowledge*. The model, *Allow public web search*, and API key are workspace-wide. |
| **Left: Sources / Glossary & Metrics** | Upload files, add a web page or RSS feed, and browse datasets and documents. The second tab holds your business definitions (see [§4](#teach-the-app-your-business-terms)). |
| **Centre: investigation** | Ask questions. Each question becomes a *run card* with a live timeline and the final answer. |
| **Right: Views / Decisions** | The charts, tables, graphs and briefs from your runs, and the audit log of recorded decisions. |

![Header with project, model, web-search switch and API key](images/workspace-bar.png)

The text next to the web-search switch always explains the current policy, for example "No search provider configured…" or "Off: the app only looks at your workspace data and documents."

### Work in a project

Use the project switcher to change which sources, research and decisions you see. **New Project** creates an untitled project immediately. Its first upload, ingest or question gives it a suggested name; after three completed questions it may refine the name once. Rename it yourself to prevent future automatic changes. Existing data starts in **Default Workspace** and follows the same naming rules.

**Include Global Knowledge** lets the assistant use explicitly shared, endorsed glossary entries. It does not add another project's sources or conversation history. An existing source can be linked to multiple projects with the Projects API without creating another copy. Removing a link does not delete the source. You can archive non-default projects and restore them through the API.

### On a phone or narrow window
Below 768px wide the workbench uses bottom tabs: **Sources**, **Research** (the investigation), **Canvas** (run views), **Board** (the project evidence graph) and **Decisions**. A red badge on **Research** counts runs waiting for your approval, and one on **Canvas** counts views you have not looked at yet. Switching tabs never interrupts a run: the timeline keeps streaming in the background.

![The Research tab on a phone, showing the auto-digest and starter questions](images/mobile-digest-home.png)
![The Canvas tab on a phone, with a KPI strip and a chart readout](images/mobile-canvas.png)

On the left, the **Research** tab before your first question shows the auto-digest and its starter questions. On the right, the **Canvas** tab after a run shows a KPI strip two-per-row and a chart. Tapping the chart puts the values for that month in the bar above it.

## 4. Adding data

![Sources panel with an expanded dataset profile](images/sources-panel.png)

### Upload a file
Click **Upload CSV, Parquet, JSON, or RSS/Atom XML** and pick a file:

| File type | Becomes | Stored in |
| :--- | :--- | :--- |
| `.csv`, `.parquet`, `.json` | A **dataset** (a SQL table named after the file) | DuckDB (`data/analytics.duckdb`) |
| `.xml`, `.rss`, `.atom` | One **document** per feed entry | SQLite with keyword and semantic search (`data/omni.db`) |

The confirmation line under the box reports what was added, e.g. "Added 1 dataset(s)" or "Added 4 document(s), 2 duplicate(s) skipped". It also shows data-quality warnings, such as a column that is more than 10% empty. Re-uploading the same content never creates duplicates. Files larger than `UPLOAD_MAX_BYTES` (200 MB by default) are refused.

### Add a web page or RSS feed by URL
Choose **Page** or **RSS** in the drop-down, paste a public `http(s)` URL and click **Add**. Pages are reduced to their main article text. Private and loopback addresses (for example `127.0.0.1`, `192.168.x.x` and cloud metadata IPs) are always blocked.

### The auto-digest home

![Auto-digest home with a KPI strip and starter questions](images/auto-digest-home.png)

As soon as a source arrives, the empty thread stops being blank. The centre pane shows an **auto-digest** of your newest source and a row of **starter questions**:

- **Dataset digest:** row and column counts, the date span, the main metric's total and average, the top category, and any columns that are more than 10% empty. Underneath is a **KPI strip** with the headline numbers (row count, total of the main metric with its last-month change, date span and completeness).
- **Document digest:** length, publication date, source and two key sentences.
- **Starter questions:** up to five one-click questions built from your actual column names and headlines. Each chip shows what it will use (*data*, *documents*, *data + documents* or *decision*). When you have both datasets and documents, cross-source questions such as "Did the news explain changes in revenue?" come first.

Click a chip to ask it straight away; it starts a normal run. The digest is computed instantly with no model call. Set `OMNI_AUTO_DIGEST_LLM=true` to let the model reword the digest (it falls back to the plain version after 8 seconds or on any error). Re-ingesting a source replaces its digest.

### Inspect what you have
- Click a **dataset** to see its column profile: name, type and value range. The app uses this profile to decide whether the dataset can answer a question.
- The **Documents** list shows every ingested article with its title.

Every document and dataset keeps its provenance (source URI, ingestion time and content hash), so later answers can cite them.

### Teach the app your business terms

![Glossary & Metrics tab with a metric and an endorsed query](images/semantic-panel.png)

Open the **Glossary & Metrics** tab in the left pane to record what your organisation means by its terms. Each entry has:

| Field | Meaning |
| :--- | :--- |
| **Kind** | `Metric` (a formula such as `SUM(revenue)`), `Glossary` (a plain definition) or `Endorsed query` (a full, trusted SQL query). |
| **Name** | A unique identifier, e.g. `net_revenue`. |
| **What it means** | The definition in plain words. |
| **Dataset**, **SQL expression or query** | Optional: where and how the metric is computed. |
| **Synonyms** | Other words people use, e.g. `net sales, sales`. |
| **endorsed** | Only endorsed entries are used by the assistant. Untick to keep an entry as a draft. |

Click **+ New** to add an entry, **Edit** to change one, or **Delete** to remove it. Every question includes the project's endorsed entries (sorted by name, up to about 4 KB). With **Include Global Knowledge** on, it also uses endorsed global glossary entries. If you have more than fits, the assistant searches the rest with the `lookup_semantic` tool.

You can also save a good answer's SQL with one click: see **Endorse Query** in [§9](#9-answers-and-citations). To share definitions between workspaces, use `omni-bi semantic export` and `omni-bi semantic import` ([§14](#14-command-line-reference)).

## 5. Asking a question

![Typing a question](images/ask-question.png)

Type into the box at the bottom of the centre pane and press **Enter** or click **Ask**. Use **Shift+Enter** for a new line. In a new thread you can also click a starter question (see [§4](#the-auto-digest-home)).

**Tips for good questions**
- **Name the measure and the slice:** "Q3 revenue in the Northeast" routes better than "how are we doing".
- **Ask for the visual you want:** "…visualize the monthly trend" or "…show a table".
- **Ask for a recommendation** if you want a recorded decision: "recommend whether to…".
- **Ask follow-ups in the same conversation.** The assistant sees the last 3 completed answers of the conversation, so "now break that down by product" works.
- **Ask about the outside world** ("latest news on…", "competitor…", "market…") only if you want public web search. It is used only when it is enabled (see [§11](#11-public-web-search-and-privacy)).

## 6. Watching the app work

As soon as you ask, a run card appears and streams every step live:

![A run in progress](images/run-in-progress.png)

- **Status badge** (top right): `queued`, `running`, `awaiting approval`, `completed`, `failed` or `cancelled`.
- **Run info line**: the model, whether public web search is on, and the step count.
- **"Now:" banner**: what the app is doing at this moment.
- **"What the app did"**: the timeline. Each row shows an icon for the kind of step, a status dot, a plain-English label, its outcome and its duration. Click ▸ to expand it.

### Step kinds

| Icon | Kind | Meaning |
| :---: | :--- | :--- |
| 🧭 | `routing` | Deciding where to look (the source plan). |
| 🔎 | `probe` | A quick check of a source, e.g. "Matching the question to dataset columns and values". |
| 🧠 | `llm` | The model deciding the next step; the outcome shows which tools it chose. |
| 🛠️ | `tool` | A research tool running, e.g. read-only SQL, document search, building a chart. |
| ✋ | `action` | A side-effecting action: an approval request, or the approved action running. |
| ✍️ | `synthesis` | Writing the final answer when the step or token budget is nearly used. |

### Step statuses

| Dot | Status | Meaning |
| :---: | :--- | :--- |
| pulsing blue | `running` | In progress now. |
| green | `ok` | Finished successfully. |
| red | `error` | Failed. The outcome line says why, and the run usually continues. |
| grey | `skipped` | Not run, e.g. a source that policy excludes. |
| amber | `cancelled` | Stopped because you cancelled the run. |

### The source plan: why the app looks where it looks

![The routing step with its source plan](images/source-plan.png)

The first step, **Deciding where to look**, shows:
- **Question type:** the detected intents. `quantitative` means numbers and measurements, `explanatory` means "why" questions, `external` means the outside world, and `decision` means you want a recommendation.
- **Candidates**, with an icon for each kind of source: 🗂️ dataset, 📚 all workspace documents, 📄 a specific document, 🌐 public web, 🔌 MCP tool. Selected sources are shown in green with the reason, e.g. "Matches columns region, revenue, supplier and contains Northeast". Skipped sources are struck through with the reason, e.g. "Skipped: public web access is not enabled for this workspace".

The plan is a strong hint to the model, not a cage. If the evidence points elsewhere, the model can still use any enabled tool, and you will see it in the timeline.

### Step details

![An expanded SQL step](images/step-details.png)

Expand a step to see:
- **Request:** what was asked, e.g. the exact SQL and its purpose, or the search query.
- **Result:** for example the row count, which datasets were used, or which document IDs were found.
- **Evidence:** the sources that can be cited.

Secrets and long values are redacted before they reach the timeline.

## 7. Views: charts, tables, graphs, briefs

![A chart produced by a run](images/chart-view.png)

Visuals appear in the **Views** tab (**Canvas** on a phone) as soon as they are created:

| Kind | Rendered with | Typical use | On a phone |
| :--- | :--- | :--- | :--- |
| `kpi_strip` | Up to 6 headline numbers with a change pill and a small trend line | "At a glance" figures. | Two per row. |
| `chart` | ECharts (bar, line, area, pie, scatter) | Trends and comparisons. | Shorter chart; tap or drag across it and the bar above the chart shows that point's values. |
| `anomaly_card` | Coloured edge by severity, observed vs expected, trend line | One flagged deviation and why it matters. | Same; tap **Ask: …** to put its follow-up question in the prompt box. |
| `table` | Data grid with the first column pinned | Exact figures and rankings. | One card per row; tap a card to see every column. **Table view** switches to the grid (4 columns, pick others under **Columns**). |
| `card_list` | One card per entity with a status pill and up to 3 key fields | Suppliers, customers, accounts. | Same; tap a card for all its fields and sources. |
| `comparison_matrix` | Side-by-side table, best value per row highlighted green | Comparing 2–6 options. | Pick two options to compare; each group of rows folds open. |
| `graph` | Interactive node-link diagram | Relationships, e.g. supplier → region → incident. | Opens as an ego explorer (below); **Open full canvas** shows the diagram. |
| `ego_explorer` | One entity, its connections grouped by relation | "What is connected to X?" | Tap a connection to move to it; the trail at the top takes you back. |
| `brief` | Markdown with citation badges | A short written summary with sources. | Same. |

The "from N source(s)" note tells you how many pieces of evidence the view is built on. Views persist, and each one is linked from the decision it supports.

Every completed run is guaranteed to emit at least one visual (`view_created` event before `run_completed`). If the model answers without calling `create_view`, Vernier synthesizes a deterministic fallback view from the run's outputs: `kpi_strip` (1 row, 1–4 columns), `chart` (2+ rows with numeric data), `table` (other tabular rows), or `brief` (cited Markdown summary). Fallback views are persisted and available via `GET /v1/runs/{id}/views`; the `view_created` event carries metadata only (no raw rows or prompt text).

![A table rendered as one card per row on a phone](images/mobile-table-cards.png)
![An ego explorer centred on one entity on a phone](images/mobile-ego-explorer.png)

On a phone a table becomes a list of cards (left), and a graph opens as an ego explorer centred on one entity (right).

**Ego explorer.** Instead of a tangle of nodes, you see one entity in a dark-bordered card with its connections listed underneath, grouped by relation: "ships to →" for links going out and "← disrupts" for links coming in. A connection backed by documents shows how many. On a desktop, the **Ego view** button above a graph switches to this layout too.

On a desktop the same run fills the canvas pane with every view kind side by side:

![The desktop canvas with a KPI strip, a chart with legend chips and an anomaly card](images/v02-desktop-canvas.png)

A comparison matrix puts the options in columns and highlights the best value in each row:

![A comparison matrix of two carriers](images/comparison-matrix.png)

## 8. Approving actions

When the app wants to do something with a real-world effect, the run pauses with the status `awaiting approval` and shows an approval card:

![Approval card](images/approval-card.png)

- The card shows the action, what it does and its exact arguments.
- **Approve** runs the action exactly once and then resumes the investigation.
- **Reject** does not run it. The model is told it was rejected and continues without it.
- Your optional **note** is passed to the model either way, e.g. "export as HTML instead".

The app is bound to the exact arguments you saw: they cannot change between the moment you review them and execution. Approvals stay valid across server restarts. A paused run can be resumed later, or cancelled.

Exported briefs (`export_report`) are written to `data/exports/`.

## 9. Answers and citations

![Final answer with numbered citations](images/final-answer.png)

The answer cites its evidence with numbered pills such as **[1]** and **[2]**. The row of badges above the answer lists the same sources in the same order: 🗂️ for datasets and 📄 for documents (articles and pages).

**See the exact evidence.** Click a pill or a badge to see the passage the app actually retrieved for that source: the first result rows of a dataset query, or the matching text of a document. On a desktop it opens as a small popover (close it with ✕ or Escape). On a phone it opens as a sheet from the bottom of the screen (close it with ✕ or your browser's Back button). If the app cited a source without retrieving a passage from it, the popover says so instead of guessing.

![A citation popover with the retrieved passage](images/citation-popover.png)

**Freshness strip.** The line under **Answer** names the cited sources, the number of source rows behind the figures, and when the newest source was ingested ("Updated 5m ago"). Charts and other views show the same strip for their own sources.

**How was this calculated?** Click this link under an answer or a view to open the trust drawer. It shows:
- the exact read-only SQL that ran, with a **Copy** button
- coverage: result rows and source rows, and whether the result was cut off by the row limit
- the filters that were applied (`WHERE` conditions)
- each cited source with its passage and ingestion time
- any caveats

![The trust drawer](images/trust-drawer.png)

On a phone the trust drawer opens as a sheet from the bottom of the screen:

![The trust drawer as a bottom sheet on a phone](images/mobile-trust-drawer.png)

Caveats also appear as coloured pills on the freshness strip:

| Pill | Meaning |
| :--- | :--- |
| **Partial coverage** (amber) | A query hit the row limit, so the figures only cover part of the data. |
| **Stale source** (amber) | A source was ingested more than 30 days ago. Re-ingest it if it changes often. |
| **Low confidence** (amber) | A document search found nothing, so the answer leans on less evidence. |
| **Source blocked** (rose) | A web page could not be fetched or had no readable text. |
| **Unverified claim** (rose) | The answer mentions an ID that no tool returned during this run. |

If the answer mentions an ID that no tool returned during this run, an **unverified** warning also lists it under the answer. Treat that claim with caution.

**Endorse Query.** When a completed run used SQL successfully, an **✓ Endorse Query** button appears under the answer. Click it to save that run's SQL to **Glossary & Metrics** as an endorsed query, named after your question. Later questions will reuse it instead of writing the SQL from scratch. You can rename or edit it in the Glossary & Metrics tab.

Here is the whole run after completion, with the timeline, the approval and the answer in the centre and the chart on the right:

![A completed run](images/run-completed.png)

## 10. The decisions log

![Decisions log with evidence](images/decisions-log.png)

Open the **Decisions** tab to see every recommendation the app recorded:
- Filter by text or by confidence (`low`, `medium`, `high`).
- Click a decision to see its recommendation, rationale, assumptions, the options considered with their pros and cons, and its **evidence**. Evidence covers the datasets, documents and views it relied on, and any linked views are rendered inline.

Use this log as your audit trail: every decision links back to verifiable sources.

Open a decision's **Outcome check-in** to schedule a review date, mark the outcome **Confirmed**, **Partial**, or **Wrong**, and record what happened. A lesson from a partial or wrong outcome becomes a proposal; it does not change future runs until approved.

### System Learning

Click **Learning** in the workspace header to see the current project's working brief, proposed and applied changes, source reliability, and reusable playbooks. A successful retry can teach Vernier a read-only SQL pattern. Explicitly rejecting an action with a note can suggest a judgment rule. Review the note and evidence run before choosing **Approve**, **Promote to Global**, or **Dismiss**. Approve keeps the rule in this project. Promote shares the rule text only with projects that enabled **Include Global Knowledge**. Do not promote notes that contain private project details.

**Rollback** reverses a change without removing its audit entry. It cannot overwrite a newer change. Sources that are repeatedly blocked fall out of automatic recommendations, but the acquisition policies still apply when you pick a source directly.

An endorsed investigation with at least three successful tool steps can produce a draft playbook. Activate it in **Learning**, then click **Run playbook** to repeat the tool sequence as suggestions for a new run. It uses current sources and budgets and asks for approval again before any action.

![Learning Drawer with a project rule pending review](images/learning-drawer.png)

![Learning Drawer on a phone](images/mobile-learning-drawer.png)

## 11. Public web search and privacy

By default the app **never searches the public internet**. It only fetches URLs that you paste, or that appear in your own question or documents. Web search needs two things:

1. **The administrator configures a provider** in `.env`: [SearXNG](https://docs.searxng.org/) with its URL, or Tavily/Exa with the corresponding key.
2. **You opt in** for the workspace by ticking **Allow public web search** in the header.

When web search is on:
- It is used for questions about the outside world, or when your workspace has nothing relevant.
- When workspace coverage is `MISSING` or `PARTIAL`, Vernier automatically acquires 3–5 public pages, stores raw snapshots (Bronze blobs), indexes readable text (Silver documents), and emits a `data_organized` event. For quantitative or comparative questions, structured tables or metric sentences are extracted into a scoped Silver Parquet dataset (`web_extracted_<run_id>`) so SQL can analyze them immediately.
- Only a **minimized query** is sent. Dataset and table names, column names, `snake_case` identifiers, URLs, emails, IP addresses, long numbers and secret-like strings are removed. The step details show exactly what was sent.
- Search results are treated as *leads*. A page must be fetched and stored before it can be cited.

When web search is off or not configured, the source plan says so with a "Skipped: …" reason, so you always know.

### Blocked pages and manual clips

Public fetching respects publisher robots rules and rate limits. If a page asks for a login or payment, returns a challenge, or keeps responding with a rate limit, Vernier stops and records the reason in that project. It does not index the response as evidence or try a different way around the block. Use an openly available primary source, or attach a copy you are permitted to provide.

To attach a clip through the API, get the ID from `GET /v1/projects/{id}/blocked-sources`, then send `POST /v1/projects/{id}/manual-clip` as multipart form data with `blocked_source_id` and either `html` or `file`. It accepts pasted HTML, PDF, PNG, JPEG and WebP. The maximum is 10 MB or `UPLOAD_MAX_BYTES`, whichever is smaller. The raw clip stays local; the app extracts text locally where available, and records the SHA-256 checksum for verification. A screenshot is stored as evidence without OCR.

For an ordinary public page with little visible text, an administrator can opt into Chromium rendering. You can also explicitly select a configured Jina or Firecrawl reader in an individual `web_url` ingest (`params.reader`); doing so shares that URL with the reader. Do not select a reader for a private URL. The assistant never selects a third-party reader on its own.

### Investigation Board

Open **Board** in the desktop results navigation or from the bottom tabs on a phone. **Add entity** starts a card for a person, organization, facility, domain, or another typed entity. Inspect a card to link it to another node, review identity matches, or run a transform. A transform looks up public evidence for one entity (if workspace web access is on) or inspects a local attachment. The result keeps separate statements and source snapshots. Conflicting addresses or statuses are marked *contested*, not overwritten. **Same entity** groups both sets of evidence; **Undo** separates them again. **Different entities** keeps the identities separate.

On desktop, choose **Layered**, **Radial**, **Grouped**, or **Stress**. Drag a card to pin it so it stays put across layout changes and reloads. Zoom in for more card detail, use the date range to filter dated evidence, or open **Selective Expand** to choose which neighbors of a busy node to show. On phones the Board starts in a single-entity explorer; **Peek canvas** opens the graph.

![Desktop Investigation Board](images/investigation-board.png)

![Investigation Board on a phone](images/mobile-investigation-board.png)

A **Paywall** or **Source blocked** card shows why collection stopped. Open the card for public primary-source links or to paste HTML, select a local file, or drop a permitted PDF or screenshot. Once saved, the block clears and the evidence sheet shows the clip's file type and available page count or image dimensions.

![Manual Clip Card next to the desktop board](images/paywall-manual-clip.png)

![Manual Clip Card on a phone](images/mobile-paywall-manual-clip.png)

## 12. Limits, cancelling, and security

- **Budgets.** Each run is limited by the number of model steps, tokens, tool calls and total time (`DEFAULT_MAX_*` settings). When a limit is close, the app writes the best answer it can from the evidence gathered so far (a ✍️ `synthesis` step).
- **Cancel.** Click **Cancel** on a running or paused run. The current step stops and is marked `cancelled`.
- **Read-only SQL.** The app can only run `SELECT` queries. Writes, file access and extensions are refused, and results are capped at `SQL_ROW_LIMIT` rows.
- **Untrusted content.** Text from web pages and feeds is treated as data, never as instructions.
- **Sharing the server.** If you expose the app beyond `localhost`, set `OMNI_API_KEY`. Users then click **🔑 API key** in the header and enter it. The key is stored only in that browser.
- **Reconnecting.** If your connection drops, the timeline reconnects and replays missed steps without gaps or duplicates.

## 13. What the app can do (plugins)

`uv run omni-bi plugins` lists each plugin, whether it is available and, if not, why.

| Plugin | Kind | What it does | Needs approval |
| :--- | :--- | :--- | :---: |
| `local_dataset` | ingestor | Registers a CSV, Parquet or JSON file through the Medallion Bronze/Silver Parquet pipeline. | — |
| `dlt_connector` | ingestor | Syncs structured `rest_api`, `filesystem`, `sql_database`, `github`, or `stripe` sources incrementally via `dlt` into Medallion Parquet. | — |
| `rss_news` | ingestor | Imports entries from an RSS or Atom feed (URL or uploaded file). | — |
| `web_url` | ingestor | Imports the main text of a public web page. | — |
| `list_sources` | tool | Lists datasets (with columns) and documents. | no |
| `duckdb_sql` | tool | Runs one read-only `SELECT` over your datasets. | no |
| `doc_search` | tool | Keyword and semantic search over your documents. | no |
| `web_fetch` | tool | Fetches a public page, stores it with provenance and returns a citeable excerpt. | no |
| `web_search` | tool | Searches the public web (only when configured and enabled). | no |
| `lookup_semantic` | tool | Searches your endorsed metrics, glossary terms and queries by name, synonym or description. | no |
| `create_view` | tool | Builds any of the nine view kinds in [§7](#7-views-charts-tables-graphs-briefs). | no |
| `record_decision` | tool | Records a recommendation with options, confidence and evidence. | no |
| `chart_spec`, `table_spec`, `graph_spec`, `brief_spec` | visualizer | Turn data into charts, tables, graphs and briefs for `create_view`. | — |
| `kpi_strip_spec`, `card_list_spec`, `ego_explorer_spec`, `anomaly_card_spec`, `comparison_matrix_spec` | visualizer | Phone-friendly view kinds: headline numbers, entity cards, one entity's connections, a flagged anomaly, and a side-by-side comparison. | — |
| `export_report` | action | Writes a Markdown or HTML decision brief to `data/exports/`. | **yes** |
| `webhook` | action | Sends a decision summary to `WEBHOOK_URL`. | **yes** |
| `sec_edgar` | transform | Looks up an organization's public SEC records. | user-invoked |
| `rdap_ct` | transform | Looks up public registration and certificate records for an exact domain. | user-invoked |
| `healthcare_npi_cms` | transform | Retrieves public NPI/CMS professional and facility evidence, not patient data. | user-invoked |
| `wikidata_academic` | transform | Finds public knowledge and publication evidence. | user-invoked |
| `local_exiftool` | transform | Reads local metadata from an attachment already linked to the project. | user-invoked |
| `web_pivot` | transform | Searches for public evidence and checks links using the normal fetch policy. | user-invoked |
| `mcp_<server>_<tool>` | tool | Read-only tools from MCP servers your administrator allowlisted (off by default). | no |

## 14. Command line reference

| Command | Purpose |
| :--- | :--- |
| `uv run omni-bi serve [--host H] [--port P]` | Runs the API and the workbench on one port (default `127.0.0.1:8000`). |
| `uv run omni-bi worker [--poll-interval S] [--heartbeat-interval S] [--drain-timeout S]` | Runs the isolated background job worker loop with periodic heartbeats and graceful `SIGTERM` drain. |
| `uv run omni-bi ingest <plugin> --params '<json>'` | Runs an ingestor, e.g. `ingest local_dataset --params '{"path": "sales.csv"}'`. Local file paths are allowed only here, not over HTTP. |
| `uv run omni-bi plugins` | Lists plugins, availability and approval requirements. |
| `uv run omni-bi semantic export <path.yaml>` | Writes every Glossary & Metrics entry to a YAML file. |
| `uv run omni-bi semantic import <path.yaml>` | Loads entries from YAML. Entries are matched by `name`: existing ones are updated, new ones are created. |
| `uv run omni-bi schema [--out openapi.json]` | Exports the OpenAPI description of the HTTP API. |
| `uv run omni-bi version` | Prints the version. |

The semantic YAML file looks like this (only `kind`, `name` and `description` are required):

```yaml
version: 1
entries:
  - kind: metric
    name: net_revenue
    description: Revenue after refunds; the headline sales figure.
    dataset_name: sample_sales
    sql_expression: SUM(revenue)
    synonyms: [net sales, sales]
    endorsed: true
```

## 15. Configuration reference

All settings are read from environment variables or `.env`. See `.env.example` for a commented template.

| Setting | Default | Purpose |
| :--- | :--- | :--- |
| `OMNI_DATA_DIR` | `data` | Folder for `omni.db`, `analytics.duckdb`, `blobs/` and `exports/`. |
| `OMNI_API_KEY` | *(unset)* | If set, every API call must send it in `X-API-Key`. |
| `OMNI_HOST` / `OMNI_PORT` | `127.0.0.1` / `8000` | Bind address for `serve`. |
| `LLM_PROVIDER` | `openai` | `openai` (configurable OpenAI-compatible endpoint), `openrouter` (hosted OpenRouter API), or `mock` (scripted demo model). |
| `LLM_BASE_URL` | `http://localhost:11434/v1` | Chat endpoint for `openai` mode (and default for embeddings). OpenRouter uses `https://openrouter.ai/api/v1` for chat instead. |
| `LLM_API_KEY` | `ollama` | Model API key. Required when selecting `openrouter`. |
| `LLM_MODEL` | `qwen2.5:3b` | Chat model with tool calling. |
| `LLM_TIMEOUT_SECONDS` | `120` | Per-call model timeout. |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `nomic-embed-text` / `768` | Embedding model for semantic search; the dimension must match the model. |
| `EMBEDDING_BASE_URL` | *(unset)* | Optional separate OpenAI-compatible endpoint for embeddings (e.g. local Ollama while chat uses OpenRouter). Defaults to the chat endpoint. |
| `EMBEDDING_API_KEY` | *(unset)* | Optional API key for `EMBEDDING_BASE_URL`. Reuses `LLM_API_KEY` only on the same origin; otherwise defaults to `ollama`. |
| `OMNI_MOCK_SCRIPT` | *(unset)* | Mock mode: JSON script of model turns to replay. |
| `OMNI_MOCK_DELAY_MS` | `0` | Mock mode: delay per model turn (for demos). |
| `DEFAULT_MAX_STEPS` | `12` | Model calls per run. |
| `DEFAULT_MAX_TOTAL_TOKENS` | `64000` | Tokens per run. |
| `DEFAULT_TIMEOUT_SECONDS` | `180` | Active time per run (time spent waiting for approval is not counted). |
| `DEFAULT_MAX_TOOL_CALLS` | `24` | Tool calls per run. |
| `TOOL_TIMEOUT_SECONDS` | `30` | Per-tool timeout. |
| `SQL_ROW_LIMIT` / `SQL_TIMEOUT_SECONDS` | `500` / `10` | Read-only SQL result cap and timeout. |
| `OMNI_AUTO_DIGEST_LLM` | `false` | Let the LLM polish each new source's digest and starter questions (8 s limit; otherwise the instant deterministic digest is used). |
| `ROUTE_SEMANTIC_MAX_DISTANCE` | `0.55` | How close a meaning-only document match must be to count as relevant. Lower is stricter. |
| `WEB_SEARCH_PROVIDER` | `none` | `none`, `searxng`, `tavily`, or `exa`. |
| `WEB_SEARCH_URL` | *(unset)* | SearXNG base URL. |
| `WEB_SEARCH_MAX_RESULTS` | `5` | Results per search. |
| `FETCH_MAX_BYTES` / `FETCH_TIMEOUT_SECONDS` | `2000000` / `15` | Limits for fetching public pages. |
| `OMNI_CONTACT_USER_AGENT` | Project contact URL | Public crawler identity. Replace with your project's contact string if appropriate. |
| `OMNI_PLAYWRIGHT_FALLBACK` | `false` | Opt in to Chromium rendering for eligible public SPA shells; requires the optional extra and a browser. |
| `JINA_API_KEY` / `FIRECRAWL_API_KEY` | *(unset)* | Optional keys for individual, explicitly selected public URL reads. |
| `TAVILY_API_KEY` / `EXA_API_KEY` | *(unset)* | Key for the selected public search provider. |
| `OPENALEX_API_KEY` / `NCBI_API_KEY` | *(unset)* | Reserved for registry adapters; not used by page ingestion or search. |
| `UPLOAD_MAX_BYTES` | `200000000` | Maximum upload size. |
| `WEBHOOK_URL` | *(unset)* | Target for the `webhook` action; the action is unavailable if unset. |
| `OMNI_PLUGIN_DIRS` | *(empty)* | Extra trusted plugin folders, separated by `:` (`;` on Windows). |
| `OMNI_READYZ_REQUIRE_WORKER` | `false` | Require a fresh worker heartbeat (<`WORKER_HEARTBEAT_TTL_SECONDS`) for `/readyz` to return `200` (set `true` in `compose.yaml`). |
| `OMNI_READYZ_CHECK_LLM` | `false` | Probe the configured LLM `/models` endpoint inside `/readyz` (skipped in `mock` mode). |
| `WORKER_POLL_INTERVAL_SECONDS` | `1.0` | Delay between empty queue polls in `omni-bi worker`. |
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | `15.0` | How often `omni-bi worker` updates `worker_heartbeat` in SQLite `meta`. |
| `WORKER_HEARTBEAT_TTL_SECONDS` | `60.0` | Maximum heartbeat age before `/readyz` reports the worker as `stale`. |
| `WORKER_DRAIN_TIMEOUT_SECONDS` | `25.0` | Seconds `omni-bi worker` waits for an active job to finish after `SIGTERM`/`SIGINT`. |
| `MCP_ENABLED` | `false` | Turns on the MCP bridge. |
| `MCP_SERVERS_JSON` | `[]` | Allowlisted MCP servers, e.g. `[{"name":"news","url":"http://localhost:9000/mcp","allowed_tools":["search_news"]}]`. |

## 16. Troubleshooting and FAQ

| Symptom | Likely cause and fix |
| :--- | :--- |
| The page shows `{"detail":"Not Found"}` at `/` | The UI is not built. Run `cd web && npm install && npm run build`, then restart `serve`. |
| A run fails immediately with a connection error | The model endpoint is unreachable. For Ollama, check `LLM_BASE_URL` and that Ollama is running (`ollama list`). For OpenRouter, check connectivity to `openrouter.ai`. |
| OpenRouter reports an authentication or model error | Check your OpenRouter key in `LLM_API_KEY`, your account's access to the selected models, and the IDs in `LLM_MODEL` and `EMBEDDING_MODEL`. |
| Every request returns 401 | `OMNI_API_KEY` is set. Click **🔑 API key** and enter it. |
| The source plan says no dataset matches | Your question doesn't mention column names or values. Name the measure or slice (e.g. "revenue by region"), or check the dataset profile. |
| Documents are not found by meaning | Semantic search needs an embedding model. Check `EMBEDDING_MODEL`, and that `EMBEDDING_DIM` matches its output. |
| Web search shows "Skipped" | It is not configured or not enabled; see [§11](#11-public-web-search-and-privacy). |
| The answer shows an **unverified** warning | The model cited an ID no tool returned. Check the claim against the timeline evidence. |
| Demo mode answers "No further steps scripted." | The demo script plays once per server start. Restart `serve`. |
| A run stops with a budget message | Raise the `DEFAULT_MAX_*` limits, or ask a narrower question. |
| `webhook` is unavailable | Set `WEBHOOK_URL`. |
