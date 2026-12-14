"""Эвристика авто-карантина жалоб (K-4, вариант C) без БД и сети.

Запуск: `docker compose exec backend python -m tests.test_reports_heuristic`

Проверяем на реальной записи материала `#1024` (0 чанков + жалоба `trash`):
* авто-описание фото-материала распознаётся как «без смысловых метаданных»;
* легитимный скан/фото с осмысленным описанием под правило НЕ попадает;
* прежняя эвристика шума сохранена (`scan_04`, пустой заголовок).
"""
from app.models import Material
from app.services import reports_service as rs

#: Реальные поля материала 1024 из БД стенда (title/description/tags).
REAL_1024 = {
    "id": 1024,
    "title": "Конспект [Фото, 2 стр.]",
    "description": (
        "Открытый студенческий архив МАИ Фотоматериал из 2 стр., "
        "текст распознаётся автоматически (OCR)"
    ),
    "tags": ["scraper", "photo-material", "photo-pages-2", "anonymous-source"],
}


def _material(**overrides) -> Material:
    payload = {"id": 900001, "title": "", "description": "", "tags": []}
    payload.update(overrides)
    return Material(**payload)


def check_real_1024() -> bool:
    material = _material(
        **{key: REAL_1024[key] for key in ("id", "title", "description", "tags")}
    )
    ok = rs.auto_photo_without_text(material)
    if not ok:
        print("FAIL heuristic: фото-материал #1024 должен считаться «без смысловых метаданных»")
    # Старая эвристика его НЕ ловила — именно поэтому тикет #42 остался open.
    if rs.looks_like_noise(material.title, material.description):
        print("FAIL heuristic: #1024 не должен ловиться старой эвристикой шума")
        ok = False
    return ok


def check_meaningful_scan_kept() -> bool:
    ok = True
    meaningful = _material(
        title="Скан лекции по матанализу, пределы",
        description="Рукописный конспект 12 страниц по теме «Пределы и непрерывность»",
        tags=["photo-material"],
    )
    if rs.auto_photo_without_text(meaningful):
        print("FAIL heuristic: осмысленный скан не должен попадать под авто-карантин")
        ok = False
    no_marker = _material(title="Лекции по физике", description="", tags=[])
    if rs.auto_photo_without_text(no_marker):
        print("FAIL heuristic: материал без маркеров фото/скана не должен ловиться")
        ok = False
    empty_description = _material(
        title="Фото конспекта [Фото, 3 стр.]", tags=["photo-material"]
    )
    if not rs.auto_photo_without_text(empty_description):
        print("FAIL heuristic: фото-материал с пустым описанием — кандидат на карантин")
        ok = False
    return ok


def check_noise_baseline() -> bool:
    ok = True
    if not rs.looks_like_noise("scan_04", ""):
        print("FAIL heuristic: scan_04 + пустое описание — шум")
        ok = False
    if not rs.looks_like_noise("", ""):
        print("FAIL heuristic: пустой заголовок и описание — шум")
        ok = False
    if rs.looks_like_noise("Методические указания к лабораторным", "Физика, 2 курс"):
        print("FAIL heuristic: осмысленный заголовок не должен быть шумом")
        ok = False
    return ok


def main() -> int:
    results = {
        "real_1024": check_real_1024(),
        "meaningful_scan_kept": check_meaningful_scan_kept(),
        "noise_baseline": check_noise_baseline(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
