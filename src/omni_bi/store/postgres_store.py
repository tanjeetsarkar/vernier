"""`PostgresStore`: v2.0 `MetadataStore` over PostgreSQL 17 + `pgvector` + `tsvector`."""

from __future__ import annotations

from omni_bi.store.postgres_acquisition import PostgresAcquisitionMixin
from omni_bi.store.postgres_approvals import PostgresApprovalMixin
from omni_bi.store.postgres_batches import PostgresBatchJobsMixin
from omni_bi.store.postgres_digests import PostgresDigestMixin
from omni_bi.store.postgres_governance import PostgresGovernanceMixin
from omni_bi.store.postgres_investigation import PostgresInvestigationMixin
from omni_bi.store.postgres_learning import PostgresLearningMixin
from omni_bi.store.postgres_ontology import PostgresOntologyMixin
from omni_bi.store.postgres_packs import PostgresPacksMixin
from omni_bi.store.postgres_pipeline import PostgresPipelineMixin
from omni_bi.store.postgres_projects import PostgresProjectMixin
from omni_bi.store.postgres_reports import PostgresReportsMixin
from omni_bi.store.postgres_runs import PostgresRunStateMixin
from omni_bi.store.postgres_security import PostgresSecurityMixin
from omni_bi.store.postgres_semantic import PostgresSemanticMixin
from omni_bi.store.postgres_settings import PostgresSettingsMixin
from omni_bi.store.postgres_skills import PostgresSkillsMixin
from omni_bi.store.postgres_telemetry import PostgresTelemetryMixin
from omni_bi.store.postgres_transform_jobs import PostgresTransformJobMixin
from omni_bi.store.postgres_watches import PostgresWatchesMixin
from omni_bi.store.postgres_working_brief import PostgresWorkingBriefMixin


class PostgresStore(
    PostgresAcquisitionMixin,
    PostgresRunStateMixin,
    PostgresApprovalMixin,
    PostgresSemanticMixin,
    PostgresDigestMixin,
    PostgresProjectMixin,
    PostgresInvestigationMixin,
    PostgresLearningMixin,
    PostgresWorkingBriefMixin,
    PostgresTelemetryMixin,
    PostgresTransformJobMixin,
    PostgresPipelineMixin,
    PostgresWatchesMixin,
    PostgresSecurityMixin,
    PostgresGovernanceMixin,
    PostgresSettingsMixin,
    PostgresReportsMixin,
    PostgresOntologyMixin,
    PostgresPacksMixin,
    PostgresSkillsMixin,
    PostgresBatchJobsMixin,
):
    """Concrete async PostgreSQL metadata store. Construct via `await PostgresStore.create(...)`."""
