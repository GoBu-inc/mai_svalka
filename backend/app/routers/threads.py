from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from datetime import datetime
import asyncio
from ..db import get_db
from ..deps import require_admin
from ..models import Thread, Post, AnonymousUser
from ..schemas import ThreadCreate, ThreadOut, PostCreate, PostOut
from ..auth import current_user
from ..services import forum_moderation
from ..services.rate_limit import client_ip, forum_rate_limiter

router = APIRouter(prefix="/threads", tags=["threads"])
#: Админ-модерация форума (Пакет C/F1): резервная ручная очередь.
moderation_router = APIRouter(prefix="/admin/threads", tags=["threads-admin"])


async def _moderation_status_for(*parts: str) -> str:
    """Пакет F1: авто-вердикт форума — `approved` или 422 (без вечного `pending`).

    Мат/18+/казино/фишинг, сокращатели ссылок и спам → 422 до записи в БД;
    белые учебные домены и безопасные внешние ссылки → публикация сразу.
    Блокирующий AI-чек для неизвестных ссылок уводится в поток.
    """
    try:
        status, _reason = await asyncio.to_thread(forum_moderation.forum_decide, *parts)
    except forum_moderation.ForumRejected as exc:
        raise HTTPException(status_code=422, detail=exc.message) from exc
    return status


async def _check_forum_limit(request: Request, user: AnonymousUser) -> None:
    """Антиспам форума (Фаза 24, аудит P1-4): 5/час на cookie, 30/час на IP, 100/сутки.

    Лимит проверяется ДО записи в БД; отказ — 429 с `Retry-After` (фронтенд
    уже умеет показывать понятное сообщение по `detail`).
    """
    decision = await forum_rate_limiter.check(
        token=user.token_hash, ip=client_ip(request)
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
async def list_threads(category: str | None = None, db: AsyncSession = Depends(get_db)):
    # Пакет C: `pending`/`rejected` ветки скрыты от публики до решения админа.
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

    rows = (await db.execute(stmt)).all()
    return [
        ThreadOut(
            id=t.id,
            title=t.title,
            category=t.category,
            created_at=t.created_at,
            updated_at=t.updated_at,
            posts=[],  # В списке веток тексты постов не грузим для оптимизации
            posts_count=int(p_count or 0),
            last_post_at=last_at,
            moderation_status=t.moderation_status,
        )
        for t, p_count, last_at in rows
    ]

@router.get("/{thread_id}", response_model=ThreadOut)
async def get_thread(thread_id: int, db: AsyncSession = Depends(get_db)):
    # selectinload нужен, чтобы одним запросом подтянуть все посты этой ветки
    stmt = (
        select(Thread)
        .where(Thread.id == thread_id, Thread.moderation_status == "approved")
        .options(selectinload(Thread.posts))
    )
    thread = (await db.execute(stmt)).scalar_one_or_none()
    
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

@router.post("", response_model=ThreadOut, status_code=201)
async def create_thread(
    request: Request,
    data: ThreadCreate, 
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user)
):
    await _check_forum_limit(request, user)
    # Пакет C/F1: мат/жёсткий блок/сокращатели/спам → 422 (в БД не пишем),
    # безопасные учебные ссылки → ветка публикуется сразу (`approved`).
    status = await _moderation_status_for(data.title, data.first_post)
    t = Thread(
        title=data.title,
        category=data.category,
        author_hash=user.token_hash,
        moderation_status=status,
    )
    db.add(t)
    await db.flush()

    if data.first_post:
        db.add(
            Post(
                thread_id=t.id,
                content=data.first_post,
                author_hash=user.token_hash,
                moderation_status=status,
            )
        )

    await db.commit()
    await db.refresh(t)
    return ThreadOut(
        id=t.id, title=t.title, category=t.category, 
        created_at=t.created_at, updated_at=t.updated_at, posts=[],
        moderation_status=t.moderation_status,
    )

@router.post("/{thread_id}/posts", response_model=PostOut, status_code=201)
async def create_post(
    thread_id: int, 
    request: Request,
    data: PostCreate,
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user)
):
    await _check_forum_limit(request, user)
    t = await db.get(Thread, thread_id)
    if not t or t.moderation_status != "approved":
        raise HTTPException(404, "Thread not found")

    # Пакет C/F1: мат/жёсткий блок → 422; безопасные ссылки — публикация сразу.
    status = await _moderation_status_for(data.content)
    p = Post(
        thread_id=thread_id,
        content=data.content,
        author_hash=user.token_hash,
        moderation_status=status,
    )
    db.add(p)
    
    # Обновляем дату у ветки, чтобы она всплывала вверх при новом сообщении
    await db.execute(update(Thread).where(Thread.id == thread_id).values(updated_at=datetime.now()))
    
    await db.commit()
    await db.refresh(p)
    return PostOut(
        id=p.id,
        content=p.content,
        created_at=p.created_at,
        moderation_status=p.moderation_status,
    )


# --- Админ-модерация форума (Пакет C) ---------------------------------------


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


@moderation_router.get("/pending", dependencies=[Depends(require_admin)])
async def pending_forum_items(db: AsyncSession = Depends(get_db)):
    """Очередь форума: `pending`-ветки и `pending`-посты для проверки админом."""
    threads = (
        await db.execute(
            select(Thread)
            .where(Thread.moderation_status == "pending")
            .order_by(Thread.created_at.asc(), Thread.id.asc())
            .limit(100)
        )
    ).scalars().all()
    posts = (
        await db.execute(
            select(Post)
            .where(Post.moderation_status == "pending")
            .order_by(Post.created_at.asc(), Post.id.asc())
            .limit(100)
        )
    ).scalars().all()
    return {
        "threads": [_thread_admin_item(t) for t in threads],
        "posts": [_post_admin_item(p) for p in posts],
    }


@moderation_router.post("/posts/{post_id}/approve", dependencies=[Depends(require_admin)])
async def approve_post(post_id: int, db: AsyncSession = Depends(get_db)):
    post = await db.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "Post not found")
    post.moderation_status = "approved"
    await db.commit()
    return {"status": "approved", "post_id": post_id}


@moderation_router.post("/posts/{post_id}/reject", dependencies=[Depends(require_admin)])
async def reject_post(post_id: int, db: AsyncSession = Depends(get_db)):
    post = await db.get(Post, post_id)
    if post is None:
        raise HTTPException(404, "Post not found")
    post.moderation_status = "rejected"
    await db.commit()
    return {"status": "rejected", "post_id": post_id}


@moderation_router.post("/{thread_id}/approve", dependencies=[Depends(require_admin)])
async def approve_thread(thread_id: int, db: AsyncSession = Depends(get_db)):
    thread = await db.get(Thread, thread_id)
    if thread is None:
        raise HTTPException(404, "Thread not found")
    thread.moderation_status = "approved"
    # Вместе с веткой одобряем её pending-сообщения (ветка проверена целиком).
    await db.execute(
        update(Post)
        .where(Post.thread_id == thread_id, Post.moderation_status == "pending")
        .values(moderation_status="approved")
    )
    await db.commit()
    return {"status": "approved", "thread_id": thread_id}


@moderation_router.post("/{thread_id}/reject", dependencies=[Depends(require_admin)])
async def reject_thread(thread_id: int, db: AsyncSession = Depends(get_db)):
    thread = await db.get(Thread, thread_id)
    if thread is None:
        raise HTTPException(404, "Thread not found")
    thread.moderation_status = "rejected"
    await db.execute(
        update(Post)
        .where(Post.thread_id == thread_id, Post.moderation_status == "pending")
        .values(moderation_status="rejected")
    )
    await db.commit()
    return {"status": "rejected", "thread_id": thread_id}