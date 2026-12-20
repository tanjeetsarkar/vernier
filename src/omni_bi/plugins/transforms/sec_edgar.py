"""Exact CIK lookup: current submissions and optional recent US-GAAP USD facts."""

from __future__ import annotations

import re
from itertools import islice
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from omni_bi.investigation_models import CanonicalEntity, EntitySchema, RawSnapshot, TransformResult
from omni_bi.plugins.protocols import PluginContext
from omni_bi.plugins.transforms._evidence import Evidence, StrictInput, obj, rows, text

if TYPE_CHECKING:
    from omni_bi.config import Settings

_SUBMISSIONS = "SEC EDGAR Submissions"
_FACTS = "SEC EDGAR Company Facts"
_CIK = r"[0-9]{1,10}"
_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_FILENAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}")
_CONTACT = re.compile(r"\b[^<>\s@]+@[^<>\s@]+\.[^<>\s@]+\b")


class SecEdgarInput(StrictInput):
    cik: str | None = Field(default=None, pattern=rf"^{_CIK}$", description="SEC Central Index Key")
    max_filings: int = Field(default=5, ge=0, le=20)
    include_company_facts: bool = Field(
        default=False, description="Look up recent Assets, Revenues and NetIncomeLoss in USD"
    )


def _cik(value: object) -> str | None:
    raw = text(value)
    return raw.zfill(10) if re.fullmatch(_CIK, raw) and int(raw) != 0 else None


class SecEdgarTransform:
    name = "sec_edgar"
    description = "Look up public SEC EDGAR company submissions and selected XBRL facts by CIK."
    input_schemas: tuple[EntitySchema, ...] = ("Organization",)
    cache_ttl_seconds = 86_400
    version = "1"
    uses_web = True
    InputSchema: type[BaseModel] = SecEdgarInput

    def availability(self, settings: Settings) -> str | None:
        if not _CONTACT.search(settings.omni_contact_user_agent):
            return (
                "Set OMNI_CONTACT_USER_AGENT with an organization name and contact email for SEC."
            )
        return None

    async def run(
        self, ctx: PluginContext, entity: CanonicalEntity, params: SecEdgarInput
    ) -> TransformResult:
        evidence = Evidence(ctx)
        if not evidence.web_allowed():
            return evidence.result
        if reason := self.availability(ctx.settings):
            evidence.note(reason)
            return evidence.result
        known_cik = _cik(entity.identifiers.get("cik"))
        cik = _cik(params.cik) if params.cik is not None else known_cik
        if not cik or (known_cik is not None and cik != known_cik):
            evidence.note("Provide a valid CIK matching the selected entity's CIK, if known.")
            return evidence.result

        # Checked acquisition supplies the configured contact user agent and shared SEC rate limit.
        retrieved = await evidence.public_json(
            f"https://data.sec.gov/submissions/CIK{cik}.json", _SUBMISSIONS
        )
        if retrieved is None:
            return evidence.result
        body, snapshot = retrieved
        company = obj(body)
        name = text(company.get("name"))
        if _cik(company.get("cik")) != cik or not name:
            evidence.note("SEC EDGAR Submissions did not identify the requested CIK.")
            return evidence.result
        company_id = (
            entity.id if cik == known_cik else evidence.candidate("Organization", name, "cik", cik)
        )
        for prop, value in (
            ("cik", cik),
            ("legal_name", name),
            ("sic", company.get("sic")),
            ("sic_description", company.get("sicDescription")),
        ):
            evidence.statement(company_id, prop, value, _SUBMISSIONS, snapshot, reliability="A")
        _filings(evidence, company_id, cik, company, snapshot, params.max_filings)

        if params.include_company_facts:
            retrieved = await evidence.public_json(
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", _FACTS
            )
            if retrieved is not None:
                facts, snapshot = retrieved
                if _cik(obj(facts).get("cik")) == cik:
                    _company_facts(evidence, company_id, obj(facts), snapshot)
                else:
                    evidence.note("SEC EDGAR Company Facts did not identify the requested CIK.")
        return evidence.result


def _filings(
    evidence: Evidence,
    company_id: str,
    cik: str,
    company: object,
    snapshot: RawSnapshot,
    limit: int,
) -> None:
    recent = obj(obj(obj(company).get("filings")).get("recent"))
    columns: list[list[object]] = []
    for key in ("accessionNumber", "form", "filingDate", "primaryDocument"):
        column = recent.get(key)
        if not isinstance(column, list):
            return
        columns.append(column)
    for accession, form, date, filename in islice(zip(*columns, strict=False), limit):
        if not isinstance(accession, str) or not _ACCESSION.fullmatch(accession):
            continue
        label = " ".join(filter(None, (text(form, 30), text(date, 30), f"({accession})")))
        filing = evidence.candidate("Document", label, "sec_accession", accession)
        claims = [
            evidence.statement(filing, prop, value, _SUBMISSIONS, snapshot, reliability="A")
            for prop, value in (
                ("sec_accession", accession),
                ("filing_form", form),
                ("filing_date", date),
            )
        ]
        if isinstance(filename, str) and _FILENAME.fullmatch(filename):
            accession_path = accession.replace("-", "")
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession_path}/{filename}"
            claims.append(evidence.statement(filing, "public_url", url, _SUBMISSIONS, snapshot))
        evidence.link(company_id, filing, "filed", claims, status="verified", confidence=95)


def _company_facts(
    evidence: Evidence, company_id: str, payload: object, snapshot: RawSnapshot
) -> None:
    gaap = obj(obj(obj(payload).get("facts")).get("us-gaap"))
    for metric in ("Assets", "Revenues", "NetIncomeLoss"):
        usd = obj(obj(gaap.get(metric)).get("units")).get("USD")
        published = [
            fact
            for fact in rows(usd)
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text(fact.get("filed")))
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text(fact.get("end")))
            and type(fact.get("val")) in (int, float)
        ]
        if not published:
            continue
        latest = max(
            published,
            key=lambda fact: (
                text(fact.get("filed")),
                text(fact.get("end")),
                text(fact.get("start")),
            ),
        )
        period = f"{latest['start']} to " if text(latest.get("start")) else "as of "
        evidence.statement(
            company_id,
            f"us_gaap_{metric}",
            f"{latest['val']} USD ({period}{latest['end']}; filed {latest['filed']})",
            _FACTS,
            snapshot,
        )


PLUGINS = [SecEdgarTransform()]
