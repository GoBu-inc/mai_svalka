from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from datetime import datetime
from ..db import get_db
from ..models import Thread, Post, AnonymousUser
from ..schemas import ThreadCreate, ThreadOut, PostCreate, PostOut
from ..auth import current_user
from ..services.rate_limit import client_ip, forum_rate_limiter

router = APIRouter(prefix="/threads", tags=["threads"])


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
    stmt = select(Thread).order_by(Thread.updated_at.desc())
    if category:
        stmt = stmt.where(Thread.category == category)
    
    threads = (await db.execute(stmt)).scalars().all()
    return [
        ThreadOut(
            id=t.id, title=t.title, category=t.category, 
            created_at=t.created_at, updated_at=t.updated_at,
            posts=[] # В списке веток посты не грузим для оптимизации
        ) for t in threads
    ]

@router.get("/{thread_id}", response_model=ThreadOut)
async def get_thread(thread_id: int, db: AsyncSession = Depends(get_db)):
    # selectinload нужен, чтобы одним запросом подтянуть все посты этой ветки
    stmt = select(Thread).where(Thread.id == thread_id).options(selectinload(Thread.posts))
    thread = (await db.execute(stmt)).scalar_one_or_none()
    
    if not thread:
        raise HTTPException(404, "Thread not found")
        
    return ThreadOut(
        id=thread.id, title=thread.title, category=thread.category,
        created_at=thread.created_at, updated_at=thread.updated_at,
        posts=[
            PostOut(id=p.id, content=p.content, created_at=p.created_at) 
            for p in thread.posts
        ]
    )

@router.post("", response_model=ThreadOut, status_code=201)
async def create_thread(
    request: Request,
    data: ThreadCreate, 
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user)
):
    await _check_forum_limit(request, user)
    t = Thread(title=data.title, category=data.category, author_hash=user.token_hash)
    db.add(t)
    await db.flush()

    if data.first_post:
        db.add(Post(thread_id=t.id, content=data.first_post, author_hash=user.token_hash))

    await db.commit()
    await db.refresh(t)
    return ThreadOut(
        id=t.id, title=t.title, category=t.category, 
        created_at=t.created_at, updated_at=t.updated_at, posts=[]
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
    if not t:
        raise HTTPException(404, "Thread not found")

    p = Post(thread_id=thread_id, content=data.content, author_hash=user.token_hash)
    db.add(p)
    
    # Обновляем дату у ветки, чтобы она всплывала вверх при новом сообщении
    await db.execute(update(Thread).where(Thread.id == thread_id).values(updated_at=datetime.now()))
    
    await db.commit()
    await db.refresh(p)
    return PostOut(id=p.id, content=p.content, created_at=p.created_at)