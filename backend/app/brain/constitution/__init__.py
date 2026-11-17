"""Evolutyz Brain - Brand Constitution Module.

Responsible for holding, versioning, and enforcing core brand identity, tone guidelines,
perspective rules, and editorial boundaries across all marketing agents.

Public entry point for agents: ``from app.brain.constitution import brand`` then
``await brand.get_rules("corporate")``.
"""
from app.brain.constitution.interface import BrandInterface, brand
from app.brain.constitution.service import ConstitutionService

__all__ = ["brand", "BrandInterface", "ConstitutionService"]
