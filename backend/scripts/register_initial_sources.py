"""Register the project owner's initial PUBLIC sources (idempotent). Nothing is approved or crawled.

Run from the backend directory:   python scripts/register_initial_sources.py

Sources are created PENDING. A knowledge reviewer must approve each one (separation of duties applies)
before it can be crawled. LinkedIn is registered as APPROVED_ACCESS_ONLY: it is never fetched automatically.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select  # noqa: E402

from app.brain.knowledge.service import KnowledgeService  # noqa: E402
from app.core.auth import Principal, Role  # noqa: E402
from app.database.session import AsyncSessionLocal  # noqa: E402
from app.models.knowledge import KnowledgeSource  # noqa: E402
from app.schemas.knowledge import SourceCreate  # noqa: E402

OWNER = Principal(user_id="initial-seed", roles=frozenset({Role.KNOWLEDGE_EDITOR}))

SOURCES = [
    {
        "title": "Evolutyz official website", "source_type": "COMPANY_WEBSITE", "scope": "corporate",
        "source_url": "https://www.evolutyz.com/", "access_classification": "PUBLIC", "trust_class": "OFFICIAL_COMPANY",
        "crawl_config": {
            "seed_urls": [
                "https://www.evolutyz.com/", "https://www.evolutyz.com/our-story/", "https://www.evolutyz.com/our-work",
                "https://www.evolutyz.com/services/data-ai-engineering",
            ],
            "max_depth": 2, "max_pages": 50,
        },
    },
    {
        "title": "Evolutyz official blog", "source_type": "BLOG", "scope": "corporate",
        "source_url": "https://blogs.evolutyz.com/", "access_classification": "PUBLIC", "trust_class": "OFFICIAL_COMPANY",
        "crawl_config": {"max_depth": 2, "max_pages": 100},
    },
    {   # approved-access-only: registered for provenance, NEVER fetched or scraped automatically
        "title": "Evolutyz LinkedIn company page", "source_type": "SOCIAL_CONTENT", "scope": "corporate",
        "source_url": "https://www.linkedin.com/company/evolutyz-corp/", "access_classification": "PUBLIC",
        "trust_class": "APPROVED_SOCIAL",
    },
]


async def main() -> None:
    async with AsyncSessionLocal() as session:
        svc = KnowledgeService(session)
        for spec in SOURCES:
            existing = (await session.execute(select(KnowledgeSource).where(
                KnowledgeSource.source_url == spec["source_url"], KnowledgeSource.scope_key == spec["scope"]))).scalar_one_or_none()
            if existing:
                print(f"exists   {existing.id}  {spec['source_url']}")
                continue
            src = await svc.create_source(SourceCreate(**spec), OWNER)
            print(f"created  {src.id}  {src.source_type:<16} policy={src.crawl_policy:<20} approval={src.approval_status}  {src.source_url}")


if __name__ == "__main__":
    asyncio.run(main())
