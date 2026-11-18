"""Evolutyz Brain - Knowledge management (sources, documents, ingestion jobs).

The document-processing pipeline itself lives in ``app.brain.ingestion``.
"""
from app.brain.knowledge.service import KnowledgeService

__all__ = ["KnowledgeService"]
