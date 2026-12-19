"""`SQLiteStore`: the v1 `MetadataStore` (WAL SQLite + FTS5 + sqlite-vec) in `data/omni.db`."""

from __future__ import annotations

from omni_bi.store.sqlite_approvals import ApprovalMixin
from omni_bi.store.sqlite_knowledge import KnowledgeMixin
from omni_bi.store.sqlite_runs import RunStateMixin


class SQLiteStore(KnowledgeMixin, RunStateMixin, ApprovalMixin):
    """Concrete metadata store. Construct with a path (or ':memory:') and the embedding dim."""
