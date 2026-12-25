"""W5-03 (P2-09 / B-6.3): 7 band-колонок `b0..b6` и B-tree индексы в `material_phashes`.

Разбивает 64-битный dHash на 6 полос по 9 бит (`b0..b5`) и 1 полосу 10 бит (`b6`),
чтобы по принципу Дирихле гарантированно находить любую пару с расстоянием Хэмминга
`<= 6` без линейного скана `LIMIT 20000`.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "f5a6b7c8d910"
down_revision = "e4f5a6b7c809"
branch_labels = None
depends_on = None

_BANDS = ("b0", "b1", "b2", "b3", "b4", "b5", "b6")


def _dhash_bands(value: int) -> tuple[int, int, int, int, int, int, int]:
    v = int(value) & 0xFFFFFFFFFFFFFFFF
    return (
        (v >> 0) & 0x1FF,
        (v >> 9) & 0x1FF,
        (v >> 18) & 0x1FF,
        (v >> 27) & 0x1FF,
        (v >> 36) & 0x1FF,
        (v >> 45) & 0x1FF,
        (v >> 54) & 0x3FF,
    )


def upgrade() -> None:
    for col in _BANDS:
        op.add_column("material_phashes", sa.Column(col, sa.SmallInteger(), nullable=True))

    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT material_id, phash FROM material_phashes")).fetchall()
    update_stmt = sa.text(
        "UPDATE material_phashes "
        "SET b0=:b0, b1=:b1, b2=:b2, b3=:b3, b4=:b4, b5=:b5, b6=:b6 "
        "WHERE material_id=:mid"
    )
    for material_id, phash_str in rows:
        try:
            val = int(str(phash_str or "0").strip(), 16)
        except ValueError:
            val = 0
        b0, b1, b2, b3, b4, b5, b6 = _dhash_bands(val)
        conn.execute(
            update_stmt,
            {
                "mid": int(material_id),
                "b0": b0,
                "b1": b1,
                "b2": b2,
                "b3": b3,
                "b4": b4,
                "b5": b5,
                "b6": b6,
            },
        )

    for col in _BANDS:
        op.alter_column("material_phashes", col, existing_type=sa.SmallInteger(), nullable=False)
        op.create_index(f"ix_material_phashes_{col}", "material_phashes", [col], unique=False)


def downgrade() -> None:
    for col in reversed(_BANDS):
        op.drop_index(f"ix_material_phashes_{col}", table_name="material_phashes")
        op.drop_column("material_phashes", col)
