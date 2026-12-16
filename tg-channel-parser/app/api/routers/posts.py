"""GET /posts — contract compatible with zakupki parser_client.ParserPost."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel
from sqlalchemy import select, tuple_, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import require_api_token
from app.api.pagination import decode_cursor, encode_cursor
from app.db.models import ParserContentType, ParserPost
from app.db.session import get_db

router = APIRouter(prefix="/posts", tags=["posts"])

DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500


class PostOut(BaseModel):
    """Fields consumed by backend/app/services/parser_client.py ParserPost."""

    id: int
    channel_id: int
    message_id: int
    post_date: datetime
    edited_at: datetime | None = None
    content_type: str
    raw_text: str | None
    message_link: str | None

    model_config = {"from_attributes": True}


class PostsPageOut(BaseModel):
    items: list[PostOut]
    next_cursor: str | None = None


def _matching_post_ids(
    *,
    channel_id: int,
    content_type: ParserContentType | None,
    from_: datetime,
):
    scoped = select(ParserPost.id).where(
        ParserPost.channel_id == channel_id,
        ParserPost.excluded.is_(False),
    )
    if content_type is not None:
        scoped = scoped.where(ParserPost.content_type == content_type)
    by_post_date = scoped.where(ParserPost.post_date >= from_)
    by_edited = scoped.where(
        ParserPost.edited_at.isnot(None),
        ParserPost.edited_at >= from_,
    )
    return union(by_post_date, by_edited).subquery()


@router.get("", response_model=PostsPageOut, dependencies=[Depends(require_api_token)])
async def list_posts(
    channel_id: int = Query(...),
    content_type: ParserContentType | None = Query(default=ParserContentType.text),
    from_: datetime | None = Query(default=None, alias="from"),
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    cursor: str | None = Query(default=None),
    latest: int | None = Query(
        default=None,
        ge=1,
        le=MAX_PAGE_SIZE,
        description="Последние N сообщений канала (новые первыми), без курсора",
    ),
    db: AsyncSession = Depends(get_db),
) -> PostsPageOut:
    if latest is not None:
        stmt = (
            select(ParserPost)
            .where(
                ParserPost.channel_id == channel_id,
                ParserPost.excluded.is_(False),
            )
            .order_by(ParserPost.post_date.desc(), ParserPost.id.desc())
            .limit(latest)
        )
        result = await db.execute(stmt)
        page_rows = list(result.scalars().all())
        return PostsPageOut(
            items=[PostOut.model_validate(row) for row in page_rows],
            next_cursor=None,
        )

    stmt = select(ParserPost).where(
        ParserPost.channel_id == channel_id,
        ParserPost.excluded.is_(False),
    )
    if content_type is not None:
        stmt = stmt.where(ParserPost.content_type == content_type)
    if from_ is not None:
        matching_ids = _matching_post_ids(
            channel_id=channel_id, content_type=content_type, from_=from_
        )
        stmt = stmt.where(ParserPost.id.in_(select(matching_ids.c.id)))
    stmt = stmt.order_by(ParserPost.post_date.asc(), ParserPost.id.asc())
    cursor_key: tuple[datetime, int] | None = None
    if cursor is not None:
        cursor_key = decode_cursor(cursor)
        stmt = stmt.where(tuple_(ParserPost.post_date, ParserPost.id) > cursor_key)
    stmt = stmt.limit(limit + 1)
    result = await db.execute(stmt)
    rows = list(result.scalars().all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    next_cursor = (
        encode_cursor(page_rows[-1].post_date, page_rows[-1].id)
        if has_more and page_rows
        else None
    )
    return PostsPageOut(
        items=[PostOut.model_validate(row) for row in page_rows],
        next_cursor=next_cursor,
    )


@router.get(
    "/{post_id}",
    response_model=PostOut,
    dependencies=[Depends(require_api_token)],
)
async def get_post(
    post_id: int,
    db: AsyncSession = Depends(get_db),
) -> ParserPost:
    result = await db.execute(select(ParserPost).where(ParserPost.id == post_id))
    post = result.scalar_one_or_none()
    if post is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not_found")
    return post