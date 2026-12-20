"""Exact US NPI lookup; only public professional attributes and CMS group listings."""

from __future__ import annotations

import re
from itertools import islice
from urllib.parse import urlencode

from pydantic import BaseModel, Field

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, TransformResult
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput, obj, rows, text

_NPPES = "NPPES NPI Registry"
_CMS = "CMS Doctors and Clinicians"
_NPI_PATTERN = r"[0-9]{10}"
_CMS_DATASET = "https://data.cms.gov/provider-data/api/1/datastore/query/mj5m-pzi6/0"


class HealthcareNpiCmsInput(StrictInput):
    npi: str | None = Field(default=None, pattern=rf"^{_NPI_PATTERN}$")
    include_cms: bool = Field(default=True, description="Include exact CMS clinician listings")
    max_cms_rows: int = Field(default=10, ge=1, le=25)


def _npi(value: object) -> str | None:
    raw = text(value)
    if not re.fullmatch(_NPI_PATTERN, raw) or raw[0] not in "12":
        return None
    # NPI uses the Luhn check digit including the constant 80840 issuer prefix.
    total = 0
    for i, char in enumerate(reversed(f"80840{raw}")):
        digit = int(char) * (2 if i % 2 else 1)
        total += digit if digit < 10 else digit - 9
    return raw if total % 10 == 0 else None


class HealthcareNpiCmsTransform:
    name = "healthcare_npi_cms"
    description = "Look up exact US NPIs and public professional details in NPPES and CMS."
    input_schemas: tuple[EntitySchema, ...] = ("Facility", "Person")
    cache_ttl_seconds = 86_400
    version = "1"
    uses_web = True
    InputSchema: type[BaseModel] = HealthcareNpiCmsInput

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: HealthcareNpiCmsInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        if not evidence.web_allowed():
            return evidence.result
        known_npi = _npi(entity.identifiers.get("npi"))
        npi = _npi(params.npi) if params.npi is not None else known_npi
        if not npi or (known_npi is not None and npi != known_npi):
            evidence.note("Provide a valid NPI matching the selected entity's NPI, if known.")
            return evidence.result
        query = urlencode({"version": "2.1", "number": npi, "limit": 1})
        retrieved = await evidence.public_json(
            f"https://npiregistry.cms.hhs.gov/api/?{query}", _NPPES
        )
        if retrieved is None:
            return evidence.result
        body, snapshot = retrieved
        person = entity.schema_type == "Person"
        expected_type = "NPI-1" if person else "NPI-2"
        match = next(
            (
                row
                for row in rows(obj(body).get("results"))
                if text(row.get("number")) == npi and row.get("enumeration_type") == expected_type
            ),
            None,
        )
        if match is None:
            evidence.note(
                "NPPES did not return an exact NPI and provider type match.", level="info"
            )
            return evidence.result
        basic = obj(match.get("basic"))
        name = (
            " ".join(filter(None, (text(basic.get("first_name")), text(basic.get("last_name")))))
            if person
            else text(basic.get("organization_name"))
        )
        provider = (
            entity.id
            if npi == known_npi
            else evidence.candidate(entity.schema_type, name, "npi", npi, country="US")
        )
        fields = {
            "npi": npi,
            "provider_name": name,
            "provider_status": basic.get("status"),
        }
        if person:
            fields["professional_credential"] = basic.get("credential")
        location = next(
            (
                row
                for row in rows(match.get("addresses"))
                if row.get("address_purpose") == "LOCATION"
            ),
            {},
        )
        fields.update(practice_city=location.get("city"), practice_state=location.get("state"))
        for prop, value in fields.items():
            evidence.statement(provider, prop, value, _NPPES, snapshot, reliability="A")
        for taxonomy in islice(rows(match.get("taxonomies")), 20):
            evidence.statement(
                provider, "provider_taxonomy", taxonomy.get("desc"), _NPPES, snapshot
            )
        if person and params.include_cms:
            await _clinician_listings(evidence, provider, npi, params.max_cms_rows)
        return evidence.result


async def _clinician_listings(evidence: Evidence, provider: str, npi: str, limit: int) -> None:
    query = urlencode(
        {
            "conditions[0][property]": "npi",
            "conditions[0][value]": npi,
            "conditions[0][operator]": "=",
            "limit": limit,
        }
    )
    retrieved = await evidence.public_json(f"{_CMS_DATASET}?{query}", _CMS)
    if retrieved is None:
        return
    body, snapshot = retrieved
    for row in islice(rows(obj(body).get("results")), limit):
        if text(row.get("npi")) != npi:
            continue
        specialty = evidence.statement(
            provider, "cms_primary_specialty", row.get("pri_spec"), _CMS, snapshot
        )
        group_id, name = text(row.get("org_pac_id")), text(row.get("facility_name"))
        if not re.fullmatch(r"[0-9]{10}", group_id) or not name:
            continue
        group = evidence.candidate("Organization", name, "cms_org_pac_id", group_id, country="US")
        group_name = evidence.statement(group, "cms_group_name", name, _CMS, snapshot)
        affiliation = evidence.statement(provider, "cms_group_pac_id", group_id, _CMS, snapshot)
        evidence.link(
            provider,
            group,
            "listed_with_cms_group",
            [group_name, affiliation, specialty],
            status="verified",
            confidence=85,
        )


PLUGINS = [HealthcareNpiCmsTransform()]
