"""Репозиторий внутреннего приёма и переиндексации (`/internal/*`)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material, MaterialFile
from ..services import extractors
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
    db: AsyncSession,
    material: Material,
    keys: list[str],
    *,
    files: list[MaterialFile] | None = None,
) -> None:
    # W1-04 (B-2.1/B-2.2): статус `processing` и события `outbox_events` фиксируются
    # одной транзакцией; недоступность Redis не теряет задачу и не даёт 503.
    file_map = {str(f.storage_key): f for f in (files or []) if f.storage_key}
    material.status = "processing"
    material.error_message = None
    material.indexing_notice_code = None
    for key in keys:
        f_rec = file_map.get(str(key))
        kind = (
            extractors.detect_kind(f_rec.filename, f_rec.mime_type)
            if f_rec is not None
            else extractors.detect_kind(str(key))
        )
        if kind == extractors.KIND_OTHER and f_rec is not None and getattr(f_rec, "original_ext", None):
            kind = extractors.detect_kind(
                f"file.{str(f_rec.original_ext).lstrip('.')}", f_rec.mime_type
            )
        await stage_index_material(
            db,
            material_id=int(material.id),
            storage_key=key,
            queue=extractors.resolve_bulk_queue(kind),
            file_id=(int(f_rec.id) if f_rec is not None and f_rec.id is not None else None),
        )
    await db.commit()
