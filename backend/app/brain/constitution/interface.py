"""``brand.get_rules(scope)`` — the shared interface marketing agents use to read brand rules.

Returns only the active, explicitly approved constitution for the requested scope, or raises
``NoApprovedConstitutionError`` (structured via ``.to_dict()``). It never falls back to another
scope and never fabricates rules. The AI Harness Context Builder will consume this in a later
milestone.
"""
from typing import Optional, Union

from sqlalchemy.ext.asyncio import AsyncSession

from app.brain.constitution.service import ConstitutionService
from app.database.session import AsyncSessionLocal
from app.schemas.brand import BrandScope, NormalizedConstitution


class BrandInterface:
    async def get_rules(
        self, scope: Union[str, BrandScope], session: Optional[AsyncSession] = None
    ) -> NormalizedConstitution:
        scope_key = scope.key if isinstance(scope, BrandScope) else scope
        if session is not None:
            return await ConstitutionService(session).get_rules(scope_key)
        async with AsyncSessionLocal() as own_session:
            return await ConstitutionService(own_session).get_rules(scope_key)


brand = BrandInterface()
