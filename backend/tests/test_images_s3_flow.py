"""The whole image life cycle on the S3 backend (mocked bucket): generate in a job, authenticated retrieval, regenerate, remove,
HTML / Markdown / ZIP exports, and storage outages. No network, no credentials, no paid call."""
import io
import zipfile

import pytest
from httpx import AsyncClient

from app.blog.jobs.runner import get_job_runner
from app.brain.ingestion.s3_storage import S3FileStorage
from app.core.config import settings
from tests.test_blog_agent import BLOG, JUDGE, REQUEST, WRITER, approved_constitution, good_doc, use_llm  # noqa: F401
from tests.test_blog_jobs import PromptImages
from tests.test_blog_workflow import PNG, use_images  # noqa: F401
from tests.test_quota import SmartLLM
from tests.test_s3_storage import FakeS3


@pytest.fixture
def bucket(monkeypatch):
    fake = FakeS3()
    storage = S3FileStorage("evz-bucket", fake, prefix="prod")
    import app.brain.ingestion.s3_storage as module
    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_BACKEND", "s3")
    monkeypatch.setattr(settings, "S3_SECRET_KEY", "super-secret-bucket-credential")
    monkeypatch.setattr(module, "get_s3_storage", lambda: storage)
    return fake


async def make_article(client, use_llm, use_images, mode="FULL"):
    await approved_constitution(client)
    good_doc()
    use_llm(SmartLLM())
    use_images(PromptImages())
    jid = (await client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": mode}, headers=WRITER)).json()["id"]
    await get_job_runner().wait_idle()
    job = (await client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()
    assert job["status"] == "SUCCEEDED", job
    return job["draft_id"]


async def test_job_images_are_stored_in_the_bucket_and_served_only_to_authenticated_users(async_client: AsyncClient, use_llm, use_images, bucket):
    did = await make_article(async_client, use_llm, use_images)
    keys = sorted(k for (_, k) in bucket.objects)
    assert len(keys) == 3 and all(k.startswith(f"prod/blog-images/{did}/") for k in keys)
    ok = await async_client.get(f"{BLOG}/drafts/{did}/images/0", headers=JUDGE)
    assert ok.status_code == 200 and ok.content == PNG and ok.headers["content-type"] == "image/png"
    assert ok.headers["x-content-type-options"] == "nosniff" and "private" in ok.headers["cache-control"]
    assert (await async_client.get(f"{BLOG}/drafts/{did}/images/0")).status_code == 401                    # no identity, no image
    draft = (await async_client.get(f"{BLOG}/drafts/{did}", headers=WRITER)).text
    assert "evz-bucket" not in draft and "s3://" not in draft and "amazonaws" not in draft                  # no bucket address in API output
    assert settings.S3_SECRET_KEY not in draft and settings.S3_SECRET_KEY not in ok.text                  # no credential in any API output


async def test_exports_are_portable_and_contain_the_images(async_client: AsyncClient, use_llm, use_images, bucket):
    did = await make_article(async_client, use_llm, use_images)
    z = await async_client.get(f"{BLOG}/drafts/{did}/export?format=zip", headers=WRITER)
    names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
    assert z.status_code == 200 and sum(n.startswith("images/") for n in names) == 3 and "article.md" in names and "article.html" in names
    html = (await async_client.get(f"{BLOG}/drafts/{did}/export?format=html", headers=WRITER)).text
    assert html.count("data:image/png;base64,") == 3 and "http://" not in html.split("<article>")[1].split("</article>")[0]    # self-contained
    md = await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=WRITER)
    assert md.headers["x-export-images"] == "3" and md.headers["x-export-warnings"] == "0"


async def test_regeneration_and_removal_work_on_the_bucket(async_client: AsyncClient, use_llm, use_images, bucket):
    did = await make_article(async_client, use_llm, use_images)
    before = {k for (_, k) in bucket.objects}
    imgs = use_images(PromptImages())
    r = await async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={"prompt": "a different hero concept"}, headers=WRITER)
    assert r.status_code == 200 and r.json()["image_suggestions"][0]["state"] == "ready"
    after = {k for (_, k) in bucket.objects}
    assert len(after - before) == 1 and before <= after                                                    # a NEW object; the old one is kept for audit
    new_key = r.json()["image_suggestions"][0]["asset"]["key"]
    assert f"prod/{new_key}" in after and len(imgs.prompts) == 1
    rm = await async_client.delete(f"{BLOG}/drafts/{did}/images/0?mode=asset", headers=WRITER)
    assert rm.status_code == 200 and rm.json()["image_suggestions"][0].get("asset") is None
    assert (await async_client.get(f"{BLOG}/drafts/{did}/images/0", headers=WRITER)).status_code == 404
    rm = await async_client.delete(f"{BLOG}/drafts/{did}/images/1?mode=slot", headers=WRITER)
    assert rm.status_code == 200 and len(rm.json()["image_suggestions"]) == 2
    assert after <= {k for (_, k) in bucket.objects}                                                       # nothing was deleted from the bucket


async def test_a_storage_outage_is_reported_never_silent(async_client: AsyncClient, use_llm, use_images, bucket):
    did = await make_article(async_client, use_llm, use_images)
    bucket.fail_with = "ServiceUnavailable"
    r = await async_client.get(f"{BLOG}/drafts/{did}/images/0", headers=WRITER)
    assert r.status_code == 404 and "missing" in r.json()["error"].lower()
    md = await async_client.get(f"{BLOG}/drafts/{did}/export?format=markdown", headers=WRITER)
    assert md.status_code == 200 and md.headers["x-export-images"] == "0" and int(md.headers["x-export-warnings"]) >= 1
    assert "EXPORT WARNING" in md.text                                                                     # the export says so itself
    bucket.fail_with = None
    assert (await async_client.get(f"{BLOG}/drafts/{did}/images/0", headers=WRITER)).status_code == 200


async def test_an_image_the_bucket_refuses_to_store_is_recorded_not_lost(async_client: AsyncClient, use_llm, use_images, bucket):
    await approved_constitution(async_client)
    good_doc()
    use_llm(SmartLLM())
    use_images(PromptImages())
    jid = (await async_client.post(f"{BLOG}/jobs", json={**REQUEST, "visual_mode": "TEXT_ONLY"}, headers=WRITER)).json()["id"]
    await get_job_runner().wait_idle()
    did = (await async_client.get(f"{BLOG}/jobs/{jid}", headers=WRITER)).json()["draft_id"]
    await async_client.post(f"{BLOG}/drafts/{did}/images", json={"prompt": "a manual concept", "role": "hero"}, headers=WRITER)
    bucket.fail_with = "AccessDenied"
    r = await async_client.post(f"{BLOG}/drafts/{did}/images/0/generate", json={}, headers=WRITER)
    assert r.status_code == 409 and "could not be stored" in r.json()["error"]
    d = (await async_client.get(f"{BLOG}/drafts/{did}", headers=WRITER)).json()
    assert d["image_suggestions"][0]["state"] == "failed" and d["image_suggestions"][0]["error_code"] == "IMAGE_STORE_FAILED"
