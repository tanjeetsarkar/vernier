"""SQLite row and snapshot codecs for project learning."""

import json
import sqlite3

from omni_bi.learning_models import Playbook, ProjectMemoryEntry
from omni_bi.project_models import AdaptationRecord


def read_memory(row: sqlite3.Row) -> ProjectMemoryEntry:
    fields = dict(row)
    fields["trigger_keywords"] = json.loads(fields.pop("trigger_keywords_json"))
    fields["evidence_run_ids"] = json.loads(fields.pop("evidence_run_ids_json"))
    return ProjectMemoryEntry.model_validate(fields)


def read_playbook(row: sqlite3.Row) -> Playbook:
    fields = dict(row)
    fields["steps"] = json.loads(fields.pop("steps_json"))
    return Playbook.model_validate(fields)


def read_adaptation(row: sqlite3.Row) -> AdaptationRecord:
    fields = dict(row)
    fields["before_json"] = json.loads(fields["before_json"])
    fields["after_json"] = json.loads(fields["after_json"])
    fields["evidence_run_ids"] = json.loads(fields.pop("evidence_run_ids_json"))
    return AdaptationRecord.model_validate(fields)


def save_adaptation(conn: sqlite3.Connection, record: AdaptationRecord) -> None:
    conn.execute(
        "INSERT INTO adaptations (id, project_id, scope, kind, summary, target_id, before_json,"
        " after_json, evidence_run_ids_json, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            record.id,
            record.project_id,
            record.scope,
            record.kind,
            record.summary,
            record.target_id,
            json.dumps(record.before_json),
            json.dumps(record.after_json),
            json.dumps(record.evidence_run_ids),
            record.status,
            record.created_at.isoformat(),
        ),
    )


def save_memory(conn: sqlite3.Connection, item: ProjectMemoryEntry) -> None:
    conn.execute(
        "INSERT INTO project_memory (id, project_id, kind, title, rule_text, trigger_keywords_json,"
        " evidence_run_ids_json, origin, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id, kind=excluded.kind,"
        " title=excluded.title, rule_text=excluded.rule_text,"
        " trigger_keywords_json=excluded.trigger_keywords_json,"
        " evidence_run_ids_json=excluded.evidence_run_ids_json, origin=excluded.origin,"
        " status=excluded.status, updated_at=excluded.updated_at",
        (
            item.id,
            item.project_id,
            item.kind,
            item.title,
            item.rule_text,
            json.dumps(item.trigger_keywords),
            json.dumps(item.evidence_run_ids),
            item.origin,
            item.status,
            item.created_at.isoformat(),
            item.updated_at.isoformat(),
        ),
    )
    conn.execute("DELETE FROM project_memory_fts WHERE memory_id=?", (item.id,))
    if item.status == "active":
        conn.execute(
            "INSERT INTO project_memory_fts (memory_id, project_id, title, rule_text)"
            " VALUES (?,?,?,?)",
            (
                item.id,
                item.project_id,
                item.title,
                " ".join([item.rule_text, *item.trigger_keywords]),
            ),
        )
