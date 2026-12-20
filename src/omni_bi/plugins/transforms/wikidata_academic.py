"""Exact item/profile and publication lookups; not name search or authorship inference."""

from __future__ import annotations

import re

import httpx
from pydantic import BaseModel, Field, SecretStr

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, RawSnapshot, TransformResult
from omni_bi.net.egress import EgressError
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput, obj, rows, text

_WIKIDATA = "Wikidata REST"
_OPENALEX = "OpenAlex"
_PUBMED = "PubMed E-utilities"
_QID = r"Q[1-9][0-9]{0,14}"
_OPENALEX_ID = r"[AIW][1-9][0-9]{0,14}"
_PMID = r"[1-9][0-9]{0,9}"
_DOI = re.compile(r"10\.[0-9]{4,9}/\S+")


class WikidataAcademicInput(StrictInput):
    wikidata_id: str | None = Field(default=None, pattern=rf"^{_QID}$")
    openalex_id: str | None = Field(
        default=None,
        pattern=rf"^{_OPENALEX_ID}$",
        description="Author A…, institution I…, or work W…",
    )
    pmid: str | None = Field(default=None, pattern=rf"^{_PMID}$")


def _identity(value: object, pattern: str, *, prefix: str = "") -> str | None:
    normalized = text(value).removeprefix(prefix)
    return normalized if re.fullmatch(pattern, normalized) else None


class WikidataAcademicTransform:
    name = "wikidata_academic"
    description = "Find exact public Wikidata, OpenAlex and PubMed records by identifier."
    input_schemas: tuple[EntitySchema, ...] = ("Person", "Organization", "Facility")
    cache_ttl_seconds = 86_400
    version = "1"
    uses_web = True
    InputSchema: type[BaseModel] = WikidataAcademicInput

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: WikidataAcademicInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        if not evidence.web_allowed():
            return evidence.result
        known_qid = _identity(
            entity.identifiers.get("wikidata_id"), _QID, prefix="https://www.wikidata.org/entity/"
        )
        known_alex = _identity(
            entity.identifiers.get("openalex_id"), _OPENALEX_ID, prefix="https://openalex.org/"
        )
        known_pmid = _identity(entity.identifiers.get("pmid"), _PMID)
        qid, alex, pmid = (
            params.wikidata_id or known_qid,
            params.openalex_id or known_alex,
            params.pmid or known_pmid,
        )
        if not any((qid, alex, pmid)):
            evidence.note("Provide an exact Wikidata item, OpenAlex ID, or PubMed ID.")
        if qid:
            if known_qid and qid != known_qid:
                evidence.note("The requested Wikidata ID does not match the selected entity.")
            else:
                await _wikidata(evidence, entity, qid, known_qid)
        if alex:
            expected = "A" if entity.schema_type == "Person" else "I"
            if alex[0] not in {expected, "W"}:
                evidence.note("The OpenAlex profile type does not match the selected entity.")
            elif alex[0] != "W" and known_alex and alex != known_alex:
                evidence.note("The requested OpenAlex profile does not match the selected entity.")
            else:
                await _openalex(evidence, entity, alex, known_alex)
        if pmid:
            await _pubmed(evidence, pmid)
        return evidence.result


async def _wikidata(
    evidence: Evidence, entity: CanonicalEntity, qid: str, known: str | None
) -> None:
    retrieved = await evidence.public_json(
        f"https://www.wikidata.org/w/rest.php/wikibase/v1/entities/items/{qid}", _WIKIDATA
    )
    if retrieved is None:
        return
    body, raw = retrieved
    data = obj(body)
    if data.get("id") != qid:
        evidence.note("Wikidata did not identify the requested item.")
        return
    name = text(obj(data.get("labels")).get("en"))
    target = (
        entity.id
        if qid == known
        else evidence.candidate(entity.schema_type, name, "wikidata_id", qid)
    )
    for prop, value in (
        ("wikidata_id", qid),
        ("wikidata_label", name),
        ("wikidata_description", obj(data.get("descriptions")).get("en")),
    ):
        evidence.statement(target, prop, value, _WIKIDATA, raw, reliability="C", confidence=70)


async def _keyed_json(
    evidence: Evidence, url: httpx.URL, source: str, key: SecretStr
) -> tuple[object, RawSnapshot] | None:
    # Both providers document api_key as a query parameter. Keep it out of provenance.
    private_url = str(url.copy_merge_params({"api_key": key.get_secret_value()}))
    try:
        fetched = await evidence.ctx.acquisition.provider_request(
            private_url, headers={"accept": "application/json"}
        )
    except EgressError as exc:
        evidence.mark_failure(exc)
        evidence.note(f"{source} could not be acquired with the configured provider key.")
        return None
    return await evidence.decode_json(fetched, source, public_url=str(url))


async def _openalex(
    evidence: Evidence, entity: CanonicalEntity, identifier: str, known: str | None
) -> None:
    key = evidence.ctx.settings.openalex_api_key
    if key is None or not key.get_secret_value().strip():
        evidence.note("Set OPENALEX_API_KEY to enable OpenAlex lookups.")
        return
    resource = {"A": "authors", "I": "institutions", "W": "works"}[identifier[0]]
    fields = {
        "authors": "id,display_name,orcid",
        "institutions": "id,display_name,country_code,ror",
        "works": "id,display_name,doi,publication_date",
    }[resource]
    url = httpx.URL(f"https://api.openalex.org/{resource}/{identifier}", params={"select": fields})
    retrieved = await _keyed_json(evidence, url, _OPENALEX, key)
    if retrieved is None:
        return
    body, raw = retrieved
    data = obj(body)
    if _identity(data.get("id"), _OPENALEX_ID, prefix="https://openalex.org/") != identifier:
        evidence.note("OpenAlex did not identify the requested record.")
        return
    name = text(data.get("display_name"))
    if resource == "works":
        target = _publication(
            evidence,
            "openalex_id",
            identifier,
            name,
            data.get("doi"),
            data.get("publication_date"),
            _OPENALEX,
            raw,
        )
    else:
        country = text(data.get("country_code"))
        target = (
            entity.id
            if identifier == known
            else evidence.candidate(
                entity.schema_type,
                name,
                "openalex_id",
                identifier,
                country=country if re.fullmatch(r"[A-Z]{2}", country) else None,
            )
        )
        for prop, value in (
            ("openalex_display_name", name),
            ("orcid", data.get("orcid")),
            ("ror", data.get("ror")),
            ("country_code", country),
        ):
            evidence.statement(target, prop, value, _OPENALEX, raw)
    evidence.statement(target, "openalex_id", identifier, _OPENALEX, raw)


async def _pubmed(evidence: Evidence, pmid: str) -> None:
    key = evidence.ctx.settings.ncbi_api_key
    if key is None or not key.get_secret_value().strip():
        evidence.note("Set NCBI_API_KEY to enable PubMed lookups.")
        return
    url = httpx.URL(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        params={"db": "pubmed", "id": pmid, "retmode": "json", "tool": "vernier"},
    )
    retrieved = await _keyed_json(evidence, url, _PUBMED, key)
    if retrieved is None:
        return
    body, raw = retrieved
    record = obj(obj(obj(body).get("result")).get(pmid))
    if text(record.get("uid")) != pmid:
        evidence.note("PubMed did not identify the requested article.")
        return
    doi = next(
        (
            entry.get("value")
            for entry in rows(record.get("articleids"))
            if entry.get("idtype") == "doi"
        ),
        None,
    )
    target = _publication(
        evidence, "pmid", pmid, text(record.get("title")), doi, record.get("pubdate"), _PUBMED, raw
    )
    evidence.statement(target, "pmid", pmid, _PUBMED, raw)


def _publication(
    evidence: Evidence,
    identifier: str,
    value: str,
    title: str,
    raw_doi: object,
    date: object,
    source: str,
    raw: RawSnapshot,
) -> str:
    doi = text(raw_doi).lower().removeprefix("https://doi.org/")
    use_doi = len(doi) <= 250 and _DOI.fullmatch(doi) is not None
    target = evidence.candidate(
        "Document", title, "doi" if use_doi else identifier, doi if use_doi else value
    )
    for prop, item in (
        ("publication_title", title),
        ("publication_date", date),
        ("doi", doi if use_doi else None),
    ):
        evidence.statement(target, prop, item, source, raw)
    return target


PLUGINS = [WikidataAcademicTransform()]
