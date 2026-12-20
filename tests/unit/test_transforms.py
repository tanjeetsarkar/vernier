"""The six starter transforms operate on offline HTTP fixtures and local image bytes."""

import hashlib
import json
import subprocess
from collections.abc import AsyncIterator, Callable
from io import BytesIO
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr, ValidationError

from omni_bi.config import Settings
from omni_bi.investigation_models import CanonicalEntity, EntitySchema, TransformResult
from omni_bi.models import Document, utcnow
from omni_bi.net.acquisition import AcquisitionPipeline
from omni_bi.net.egress import SafeFetcher
from omni_bi.net.politeness import PoliteHttp
from omni_bi.net.search import SearchResult
from omni_bi.plugins.protocols import PluginContext, Transform
from omni_bi.plugins.transforms import (
    healthcare_npi_cms,
    local_exiftool,
    rdap_ct,
    sec_edgar,
    web_pivot,
    wikidata_academic,
)
from omni_bi.store.base import MetadataStore
from omni_bi.store.blob_store import LocalBlobStore

Handler = Callable[[httpx.Request], httpx.Response]
Contact = "Vernier Tests test-contact@example.com"


@pytest.fixture
async def context(tmp_path: Path) -> AsyncIterator[Callable[[Handler], PluginContext]]:
    pipelines: list[AcquisitionPipeline] = []

    def create(handler: Handler) -> PluginContext:
        def send(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404) if request.url.path == "/robots.txt" else handler(request)

        fetcher = SafeFetcher(
            resolver=lambda _: ["93.184.216.34"], transport=httpx.MockTransport(send)
        )
        acquisition = AcquisitionPipeline(
            fetcher,
            tmp_path / "http.db",
            Contact,
            http=PoliteHttp(fetcher, Contact, interval=0),
            browser_enabled=True,
            renderer=AsyncMock(side_effect=AssertionError("unexpected browser fallback")),
        )
        pipelines.append(acquisition)
        store = AsyncMock(spec=MetadataStore)
        store.save_blocked_source.side_effect = lambda block: block
        return PluginContext(
            settings=Settings(
                _env_file=None,  # type: ignore[call-arg]
                omni_contact_user_agent=Contact,
                web_search_max_results=5,
            ),
            store=cast(MetadataStore, store),
            analytics=Mock(),
            blobs=LocalBlobStore(tmp_path / "blobs"),
            llm=Mock(),
            fetcher=fetcher,
            acquisition=acquisition,
            project_id="project_transforms",
            web_enabled=True,
        )

    yield create
    for pipeline in pipelines:
        await pipeline.close()


def entity(schema: EntitySchema, **identifiers: str) -> CanonicalEntity:
    now = utcnow()
    return CanonicalEntity(
        id="ent_seed",
        schema_type=schema,
        primary_name="Example subject",
        identifiers=identifiers,
        created_at=now,
        updated_at=now,
    )


def response(body: object) -> httpx.Response:
    return httpx.Response(200, json=body, headers={"cache-control": "no-store"})


def unexpected_http(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected HTTP request: {request.url.host}")


def check_provenance(ctx: PluginContext, result: TransformResult) -> None:
    captured = {snapshot.sha256 for snapshot in result.raw_snapshots}
    assert captured and result.statements
    for digest in captured:
        assert hashlib.sha256(ctx.blobs.path_for(digest).read_bytes()).hexdigest() == digest
    statements = {claim.id: claim for claim in result.statements}
    assert all(claim.snapshot_sha256 in captured for claim in statements.values())
    assert all(
        link.statement_ids and set(link.statement_ids) <= statements.keys() for link in result.links
    )


async def test_sec_exact_cik_filings_and_company_facts(
    context: Callable[[Handler], PluginContext],
) -> None:
    paths: list[str] = []

    def send(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "data.sec.gov"
        assert request.headers["user-agent"] == Contact
        paths.append(request.url.path)
        if request.url.path == "/submissions/CIK0000000123.json":
            return response(
                {
                    "cik": 123,
                    "name": "Example Corp",
                    "sic": "1000",
                    "filings": {
                        "recent": {
                            "accessionNumber": ["0000000123-25-000001", "0000000123-24-000001"],
                            "form": ["10-K", "10-K"],
                            "filingDate": ["2025-02-12", "2024-02-12"],
                            "primaryDocument": ["filing.htm", "older.htm"],
                        }
                    },
                }
            )
        assert request.url.path == "/api/xbrl/companyfacts/CIK0000000123.json"
        return response(
            {
                "cik": 123,
                "facts": {
                    "us-gaap": {
                        "Assets": {
                            "units": {
                                "USD": [
                                    {"val": 700, "end": "2024-12-31", "filed": "2025-02-12"},
                                    {"val": 500, "end": "2023-12-31", "filed": "2024-02-12"},
                                ]
                            }
                        }
                    }
                },
            }
        )

    ctx = context(send)
    plugin = sec_edgar.PLUGINS[0]
    selected = entity("Organization", cik="123")
    params = sec_edgar.SecEdgarInput(max_filings=1, include_company_facts=True)
    first = await plugin.run(ctx, selected, params)
    second = await plugin.run(ctx, selected, params)
    assert len(paths) == 4
    assert [item.id for item in first.entities] == [item.id for item in second.entities]
    assert [item.identifiers for item in first.entities] == [
        {"sec_accession": "0000000123-25-000001"}
    ]
    assert first.links[0].source_entity_id == selected.id
    assert any(
        item.prop == "us_gaap_Assets" and item.value.startswith("700 USD")
        for item in first.statements
    )
    check_provenance(ctx, first)


async def test_rdap_ct_exact_domain_fallback_is_never_used_for_a_block(
    context: Callable[[Handler], PluginContext],
) -> None:
    ct_status = 200

    def send(request: httpx.Request) -> httpx.Response:
        if request.url.host == "data.iana.org":
            assert request.url.path == "/rdap/dns.json"
            return response({"services": [[["com"], ["https://rdap.example.org/v1/"]]]})
        if request.url.host == "rdap.example.org":
            assert request.url.path == "/v1/domain/example.com"
            return response(
                {
                    "ldhName": "EXAMPLE.COM",
                    "status": ["active"],
                    "events": [
                        {"eventAction": "registration", "eventDate": "2000-01-01T00:00:00Z"}
                    ],
                }
            )
        assert request.url.host == "crt.sh"
        assert dict(request.url.params) == {"q": "example.com", "output": "json"}
        if ct_status == 503:
            return httpx.Response(503)
        if ct_status == 403:
            return httpx.Response(403, text="challenge", headers={"cf-mitigated": "challenge"})
        return response(
            [
                {"id": 1, "name_value": "*.example.com\nmail.example.com"},
                {
                    "id": 2,
                    "name_value": "Example.com\nother.example.com",
                    "issuer_name": "Public CA",
                },
            ]
        )

    ctx = context(send)
    plugin = rdap_ct.RdapCtTransform()
    selected = entity("Organization", domain="Example.com.")
    result = await plugin.run(ctx, selected, rdap_ct.RdapCtInput())
    assert [item.identifiers for item in result.entities] == [
        {"domain": "example.com"},
        {"crtsh_id": "2"},
    ]
    assert {link.relation for link in result.links} == {"named_in_certificate"}
    assert not any("other.example.com" in item.value for item in result.statements)
    assert len(result.raw_snapshots) == 3
    check_provenance(ctx, result)

    ct_status = 503
    cached = await plugin.run(ctx, selected, rdap_ct.RdapCtInput())
    assert cached.links == result.links
    assert any("last public snapshot" in item["text"] for item in cached.ui_messages)
    ct_status = 403
    blocked = await plugin.run(ctx, selected, rdap_ct.RdapCtInput())
    assert not blocked.links and len(blocked.blocked_source_ids) == 1
    assert {snapshot.status for snapshot in blocked.raw_snapshots} == {200, 403}


async def test_npi_registry_and_cms_are_exact_professional_evidence(
    context: Callable[[Handler], PluginContext],
) -> None:
    npi = "1234567893"
    calls: list[str] = []

    def send(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "npiregistry.cms.hhs.gov":
            assert request.url.params["number"] == npi and request.url.params["version"] == "2.1"
            return response(
                {
                    "results": [
                        {
                            "number": npi,
                            "enumeration_type": "NPI-1",
                            "basic": {
                                "first_name": "Test",
                                "last_name": "Clinician",
                                "credential": "MD",
                            },
                            "addresses": [
                                {
                                    "address_purpose": "LOCATION",
                                    "city": "Boston",
                                    "state": "MA",
                                    "address_1": "Do not extract this street",
                                }
                            ],
                            "taxonomies": [{"desc": "Internal Medicine"}],
                        }
                    ]
                }
            )
        assert request.url.host == "data.cms.gov"
        assert request.url.params["conditions[0][value]"] == npi
        return response(
            {
                "results": [
                    {"npi": "1111111111", "pri_spec": "Not this provider"},
                    {
                        "npi": npi,
                        "pri_spec": "Internal Medicine",
                        "org_pac_id": "1234567890",
                        "facility_name": "Example Medical Group",
                    },
                ]
            }
        )

    ctx = context(send)
    plugin = healthcare_npi_cms.PLUGINS[0]
    selected = entity("Person", npi=npi)
    params = healthcare_npi_cms.HealthcareNpiCmsInput()
    bad = await plugin.run(ctx, entity("Person", npi="1234567894"), params)
    assert not calls and not bad.statements
    result = await plugin.run(ctx, selected, params)
    assert len(calls) == 2
    assert result.entities[0].identifiers == {"cms_org_pac_id": "1234567890"}
    assert result.links[0].source_entity_id == selected.id
    assert {claim.prop for claim in result.statements} >= {
        "professional_credential",
        "provider_taxonomy",
        "practice_city",
        "cms_primary_specialty",
    }
    assert not any(
        "street" in claim.value or "Not this provider" in claim.value for claim in result.statements
    )
    check_provenance(ctx, result)


async def test_academic_providers_share_publication_id_without_exposing_credentials(
    context: Callable[[Handler], PluginContext],
) -> None:
    def send(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.wikidata.org":
            assert request.url.path == "/w/rest.php/wikibase/v1/entities/items/Q42"
            assert not request.url.params
            return response({"id": "Q42", "labels": {"en": "Test Researcher"}})
        if request.url.host == "api.openalex.org":
            assert request.url.path == "/works/W20"
            assert request.url.params["api_key"] == "offline-openalex-key"
            return response(
                {
                    "id": "https://openalex.org/W20",
                    "display_name": "A paper",
                    "doi": "https://doi.org/10.1234/paper",
                }
            )
        assert request.url.host == "eutils.ncbi.nlm.nih.gov"
        assert request.url.params["api_key"] == "offline-ncbi-key"
        assert request.url.params["id"] == "30"
        return response(
            {
                "result": {
                    "30": {
                        "uid": "30",
                        "title": "A paper",
                        "articleids": [{"idtype": "doi", "value": "10.1234/paper"}],
                    }
                }
            }
        )

    ctx = context(send)
    ctx.settings.openalex_api_key = SecretStr("offline-openalex-key")
    ctx.settings.ncbi_api_key = SecretStr("offline-ncbi-key")
    plugin = wikidata_academic.PLUGINS[0]
    selected = entity("Person", wikidata_id="Q42")
    result = await plugin.run(
        ctx, selected, wikidata_academic.WikidataAcademicInput(openalex_id="W20", pmid="30")
    )
    assert [item.identifiers for item in result.entities] == [{"doi": "10.1234/paper"}]
    assert not result.links  # Publications are not proof of this person's authorship.
    assert {s.prop for s in result.statements} >= {"wikidata_label", "pmid", "openalex_id"}
    assert all("api_key" not in item.url for item in result.raw_snapshots)
    assert "offline-" not in result.model_dump_json()
    check_provenance(ctx, result)


async def test_academic_keyed_redirect_is_not_followed(
    context: Callable[[Handler], PluginContext],
) -> None:
    def send(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openalex.org"
        return httpx.Response(302, headers={"location": "https://other.example.org/"})

    ctx = context(send)
    ctx.settings.openalex_api_key = SecretStr("test-only")
    plugin = wikidata_academic.PLUGINS[0]
    result = await plugin.run(
        ctx, entity("Person"), wikidata_academic.WikidataAcademicInput(openalex_id="A12")
    )
    assert not result.raw_snapshots and result.ui_messages


async def test_exiftool_reads_only_the_scoped_image_copy(
    context: Callable[[Handler], PluginContext],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = context(unexpected_http)
    ctx.web_enabled = False
    buf = BytesIO()
    exif = Image.Exif()
    exif[272] = "Offline camera"
    Image.new("RGB", (3, 2)).save(buf, format="JPEG", exif=exif)
    digest = ctx.blobs.put_bytes(buf.getvalue())
    doc = Document(
        id="doc_image",
        source_uri="file:///do-not-use-this-path.jpg",
        source_plugin="test",
        title="Fixture",
        content_md="",
        content_hash=digest,
        ingested_at=utcnow(),
        metadata={"raw_blob": digest},
    )
    get_document = cast(AsyncMock, ctx.store.get_document)
    get_document.side_effect = lambda doc_id, project_id: (
        doc if (doc_id, project_id) == (doc.id, "project_transforms") else None
    )

    def run(
        args: list[str], *, input: bytes, **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        assert args[:7] == ["/mock/exiftool", "-config", "", "-a", "-G1", "-s", "-json"]
        assert args[-1] == "-" and kwargs == {"capture_output": True, "check": True, "timeout": 10}
        with Image.open(BytesIO(input)) as image:
            payload = [
                {
                    "ExifIFD:Model": image.getexif()[272],
                    "File:ImageWidth": image.width,
                    "GPS:GPSLatitude": 17,
                    "File:SourceFile": "/private/path",
                }
            ]
        return subprocess.CompletedProcess(args, 0, json.dumps(payload).encode())

    command = Mock(side_effect=run)
    monkeypatch.setattr(local_exiftool.shutil, "which", lambda _: "/mock/exiftool")
    monkeypatch.setattr(local_exiftool.subprocess, "run", command)
    plugin = local_exiftool.PLUGINS[0]
    selected = entity("Media").model_copy(update={"source_document_id": doc.id})
    params = local_exiftool.LocalExiftoolInput()
    result = await plugin.run(ctx, selected, params)
    get_document.assert_awaited_once_with(doc.id, project_id=ctx.project_id)
    assert {s.prop: s.value for s in result.statements} == {
        "camera_model": "Offline camera",
        "image_width": "3",
    }
    assert result.raw_snapshots[0].url == "document:doc_image"
    check_provenance(ctx, result)
    assert ctx.blobs.path_for(digest).read_bytes() == buf.getvalue()
    ctx.project_id = "different_project"
    denied = await plugin.run(ctx, selected, params)
    assert not denied.statements and not denied.raw_snapshots
    command.assert_called_once()


async def test_web_pivot_minimizes_and_records_blocks_without_citing_search_snippets(
    context: Callable[[Handler], PluginContext],
) -> None:
    requested: list[str] = []
    public = "https://news.example.org/report"
    paywall = "https://news.example.org/paywall-article"
    challenge = "https://news.example.org/challenge"

    def send(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if str(request.url) == public:
            return httpx.Response(200, text="Public registry publishes a report.")
        if str(request.url) == paywall:
            return httpx.Response(402, text="Do not cite this paywall.")
        assert str(request.url) == challenge
        return httpx.Response(
            403, text="Do not cite this challenge.", headers={"cf-mitigated": "challenge"}
        )

    ctx = context(send)
    ctx.private_terms = {"workspace_slug", "Confidential Program"}
    search = AsyncMock(
        return_value=[
            SearchResult(title="Report", url=public, snippet="Misleading snippet"),
            SearchResult(title="Paywall", url=paywall),
            SearchResult(title="Challenge", url=challenge),
            SearchResult(title="Private address", url="http://127.0.0.1/do-not-fetch"),
            SearchResult(title="Duplicate report", url=f"{public}#section"),
        ]
    )
    ctx.search = Mock(search=search)
    plugin = web_pivot.PLUGINS[0]
    params = web_pivot.WebPivotInput(
        query="public registry Confidential Program workspace_slug hidden@example.com https://example.org/private",
        max_results=5,
    )
    result = await plugin.run(ctx, entity("Organization"), params)
    search.assert_awaited_once_with("public registry", 5)
    assert requested == [public, paywall, challenge]
    assert len(result.blocked_source_ids) == 2
    save_block = cast(AsyncMock, ctx.store.save_blocked_source)
    blocks = [call.args[0] for call in save_block.await_args_list]
    assert {block.project_id for block in blocks} == {ctx.project_id}
    assert {block.reason for block in blocks} == {"challenge", "paywall"}
    assert [item.identifiers for item in result.entities] == [{"url": public}]
    assert [s.value for s in result.statements if s.prop == "page_excerpt"] == [
        "Public registry publishes a report."
    ]
    assert result.links[0].epistemic_status == "inferred"
    check_provenance(ctx, result)


def test_transform_inputs_reject_unknown_fields_and_type_coercion() -> None:
    with pytest.raises(ValidationError):
        rdap_ct.RdapCtInput.model_validate({"domain": "*.example.com"})
    with pytest.raises(ValidationError):
        local_exiftool.LocalExiftoolInput.model_validate({"path": "/untrusted.jpg"})
    with pytest.raises(ValidationError):
        web_pivot.WebPivotInput.model_validate({"query": "public registry", "max_results": "3"})


async def test_web_transforms_respect_opt_in(context: Callable[[Handler], PluginContext]) -> None:
    ctx = context(unexpected_http)
    ctx.web_enabled = False
    search = AsyncMock(side_effect=AssertionError("public search is disabled"))
    ctx.search = Mock(search=search)
    plugins: list[Transform] = [
        sec_edgar.PLUGINS[0],
        rdap_ct.PLUGINS[0],
        healthcare_npi_cms.PLUGINS[0],
        wikidata_academic.PLUGINS[0],
        web_pivot.PLUGINS[0],
    ]
    for plugin in plugins:
        assert isinstance(plugin, Transform)
        params = plugin.InputSchema.model_validate(
            {"query": "public registry"} if plugin.name == "web_pivot" else {}
        )
        result = await plugin.run(ctx, entity(plugin.input_schemas[0]), params)
        assert not result.raw_snapshots
        assert any("not enabled" in note["text"] for note in result.ui_messages)
