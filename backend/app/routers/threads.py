"""Форум: ветки, сообщения и админ-модерация."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..db import get_db
from ..deps import require_admin
from ..models import AnonymousUser, Post, Thread
from ..repositories import forum_repo
from ..schemas import NonNegInt32, PositiveInt32, PostCreate, PostOut, ThreadCreate, ThreadOut
from ..schemas_api import (
    ForumModerationPostOut,
    ForumModerationThreadOut,
    PendingForumItemsOut,
    PendingPostOut,
    PendingThreadOut,
)
from ..services import forum_moderation
from ..services.pow_service import require_pow_for_anon
from ..services.rate_limit import forum_rate_limiter
from ..services.tg_identity import resolve_rate_limit_identity

router = APIRouter(prefix="/threads", tags=["threads"])
moderation_router = APIRouter(prefix="/admin/threads", tags=["threads-admin"])


async def _moderation_status_for(*parts: str) -> str:
    try:
        status, _reason = await asyncio.to_thread(forum_moderation.forum_decide, *parts)
    except forum_moderation.ForumRejected as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    return status


async def _check_forum_limit(request: Request, user: AnonymousUser) -> None:
    identity = resolve_rate_limit_identity(request)
    rate_token = identity.subject_key if identity.is_verified_tg else user.token_hash
    decision = await forum_rate_limiter.check(
        token=rate_token,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много сообщений на форуме. "
                "Лимит: 5 в час на пользователя, 30 в час на адрес, 100 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )


@router.get("", response_model=list[ThreadOut])
async def list_threads(
    category: str | None = Query(default=None, max_length=40),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: NonNegInt32 = 0,
    db: AsyncSession = Depends(get_db),
):
    rows = await forum_repo.list_approved_threads(db, category=category)
    if offset or limit is not None:
        rows = rows[offset : offset + limit] if limit is not None else rows[offset:]
    return [
        ThreadOut(
            id=t.id,
            title=t.title,
            category=t.category,
            created_at=t.created_at,
            updated_at=t.updated_at,
            posts=[],
            posts_count=p_count,
            last_post_at=last_at,
            moderation_status=t.moderation_status,
        )
        for t, p_count, last_at in rows
    ]


@router.get("/{thread_id}", response_model=ThreadOut)
async def get_thread(
    thread_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    thread = await forum_repo.get_approved_thread_with_posts(db, thread_id)
    if not thread:
        raise HTTPException(404, "Thread not found")

    approved_posts = [
        PostOut(
            id=p.id,
            content=p.content,
            created_at=p.created_at,
            moderation_status=p.moderation_status,
        )
        for p in thread.posts
        if p.moderation_status == "approved"
    ]
    return ThreadOut(
        id=thread.id,
        title=thread.title,
        category=thread.category,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        moderation_status=thread.moderation_status,
        posts_count=len(approved_posts),
        last_post_at=max((p.created_at for p in approved_posts), default=None),
        posts=approved_posts,
    )


@router.post(
    "",
    response_model=ThreadOut,
    status_code=201,
    dependencies=[Depends(require_pow_for_anon)],
)
async def create_thread(
    request: Request,
    data: ThreadCreate,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    await _check_forum_limit(request, user)
    status = await _moderation_status_for(data.title, data.first_post)
    t = await forum_repo.create_thread(
        db,
        title=data.title,
        category=data.category,
        author_hash=user.token_hash,
        moderation_status=status,
        first_post=data.first_post,
    )
    return ThreadOut(
        id=t.id,
        title=t.title,
        category=t.category,
        created_at=t.created_at,
        updated_at=t.updated_at,
        posts=[],
        moderation_status=t.moderation_status,
    )


@router.post(
    "/{thread_id}/posts",
    response_model=PostOut,
    status_code=201,
    dependencies=[Depends(require_pow_for_anon)],
)
async def create_post(
    request: Request,
    data: PostCreate,
    thread_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    await _check_forum_limit(request, user)
    t = await forum_repo.get_thread(db, thread_id)
    if not t or t.moderation_status != "approved":
        raise HTTPException(404, "Thread not found")

    status = await _moderation_status_for(data.content)
    p = await forum_repo.create_post(
        db,
        thread_id=thread_id,
        content=data.content,
        author_hash=user.token_hash,
        moderation_status=status,
    )
    return PostOut(
        id=p.id,
        content=p.content,
        created_at=p.created_at,
        moderation_status=p.moderation_status,
    )


def _thread_admin_item(thread: Thread) -> dict:
    return {
        "id": thread.id,
        "title": thread.title,
        "category": thread.category,
        "moderation_status": thread.moderation_status,
        "created_at": thread.created_at,
        "updated_at": thread.updated_at,
    }


def _post_admin_item(post: Post) -> dict:
    return {
        "id": post.id,
        "thread_id": post.thread_id,
        "content": post.content,
        "moderation_status": post.moderation_status,
        "created_at": post.created_at,
    }


@moderation_router.get(
    "/pending",
    response_model=PendingForumItemsOut,
    dependencies=[Depends(require_admin)],
)
async def pending_forum_items(db: AsyncSession = Depends(get_db)):
    threads, posts = await forum_repo.list_pending_items(db)
    return {
        "threads": [PendingThreadOut(**_thread_admin_item(t)).model_dump() for t in threads],
        "posts": [PendingPostOut(**_post_admin_item(p)).model_dump() for p in posts],
    }


@moderation_router.post(
    "/posts/{post_id}/approve",
    response_model=ForumModerationPostOut,
    dependencies=[Depends(require_admin)],
)
async def approve_post(
    post_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    post = await forum_repo.set_post_status(db, post_id, "approved")
    if post is None:
        raise HTTPException(404, "Post not found")
    return {"status": "approved", "post_id": post_id}


@moderation_router.post(
    "/posts/{post_id}/reject",
    response_model=ForumModerationPostOut,
    dependencies=[Depends(require_admin)],
)
async def reject_post(
    post_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    post = await forum_repo.set_post_status(db, post_id, "rejected")
    if post is None:
        raise HTTPException(404, "Post not found")
    return {"status": "rejected", "post_id": post_id}


@moderation_router.post(
    "/{thread_id}/approve",
    response_model=ForumModerationThreadOut,
    dependencies=[Depends(require_admin)],
)
async def approve_thread(
    thread_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    thread = await forum_repo.set_thread_and_pending_posts_status(db, thread_id, "approved")
    if thread is None:
        raise HTTPException(404, "Thread not found")
    return {"status": "approved", "thread_id": thread_id}


@moderation_router.post(
    "/{thread_id}/reject",
    response_model=ForumModerationThreadOut,
    dependencies=[Depends(require_admin)],
)
async def reject_thread(
    thread_id: PositiveInt32,
    db: AsyncSession = Depends(get_db),
):
    thread = await forum_repo.set_thread_and_pending_posts_status(db, thread_id, "rejected")
    if thread is None:
        raise HTTPException(404, "Thread not found")
    return {"status": "rejected", "thread_id": thread_id}
