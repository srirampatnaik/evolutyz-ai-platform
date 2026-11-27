"""Blog Writing Agent API. Drafts are created and reviewed here; there is deliberately NO publish endpoint."""
import uuid
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.blog_writer import BlogWriterAgent
from app.core.auth import Principal, Role, require_roles
from app.blog.export import to_html, to_markdown
from app.brain.ingestion.storage import StorageError, get_storage
from app.core.exceptions import ConflictError, NotFoundError, SeparationOfDutiesError
from app.database.session import get_async_db
from app.llm.client import LLMClient, get_llm_client
from app.llm.images import ImageClient, get_image_client, sniff_image
from app.models.blog import BlogDraft, DraftStatus
from app.schemas.blog import (
    BlogDraftCreate, BlogDraftEdit, BlogDraftRead, BlogDraftRegenerate, BlogDraftReview, BlogDraftSummary,
    ImageGenerateRequest,
)

router = APIRouter()

Editor = Depends(require_roles(Role.CONTENT_EDITOR))
Reviewer = Depends(require_roles(Role.CONTENT_REVIEWER))
AnyContentUser = Depends(require_roles(Role.CONTENT_EDITOR, Role.CONTENT_REVIEWER))


async def _get(db: AsyncSession, draft_id: uuid.UUID, lock: bool = False) -> BlogDraft:
    stmt = select(BlogDraft).where(BlogDraft.id == draft_id)
    draft = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if draft is None:
        raise NotFoundError("Blog draft not found.", {"id": str(draft_id)})
    return draft


@router.post("/drafts", response_model=BlogDraftRead, status_code=status.HTTP_201_CREATED)
async def create_draft(body: BlogDraftCreate, user: Principal = Editor,   # auth first: config errors never precede 401/403
                       db: AsyncSession = Depends(get_async_db), llm: LLMClient = Depends(get_llm_client)) -> BlogDraft:
    """Generate a draft from approved, externally usable company evidence. Saved as DRAFT; never published."""
    return await BlogWriterAgent(db, llm).create_draft(body, user)


@router.get("/drafts", response_model=List[BlogDraftSummary])
async def list_drafts(status_: Optional[DraftStatus] = Query(None, alias="status"), limit: int = Query(50, ge=1, le=200),
                      offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_async_db), _: Principal = AnyContentUser):
    stmt = select(BlogDraft).order_by(BlogDraft.created_at.desc()).limit(limit).offset(offset)
    if status_:
        stmt = stmt.where(BlogDraft.status == status_.value)
    return list((await db.execute(stmt)).scalars().all())


@router.get("/drafts/{draft_id}", response_model=BlogDraftRead)
async def get_draft(draft_id: uuid.UUID, db: AsyncSession = Depends(get_async_db), _: Principal = AnyContentUser):
    return await _get(db, draft_id)


@router.post("/drafts/{draft_id}/review", response_model=BlogDraftRead)
async def review_draft(draft_id: uuid.UUID, body: BlogDraftReview, db: AsyncSession = Depends(get_async_db),
                       user: Principal = Reviewer):
    """A human decision on the text. APPROVED still does not publish anything."""
    draft = await _get(db, draft_id, lock=True)
    if draft.status != DraftStatus.DRAFT.value:
        raise ConflictError("Only drafts awaiting review can be reviewed.", {"status": draft.status})
    if draft.created_by == user.user_id:
        raise SeparationOfDutiesError("The requester of a draft cannot review it.", {"user": user.user_id})
    draft.status = DraftStatus.APPROVED.value if body.decision == "APPROVE" else DraftStatus.REJECTED.value
    draft.reviewer_id, draft.review_comment = user.user_id, body.comment
    draft.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    return draft


def _require_open(draft: BlogDraft, action: str) -> None:
    if draft.status != DraftStatus.DRAFT.value:
        raise ConflictError(f"Only drafts awaiting review can be {action}.", {"status": draft.status})


@router.put("/drafts/{draft_id}", response_model=BlogDraftRead)
async def edit_draft(draft_id: uuid.UUID, body: BlogDraftEdit, db: AsyncSession = Depends(get_async_db),
                     user: Principal = Editor):
    """Edit the title/text of a DRAFT. Brand rules are re-checked; the change is recorded as a warning for the reviewer."""
    draft = await _get(db, draft_id, lock=True)
    _require_open(draft, "edited")
    return await BlogWriterAgent(db, None).apply_edit(draft, body.title, body.body_markdown, user)  # type: ignore[arg-type]


@router.post("/drafts/{draft_id}/regenerate", response_model=BlogDraftRead)
async def regenerate_draft(draft_id: uuid.UUID, body: BlogDraftRegenerate, user: Principal = AnyContentUser,
                           db: AsyncSession = Depends(get_async_db), llm: LLMClient = Depends(get_llm_client)):
    """Rewrite a DRAFT using editor/reviewer feedback. Evidence is re-retrieved under the same governance rules."""
    draft = await _get(db, draft_id, lock=True)
    _require_open(draft, "regenerated")
    return await BlogWriterAgent(db, llm).regenerate(draft, body.feedback, user)


@router.get("/drafts/{draft_id}/export")
async def export_draft(draft_id: uuid.UUID, format: Literal["markdown", "html"] = "markdown",
                       db: AsyncSession = Depends(get_async_db), _: Principal = AnyContentUser):
    """Download the draft. Export never publishes anything; non-approved drafts carry a visible 'not approved' marker."""
    draft = await _get(db, draft_id)
    name = f"blog-draft-{str(draft.id)[:8]}"
    if format == "html":
        return Response(to_html(draft), media_type="text/html; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}.html"'})
    return Response(to_markdown(draft), media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.md"'})


IMAGE_STYLE = ("Editorial illustration for a B2B technology blog. No text, no logos, no real people or brand marks. ")


@router.post("/drafts/{draft_id}/images/{index}/generate", response_model=BlogDraftRead)
async def generate_image(draft_id: uuid.UUID, index: int, body: ImageGenerateRequest = ImageGenerateRequest(),
                         user: Principal = Editor, db: AsyncSession = Depends(get_async_db),
                         images: ImageClient = Depends(get_image_client)):
    """Generate the image for one suggestion. The file is stored in the knowledge storage volume (not in PostgreSQL)."""
    draft = await _get(db, draft_id, lock=True)
    _require_open(draft, "given images")
    suggestions = list(draft.image_suggestions or [])
    if not 0 <= index < len(suggestions):
        raise NotFoundError("No such image suggestion.", {"index": index})
    prompt = (body.prompt or suggestions[index].get("prompt") or "").strip()
    if len(prompt) < 5:
        raise ConflictError("This suggestion has no usable prompt; supply one.")
    data = await images.generate(IMAGE_STYLE + prompt)
    ext, ctype = sniff_image(data)
    key = f"blog-images/{draft.id}/{index}-{uuid.uuid4().hex[:12]}.{ext}"
    try:
        get_storage().put(key, data)
    except StorageError as exc:
        raise ConflictError("The image could not be stored.", {"error": str(exc)})
    item = dict(suggestions[index])
    item["asset"] = {"key": key, "content_type": ctype, "model": images.model, "provider": getattr(images, "provider", None), "prompt_used": prompt,
                     "generated_at": datetime.now(timezone.utc).isoformat(), "generated_by": user.user_id, "bytes": len(data)}
    suggestions[index] = item
    draft.image_suggestions = suggestions
    await db.commit()
    return draft


@router.get("/drafts/{draft_id}/images/{index}")
async def get_image(draft_id: uuid.UUID, index: int, db: AsyncSession = Depends(get_async_db), _: Principal = AnyContentUser):
    draft = await _get(db, draft_id)
    suggestions = draft.image_suggestions or []
    asset = suggestions[index].get("asset") if 0 <= index < len(suggestions) else None
    if not asset:
        raise NotFoundError("No generated image for this suggestion.", {"index": index})
    try:
        data = get_storage().get(asset["key"])
    except StorageError:
        raise NotFoundError("The stored image is missing.")
    return Response(data, media_type=asset["content_type"], headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})
