"""`SQLiteStore`: the v1 `MetadataStore` (WAL SQLite + FTS5 + sqlite-vec) in `data/omni.db`."""

from __future__ import annotations

from omni_bi.store.sqlite_acquisition import AcquisitionMixin
from omni_bi.store.sqlite_approvals import ApprovalMixin
from omni_bi.store.sqlite_batches import BatchJobsMixin
from omni_bi.store.sqlite_digests import DigestMixin
from omni_bi.store.sqlite_governance import GovernanceMixin
from omni_bi.store.sqlite_investigation import InvestigationMixin
from omni_bi.store.sqlite_learning import LearningMixin
from omni_bi.store.sqlite_ontology import OntologyMixin
from omni_bi.store.sqlite_packs import PacksMixin
from omni_bi.store.sqlite_pipeline import PipelineMixin
from omni_bi.store.sqlite_projects import ProjectMixin
from omni_bi.store.sqlite_reports import ReportsMixin
from omni_bi.store.sqlite_runs import RunStateMixin
from omni_bi.store.sqlite_security import SecurityMixin
from omni_bi.store.sqlite_semantic import SemanticMixin
from omni_bi.store.sqlite_settings import SettingsMixin
from omni_bi.store.sqlite_skills import SkillsMixin
from omni_bi.store.sqlite_telemetry import TelemetryMixin
from omni_bi.store.sqlite_transform_jobs import TransformJobMixin
from omni_bi.store.sqlite_watches import WatchesMixin
from omni_bi.store.sqlite_working_brief import WorkingBriefMixin


class SQLiteStore(
    AcquisitionMixin,
    RunStateMixin,
    ApprovalMixin,
    SemanticMixin,
    DigestMixin,
    ProjectMixin,
    InvestigationMixin,
    LearningMixin,
    WorkingBriefMixin,
    TelemetryMixin,
    TransformJobMixin,
    PipelineMixin,
    WatchesMixin,
    SecurityMixin,
    GovernanceMixin,
    SettingsMixin,
    ReportsMixin,
    OntologyMixin,
    PacksMixin,
    SkillsMixin,
    BatchJobsMixin,
):
    """Concrete metadata store. Construct with a path (or ':memory:') and the embedding dim."""
