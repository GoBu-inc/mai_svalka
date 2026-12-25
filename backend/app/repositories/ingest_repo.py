"""Репозиторий внутреннего приёма и переиндексации (`/internal/*`)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material, MaterialFile
from ..services.outbox import stage_index_material


async def get_material(db: AsyncSession, material_id: int) -> Material | None:
    return await db.get(Material, material_id)


async def get_material_files(db: AsyncSession, material_id: int) -> list[MaterialFile]:
    result = await db.execute(
        select(MaterialFile)
        .where(MaterialFile.material_id == material_id)
        .order_by(MaterialFile.id)
    )
    return list(result.scalars().all())


async def stage_reprocess_all_keys(
    db: AsyncSession, material: Material, keys: list[str]
) -> None:
    # W1-04 (B-2.1/B-2.2): статус `processing` и события `outbox_events` фиксируются
    # одной транзакцией; недоступность Redis не теряет задачу и не даёт 503.
    material.status = "processing"
    material.error_message = None
    material.indexing_notice_code = None
    for key in keys:
        await stage_index_material(
            db,
            material_id=int(material.id),
            storage_key=key,
            queue="bulk",
        )
    await db.commit()
