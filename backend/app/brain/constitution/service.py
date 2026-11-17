"""Brand Constitution service layer: lifecycle, versioning and retrieval.

Lifecycle:  DRAFT -> IN_REVIEW -> APPROVED (active) -> ARCHIVED (superseded)
            IN_REVIEW -> REJECTED
Approved/archived versions are immutable; any change is a new version (a new DRAFT, optionally
based on or restored from an earlier version).
"""
import uuid
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError, DomainValidationError, NoApprovedConstitutionError, NotFoundError,
    SeparationOfDutiesError,
)
from app.models.brand_constitution import (
    IMMUTABLE_STATUSES, BrandConstitution, BrandConstitutionEvent, ConstitutionStatus,
)
from app.schemas.brand import (
    BrandRules, BrandScope, BrandScopeType, ConstitutionCreate, ConstitutionRead,
    ConstitutionSummary, ConstitutionUpdate, NormalizedConstitution, SourceReference,
    ConstitutionEventRead,
)

S = ConstitutionStatus


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- validation
def validate_scope_consistency(scope: BrandScope, rules: BrandRules) -> None:
    """Keep product messaging out of corporate content (checked on every write)."""
    problems: List[str] = []
    if scope.scope_type == BrandScopeType.CORPORATE and rules.product_positioning:
        problems.append(
            "product_positioning is not allowed in the corporate scope; "
            "product messaging belongs in a product-scope constitution."
        )
    if scope.scope_type == BrandScopeType.PRODUCT:
        for entry in rules.product_positioning:
            if entry.product_key not in (None, scope.product_key):
                problems.append(
                    f"product_positioning entry '{entry.product_name}' targets product "
                    f"'{entry.product_key}', but this constitution is scoped to '{scope.product_key}'."
                )
    if problems:
        raise DomainValidationError("Rules violate brand scope isolation.", {"problems": problems})


def _check_unique_ref_ids(sources: Sequence[SourceReference]) -> None:
    seen, dupes = set(), set()
    for s in sources:
        (dupes if s.ref_id in seen else seen).add(s.ref_id)
    if dupes:
        raise DomainValidationError("Duplicate source reference ids.", {"ref_ids": sorted(dupes)})


def validate_for_submission(rules: BrandRules, sources: Sequence[SourceReference]) -> List[str]:
    """Return a list of problems that block submission for review (empty = ok)."""
    problems: List[str] = []
    ref_ids = {s.ref_id for s in sources}

    if not (rules.company_identity.brand_name or "").strip():
        problems.append("company_identity.brand_name is required.")
    if not sources:
        problems.append("At least one source reference (evidence) is required.")

    def check_refs(label: str, refs: Sequence[str]) -> None:
        missing = [r for r in refs if r not in ref_ids]
        if missing:
            problems.append(f"{label} cites unknown source reference(s): {', '.join(missing)}.")

    for i, claim in enumerate(rules.approved_claims):
        if not claim.evidence_refs:
            problems.append(f"approved_claims[{i}] must cite at least one source reference.")
        check_refs(f"approved_claims[{i}]", claim.evidence_refs)
    for i, svc in enumerate(rules.services):
        check_refs(f"services[{i}]", svc.evidence_refs)
    for i, prod in enumerate(rules.product_positioning):
        check_refs(f"product_positioning[{i}]", prod.evidence_refs)

    banned = {b.phrase.strip().lower() for b in rules.banned_phrases}
    for term in rules.preferred_terminology:
        if term.term.strip().lower() in banned:
            problems.append(f"'{term.term}' is both a preferred term and a banned phrase.")
    return problems


# --------------------------------------------------------------------------- mapping
def to_summary(c: BrandConstitution) -> ConstitutionSummary:
    return ConstitutionSummary(**_meta(c))


def to_read(c: BrandConstitution, events: Optional[Sequence[BrandConstitutionEvent]] = None) -> ConstitutionRead:
    return ConstitutionRead(
        **_meta(c),
        rules=BrandRules.model_validate(c.rules),
        source_references=[SourceReference.model_validate(s) for s in c.source_references],
        events=[ConstitutionEventRead.model_validate(e) for e in (events or [])],
    )


def to_normalized(c: BrandConstitution) -> NormalizedConstitution:
    return NormalizedConstitution(
        scope=c.scope_key,
        scope_type=c.scope_type,
        product_key=c.product_key,
        constitution_id=c.id,
        version=c.version_number,
        approval_status=c.status,
        rules=BrandRules.model_validate(c.rules),
        source_references=[SourceReference.model_validate(s) for s in c.source_references],
        effective_date=c.effective_at,
    )


def _meta(c: BrandConstitution) -> dict:
    return dict(
        id=c.id, scope=c.scope_key, scope_type=c.scope_type, product_key=c.product_key,
        version_number=c.version_number, status=c.status, is_active=c.is_active, title=c.title,
        change_summary=c.change_summary, author_id=c.author_id, reviewer_id=c.reviewer_id,
        review_comment=c.review_comment, submitted_at=c.submitted_at, reviewed_at=c.reviewed_at,
        approved_at=c.approved_at, effective_at=c.effective_at, based_on_id=c.based_on_id,
        restored_from_id=c.restored_from_id, created_at=c.created_at, updated_at=c.updated_at,
    )


# --------------------------------------------------------------------------- service
class ConstitutionService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # -- helpers
    async def _lock_scope(self, scope_key: str) -> None:
        """Serialise version allocation / activation per scope for the transaction."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"brand_constitution:{scope_key}"}
        )

    async def _next_version(self, scope_key: str) -> int:
        res = await self.session.execute(
            select(func.coalesce(func.max(BrandConstitution.version_number), 0)).where(
                BrandConstitution.scope_key == scope_key
            )
        )
        return int(res.scalar_one()) + 1

    async def _get(self, constitution_id: uuid.UUID, for_update: bool = False) -> BrandConstitution:
        stmt = select(BrandConstitution).where(BrandConstitution.id == constitution_id)
        if for_update:
            stmt = stmt.with_for_update()
        obj = (await self.session.execute(stmt)).scalar_one_or_none()
        if obj is None:
            raise NotFoundError("Constitution not found.", {"id": str(constitution_id)})
        return obj

    def _event(self, c: BrandConstitution, action: str, actor: str, from_status: Optional[str],
               comment: Optional[str] = None) -> None:
        self.session.add(
            BrandConstitutionEvent(
                constitution_id=c.id, action=action, actor_id=actor,
                from_status=from_status, to_status=c.status, comment=comment,
            )
        )

    @staticmethod
    def _require_status(c: BrandConstitution, allowed: Tuple[S, ...], action: str) -> None:
        if c.status in IMMUTABLE_STATUSES_VALUES and action == "update":
            raise ConflictError(
                "Approved constitutions are immutable. Create a new version instead.",
                {"id": str(c.id), "status": c.status, "hint": "POST /brand/constitutions with base_constitution_id"},
            )
        if c.status not in [s.value for s in allowed]:
            raise ConflictError(
                f"Cannot {action} a constitution in status {c.status}.",
                {"id": str(c.id), "status": c.status, "allowed_statuses": [s.value for s in allowed]},
            )

    @staticmethod
    def _require_not_author(c: BrandConstitution, reviewer: str, action: str) -> None:
        if reviewer == c.author_id:
            raise SeparationOfDutiesError(
                f"Separation of duties: the author cannot {action} their own constitution.",
                {"id": str(c.id), "author_id": c.author_id, "action": action},
            )

    async def _new_draft(
        self, scope: BrandScope, author: str, rules: BrandRules, sources: List[SourceReference],
        title: Optional[str], change_summary: Optional[str],
        based_on_id: Optional[uuid.UUID] = None, restored_from_id: Optional[uuid.UUID] = None,
        event_comment: Optional[str] = None, event_action: str = "CREATED",
    ) -> BrandConstitution:
        validate_scope_consistency(scope, rules)
        _check_unique_ref_ids(sources)
        await self._lock_scope(scope.key)
        c = BrandConstitution(
            scope_key=scope.key, scope_type=scope.scope_type.value, product_key=scope.product_key,
            version_number=await self._next_version(scope.key), status=S.DRAFT.value, is_active=False,
            title=title, change_summary=change_summary,
            rules=rules.model_dump(mode="json"),
            source_references=[s.model_dump(mode="json") for s in sources],
            author_id=author, based_on_id=based_on_id, restored_from_id=restored_from_id,
        )
        self.session.add(c)
        await self.session.flush()
        self._event(c, event_action, author, None, event_comment)
        await self.session.commit()
        await self.session.refresh(c)
        return c

    # -- 1. create
    async def create_draft(self, data: ConstitutionCreate, author: str) -> BrandConstitution:
        try:
            scope = BrandScope.parse(data.scope)
        except ValueError as exc:
            raise DomainValidationError(str(exc), {"scope": data.scope})

        rules, sources, based_on_id = data.rules, data.source_references, None
        if data.base_constitution_id:
            base = await self._get(data.base_constitution_id)
            if base.scope_key != scope.key:
                raise DomainValidationError(
                    "base_constitution_id belongs to a different brand scope.",
                    {"base_scope": base.scope_key, "requested_scope": scope.key},
                )
            based_on_id = base.id
            rules = rules if rules is not None else BrandRules.model_validate(base.rules)
            sources = sources if sources is not None else [SourceReference.model_validate(s) for s in base.source_references]
        return await self._new_draft(
            scope, author, rules or BrandRules(), sources or [], data.title, data.change_summary,
            based_on_id=based_on_id,
        )

    # -- 2. retrieve
    async def get(self, constitution_id: uuid.UUID) -> BrandConstitution:
        return await self._get(constitution_id)

    async def get_detail(self, constitution_id: uuid.UUID) -> ConstitutionRead:
        c = await self._get(constitution_id)
        events = (
            await self.session.execute(
                select(BrandConstitutionEvent)
                .where(BrandConstitutionEvent.constitution_id == c.id)
                .order_by(BrandConstitutionEvent.seq)
            )
        ).scalars().all()
        return to_read(c, events)

    async def list(
        self, scope: Optional[str] = None, status: Optional[S] = None, limit: int = 50, offset: int = 0
    ) -> List[BrandConstitution]:
        stmt = select(BrandConstitution)
        if scope:
            try:
                stmt = stmt.where(BrandConstitution.scope_key == BrandScope.parse(scope).key)
            except ValueError as exc:
                raise DomainValidationError(str(exc), {"scope": scope})
        if status:
            stmt = stmt.where(BrandConstitution.status == status.value)
        stmt = stmt.order_by(BrandConstitution.scope_key, BrandConstitution.version_number.desc())
        return list((await self.session.execute(stmt.limit(limit).offset(offset))).scalars().all())

    # -- 3. update draft
    async def update_draft(self, constitution_id: uuid.UUID, data: ConstitutionUpdate, actor: str) -> BrandConstitution:
        c = await self._get(constitution_id, for_update=True)
        self._require_status(c, (S.DRAFT,), "update")
        fields = data.model_fields_set
        scope = BrandScope.parse(c.scope_key)
        rules = data.rules if "rules" in fields and data.rules is not None else BrandRules.model_validate(c.rules)
        sources = (
            data.source_references if "source_references" in fields and data.source_references is not None
            else [SourceReference.model_validate(s) for s in c.source_references]
        )
        validate_scope_consistency(scope, rules)
        _check_unique_ref_ids(sources)

        new_rules = rules.model_dump(mode="json")
        new_sources = [x.model_dump(mode="json") for x in sources]
        changed: List[str] = []
        if "title" in fields and data.title != c.title:
            changed.append("title")
        if "change_summary" in fields and data.change_summary != c.change_summary:
            changed.append("change_summary")
        changed += [f"rules.{k}" for k in sorted(new_rules) if new_rules[k] != (c.rules or {}).get(k)]
        if new_sources != c.source_references:
            changed.append("source_references")
        if not changed:  # no-op edit: nothing modified, so nothing to audit
            return c

        if "title" in fields:
            c.title = data.title
        if "change_summary" in fields:
            c.change_summary = data.change_summary
        c.rules = new_rules
        c.source_references = new_sources
        # Field names only (never content) so the audit trail doesn't duplicate brand text.
        # Same session/transaction as the update: both commit together or neither does.
        self._event(c, "EDIT", actor, c.status, "Changed: " + ", ".join(changed))
        await self.session.commit()
        await self.session.refresh(c)
        return c

    # -- 4. submit
    async def submit(self, constitution_id: uuid.UUID, actor: str) -> BrandConstitution:
        c = await self._get(constitution_id, for_update=True)
        self._require_status(c, (S.DRAFT,), "submit")
        problems = validate_for_submission(
            BrandRules.model_validate(c.rules), [SourceReference.model_validate(s) for s in c.source_references]
        )
        if problems:
            raise DomainValidationError(
                "Constitution is incomplete and cannot be submitted for review.", {"problems": problems}
            )
        prev = c.status
        c.status, c.submitted_at = S.IN_REVIEW.value, _now()
        self._event(c, "SUBMITTED", actor, prev)
        await self.session.commit()
        await self.session.refresh(c)
        return c

    # -- 5. approve
    async def approve(self, constitution_id: uuid.UUID, reviewer: str, comment: Optional[str] = None) -> BrandConstitution:
        c = await self._get(constitution_id, for_update=True)
        self._require_status(c, (S.IN_REVIEW,), "approve")
        self._require_not_author(c, reviewer, "approve")
        await self._lock_scope(c.scope_key)
        now = _now()
        current = (
            await self.session.execute(
                select(BrandConstitution)
                .where(BrandConstitution.scope_key == c.scope_key, BrandConstitution.is_active.is_(True))
                .with_for_update()
            )
        ).scalar_one_or_none()
        if current is not None:  # supersede the previous active version first (one active per scope)
            current.is_active = False
            current.status = S.ARCHIVED.value
            self._event(current, "SUPERSEDED", reviewer, S.APPROVED.value, f"Superseded by version {c.version_number}")
            await self.session.flush()
        prev = c.status
        c.status, c.is_active = S.APPROVED.value, True
        c.reviewer_id, c.review_comment = reviewer, comment
        c.reviewed_at = c.approved_at = c.effective_at = now
        self._event(c, "APPROVED", reviewer, prev, comment)
        await self.session.commit()
        await self.session.refresh(c)
        return c

    # -- 6. reject
    async def reject(self, constitution_id: uuid.UUID, reviewer: str, comment: Optional[str]) -> BrandConstitution:
        if not (comment or "").strip():
            raise DomainValidationError("A comment is required when rejecting a constitution.")
        c = await self._get(constitution_id, for_update=True)
        self._require_status(c, (S.IN_REVIEW,), "reject")
        self._require_not_author(c, reviewer, "reject")
        prev = c.status
        c.status, c.reviewer_id, c.review_comment, c.reviewed_at = S.REJECTED.value, reviewer, comment, _now()
        self._event(c, "REJECTED", reviewer, prev, comment)
        await self.session.commit()
        await self.session.refresh(c)
        return c

    # -- 7 / 10. active approved constitution (scope-isolated, no fallback)
    async def get_active(self, scope: str) -> BrandConstitution:
        try:
            parsed = BrandScope.parse(scope)
        except ValueError as exc:
            raise DomainValidationError(str(exc), {"scope": scope})
        c = (
            await self.session.execute(
                select(BrandConstitution).where(
                    BrandConstitution.scope_key == parsed.key,
                    BrandConstitution.is_active.is_(True),
                    BrandConstitution.status == S.APPROVED.value,
                )
            )
        ).scalar_one_or_none()
        if c is None:
            raise NoApprovedConstitutionError(
                f"No approved Brand Constitution exists for scope '{parsed.key}'.",
                {"scope": parsed.key, "action": "Create, submit and approve a constitution for this scope."},
            )
        return c

    async def get_rules(self, scope: str) -> NormalizedConstitution:
        return to_normalized(await self.get_active(scope))

    # -- 8. history
    async def history(self, constitution_id: uuid.UUID) -> List[BrandConstitution]:
        c = await self._get(constitution_id)
        res = await self.session.execute(
            select(BrandConstitution)
            .where(BrandConstitution.scope_key == c.scope_key)
            .order_by(BrandConstitution.version_number.desc())
        )
        return list(res.scalars().all())

    # -- 9. restore
    async def restore(self, constitution_id: uuid.UUID, actor: str, change_summary: Optional[str] = None) -> BrandConstitution:
        src = await self._get(constitution_id)
        if src.approved_at is None:
            raise ConflictError(
                "Only versions that were previously approved can be restored.",
                {"id": str(src.id), "status": src.status},
            )
        if src.is_active:
            raise ConflictError("This version is already the active constitution.", {"id": str(src.id)})
        return await self._new_draft(
            BrandScope.parse(src.scope_key), actor,
            BrandRules.model_validate(src.rules),
            [SourceReference.model_validate(s) for s in src.source_references],
            src.title, change_summary or f"Restored from version {src.version_number}",
            based_on_id=src.id, restored_from_id=src.id,
            event_comment=f"Restored from version {src.version_number}", event_action="RESTORED",
        )


IMMUTABLE_STATUSES_VALUES = tuple(s.value for s in IMMUTABLE_STATUSES)
