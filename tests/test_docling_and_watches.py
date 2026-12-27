"""Milestone 5.2 tests: `docling_parser` (+ pypdf/DOCX fallback) and `/v1/watches` + worker task."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
from pypdf import PdfWriter

from omni_bi.config import Settings
from omni_bi.harness.llm import MockLLMClient
from omni_bi.models import SemanticEntry, utcnow
from omni_bi.plugins.ingestors.docling_parser import DoclingParserIngestor, DoclingParserInput
from omni_bi.services import build_services
from omni_bi.worker.queue import SQLiteJobQueue
from omni_bi.worker.tasks import build_pipeline_tasks


def _make_docx_bytes(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
            ),
        )
    return buf.getvalue()


async def test_docling_parser_uses_docling_when_configured_and_lands_bronze(tmp_path: Path) -> None:
    sample = tmp_path / "memo.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with sample.open("wb") as fh:
        writer.write(fh)

    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"document": {"md_content": "# Parsed Table\n\n| A | B |\n|---|---|\n| 1 | 2 |"}})

    settings = Settings(
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        docling_url="http://docling:5001",
    )
    services = await build_services(settings, llm=MockLLMClient())
    try:
        ingestor = DoclingParserIngestor(transport=httpx.MockTransport(handler))
        res = await ingestor.ingest(
            services.context(), DoclingParserInput(path=str(sample), original_filename="memo.pdf")
        )
        assert seen_urls == ["http://docling:5001/v1/convert/file"]
        assert len(res.documents) == 1
        doc = res.documents[0]
        assert doc.metadata["parser"] == "docling"
        assert services.blobs.exists(doc.metadata["blob_hash"])
        assert "Parsed Table" in doc.content_md
    finally:
        await services.close()


async def test_docling_parser_docx_xml_fallback_without_docling_url(tmp_path: Path) -> None:
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(_make_docx_bytes("Quarterly capacity rose by 18 percent."))

    settings = Settings(
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
        docling_url=None,
    )
    services = await build_services(settings, llm=MockLLMClient())
    try:
        ingestor = DoclingParserIngestor()
        res = await ingestor.ingest(
            services.context(),
            DoclingParserInput(path=str(docx_path), original_filename="brief.docx"),
        )
        assert len(res.documents) == 1
        assert res.documents[0].metadata["parser"] == "docx_xml"
        assert "Quarterly capacity rose" in res.documents[0].content_md
    finally:
        await services.close()


async def test_watches_crud_and_worker_eval_and_pipeline_trigger(tmp_path: Path) -> None:
    from omni_bi.api.app import create_app

    csv_file = Path(__file__).parent / "fixtures" / "sample_sales.csv"
    settings = Settings(
        omni_data_dir=tmp_path / "data",
        store_backend="sqlite",
        blob_backend="local",
        bus_backend="memory",
        llm_provider="mock",
    )
    services = await build_services(settings, llm=MockLLMClient())
    app = create_app(settings, services=services)
    try:
        ingested = await services.ingest("local_dataset", {"path": str(csv_file)})
        ds = ingested.datasets[0]
        entry = SemanticEntry(
            id="sem_watch_rev",
            project_id="prj_default",
            kind="endorsed_query",
            name="total_rev",
            description="Total revenue",
            dataset_name=ds.name,
            sql_expression=f'SELECT SUM(revenue) AS rev FROM "{ds.name}"',
            endorsed=True,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        await services.store.add_semantic_entry(entry)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            app.state.services = services
            bad = await client.post(
                "/v1/watches",
                json={"name": "Bad", "semantic_entry_id": entry.id, "cron_expr": "not a cron"},
            )
            assert bad.status_code == 422

            created = await client.post(
                "/v1/watches",
                json={
                    "name": "Revenue Monitor",
                    "semantic_entry_id": entry.id,
                    "source_id": ds.id,
                    "cron_expr": "0 */6 * * *",
                },
            )
            assert created.status_code == 201
            watch_id = created.json()["watch_id"]

            listed = await client.get("/v1/watches")
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            triggered = await client.post(f"/v1/watches/{watch_id}/run")
            assert triggered.status_code == 202

            # Execute queued watch_eval job via task registry.
            queue = SQLiteJobQueue(settings.sqlite_path)
            try:
                job = await queue.claim_next("test-worker")
                assert job is not None and job.task_type == "watch_eval"
                registry = build_pipeline_tasks(settings, services_factory=lambda: _async_val(services))
                handler = registry.get("watch_eval")
                assert handler is not None
                result = await handler(job)
                assert result is not None and result["ok"] is True
                await queue.complete(job.id, result)
            finally:
                await queue.close()

            refreshed = (await client.get("/v1/watches")).json()[0]
            assert refreshed["last_status"] == "ok"
            assert refreshed["last_result"]["row_count"] == 1

            deleted = await client.delete(f"/v1/watches/{watch_id}")
            assert deleted.status_code == 204
    finally:
        await services.close()


async def _async_val(v):
    return v
