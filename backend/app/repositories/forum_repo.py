"""Репозиторий форума (`/threads`, `/admin/threads`)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Post, Thread


async def list_approved_threads(
    db: AsyncSession, *, category: str | None = None
) -> list[tuple[Thread, int, datetime | None]]:
    # W4-03 (P3-08): один SQL-агрегат для posts_count и last_post_at по approved-постам (без N+1).
    posts_agg = (
        select(
            Post.thread_id.label("thread_id"),
            func.count(Post.id).label("posts_count"),
            func.max(Post.created_at).label("last_post_at"),
        )
        .where(Post.moderation_status == "approved")
        .group_by(Post.thread_id)
        .subquery()
    )
    stmt = (
        select(
            Thread,
            func.coalesce(posts_agg.c.posts_count, 0).label("posts_count"),
            posts_agg.c.last_post_at.label("last_post_at"),
        )
        .outerjoin(posts_agg, posts_agg.c.thread_id == Thread.id)
        .where(Thread.moderation_status == "approved")
        .order_by(Thread.updated_at.desc())
    )
    if category:
        stmt = stmt.where(Thread.category == category)
    return [(t, int(p_count or 0), last_at) for t, p_count, last_at in (await db.execute(stmt)).all()]


async def get_approved_thread_with_posts(db: AsyncSession, thread_id: int) -> Thread | None:
    stmt = (
        select(Thread)
        .where(Thread.id == thread_id, Thread.moderation_status == "approved")
        .options(selectinload(Thread.posts.and_(Post.moderation_status == "approved")))
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def create_thread(
    db: AsyncSession,
    *,
    title: str,
    category: str,
    author_hash: str,
    moderation_status: str,
    first_post: str | None,
) -> Thread:
    thread = Thread(
        title=title,
        category=category,
        author_hash=author_hash,
        moderation_status=moderation_status,
    )
    db.add(thread)
    await db.flush()
    if first_post:
        db.add(
            Post(
                thread_id=thread.id,
                content=first_post,
                author_hash=author_hash,
                moderation_status=moderation_status,
            )
        )
    await db.commit()
    await db.refresh(thread)
    return thread


async def get_thread(db: AsyncSession, thread_id: int) -> Thread | None:
    return await db.get(Thread, thread_id)


async def create_post(
    db: AsyncSession,
    *,
    thread_id: int,
    content: str,
    author_hash: str,
    moderation_status: str,
) -> Post:
    post = Post(
        thread_id=thread_id,
        content=content,
        author_hash=author_hash,
        moderation_status=moderation_status,
    )
    db.add(post)
    await db.execute(update(Thread).where(Thread.id == thread_id).values(updated_at=func.now()))
    await db.commit()
    await db.refresh(post)
    return post


async def list_pending_items(db: AsyncSession, *, limit: int = 100) -> tuple[list[Thread], list[Post]]:
    threads = (
        await db.execute(
            select(Thread)
            .where(Thread.moderation_status == "pending")
            .order_by(Thread.created_at.asc(), Thread.id.asc())
            .limit(limit)
        )
    ).scalars().all()
    posts = (
        await db.execute(
            select(Post)
            .where(Post.moderation_status == "pending")
            .order_by(Post.created_at.asc(), Post.id.asc())
            .limit(limit)
        )
    ).scalars().all()
    return list(threads), list(posts)


async def set_post_status(db: AsyncSession, post_id: int, status: str) -> Post | None:
    post = await db.get(Post, post_id)
    if post is None:
        return None
    post.moderation_status = status
    await db.commit()
    return post


async def set_thread_and_pending_posts_status(
    db: AsyncSession, thread_id: int, status: str
) -> Thread | None:
    thread = await db.get(Thread, thread_id)
    if thread is None:
        return None
    thread.moderation_status = status
    await db.execute(
        update(Post)
        .where(Post.thread_id == thread_id, Post.moderation_status == "pending")
        .values(moderation_status=status)
    )
    await db.commit()
    return thread
