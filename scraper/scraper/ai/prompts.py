"""Промпты DeepSeek для классификатора и профилировщика (Фаза 19, SCR-002).

Context Caching: вся СТАТИЧЕСКАЯ часть (инструкции, формат JSON, базовый
справочник предметов) идёт строго в начало `system`-сообщения без динамических
вставок. Динамические данные (метаданные, top-K кандидаты и обрезанный текст) —
только в `user`-сообщении.
"""
from __future__ import annotations

from .client import truncate_llm_input

#: Статическая часть системного промпта классификатора (всегда в самом начале).
CLASSIFIER_RULES = (
    "Ты — методист вуза (МАИ). Определяешь, является ли найденный файл учебным материалом.\n"
    "Отвечай СТРОГО одним JSON-объектом, без markdown и пояснений.\n"
    "Правила:\n"
    "1. Новости приёмной комиссии, реклама, расписания, приказы, вакансии, страницы оплаты, "
    "опросы, галереи, меню столовой, одиночные титульники без текста работы, ведомости оценок, "
    "списки групп/вариантов, шаблоны GitLab/README-заглушки и OSS-лицензии/EULA — is_educational=false.\n"
    "2. Предмет выбирай из предоставленного списка (в т.ч. КАНДИДАТЫ ПРЕДМЕТОВ); если подходящего нет — "
    "canonical_subject='new_subject' и заполни new_subject_suggestion.\n"
    "3. Не выдумывай данные: неизвестные поля оставляй null.\n"
    "4. clean_title — короткое человеческое название без мусорных префиксов и расширения файла.\n"
    "5. material_type: 'дз' — домашние задания и домашние работы, 'курсовая' — курсовые "
    "работы и курсовые проекты; не путай их с 'типовик' (типовой расчёт) и 'контрольная'.\n"
    "6. Ответ — валидный JSON-объект по схеме ниже (слово JSON обязательно)."
)

CLASSIFIER_SCHEMA = (
    '{"is_educational": bool, "confidence": 0..1, '
    '"material_type": "конспект|контрольная|лаба|типовик|билеты|методичка|дз|курсовая|другое", '
    '"canonical_subject": "строка из списка или new_subject", '
    '"new_subject_suggestion": "строка|null", "course": 1..6|null, '
    '"institute_number": 1..12|14|null, "teacher_name": "ФИО|null", "clean_title": "строка"}'
)


def build_classifier_system(subjects: list[str] | None = None) -> str:
    """Статический системный промпт: правила → схема JSON → справочник предметов."""
    subject_list = (
        "\n".join(f"- {name}" for name in (subjects or []) if str(name).strip())
        or "- (список пуст)"
    )
    return (
        f"{CLASSIFIER_RULES}\n\n"
        f"СХЕМА ОТВЕТА:\n{CLASSIFIER_SCHEMA}\n\n"
        f"СПРАВОЧНИК ПРЕДМЕТОВ (канонические названия):\n{subject_list}"
    )


#: Совместимость: статическая основа без справочника.
CLASSIFIER_SYSTEM = build_classifier_system([])


def build_classifier_user(
    *,
    url: str,
    page_title: str,
    anchor_text: str,
    filename: str,
    mime: str,
    size_kb: int,
    subjects: list[str] | None = None,
    candidates: list[str] | None = None,
    context: str = "",
    max_context_chars: int = 3000,
) -> str:
    """Динамическая часть запроса: метаданные, top-K кандидаты и обрезанное начало текста.

    `subjects` оставлен для обратной совместимости вызова, но в user НЕ попадает.
    `candidates` (top-K из `SubjectCandidateRanker`) вставляется строго ДО
    `Начало/оглавление текста`, без заголовка `СПРАВОЧНИК ПРЕДМЕТОВ`.
    Полный текст книги никогда не отправляется: только `context[:max_context_chars]`.
    """
    body = truncate_llm_input(context, max(0, int(max_context_chars)))
    candidate_lines = [str(c).strip() for c in (candidates or []) if str(c).strip()]
    candidates_block = (
        "КАНДИДАТЫ ПРЕДМЕТОВ (уточнённый список):\n"
        + "\n".join(f"- {name}" for name in candidate_lines)
        + "\n\n"
        if candidate_lines
        else ""
    )
    return (
        f"URL файла: {url}\n"
        f"Заголовок страницы: {page_title}\n"
        f"Текст ссылки: {anchor_text}\n"
        f"Имя файла: {filename}\n"
        f"Тип: {mime}, размер: {size_kb} КБ\n\n"
        f"{candidates_block}"
        f"Начало/оглавление текста (≤{int(max_context_chars)} символов):\n{body}"
    )


#: Статическая часть системного промпта профилировщика.
PROFILER_RULES = (
    "Ты — аналитик студенческого сообщества МАИ. По официальной биографии преподавателя "
    "и отзывам студентов составь его досье. Отвечай СТРОГО одним JSON-объектом, без markdown.\n"
    "Правила:\n"
    "1. Не оскорбляй преподавателя и не выдумывай факты, которых нет в данных.\n"
    "2. Если данных мало — ставь confidence<=0.4 и заполняй поля осторожно.\n"
    "3. ai_assistant_instructions — 2–4 императивных пункта для ИИ-ассистента: как оформлять "
    "решение задач этого преподавателя, что обязательно писать, чего избегать, на что смотреть "
    "при подготовке к сдаче.\n"
    "4. nicknames — прозвища и сокращения, которыми студенты НАЗЫВАЮТ преподавателя "
    "(например «Чеча», «Михалыч»). Извлекай их ТОЛЬКО если они явно упомянуты в тексте "
    "отзывов; ничего не выдумывай. Если прозвищ нет — пустой список. Максимум 5 штук, "
    "только имя/прозвище, без пояснений и без слов «препод», «преподаватель», «дед».\n"
    "5. subjects — учебные дисциплины, которые ведёт преподаватель. Бери их ТОЛЬКО из "
    "биографии и отзывов, ничего не выдумывай. Если название совпадает с элементом "
    "«СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ» или «КАНДИДАТЫ ПРЕДМЕТОВ» — напиши его ДОСЛОВНО, "
    "как в списке (это нужно для фильтров). Если реальная дисциплина МАИ в список не входит — "
    "сохрани её аккуратное короткое название («Конструкция РДТТ», «Основы САПР», «Электроника») "
    "и не заменяй общим словом. Максимум 6, без «разное» и без придуманных курсов.\n"
    "6. Пиши по-русски, кратко и по делу."
)

PROFILER_SCHEMA = (
    '{"teaching_style": "старая классическая школа|строгий теоретик|практик|лояльный|смешанный", '
    '"strictness_score": 1..5, "requirements_summary": "строка до 600 символов", '
    '"exam_tips": "строка до 600 символов", '
    '"ai_assistant_instructions": ["пункт", "пункт"], "nicknames": ["прозвище"], '
    '"subjects": ["дисциплина"], '
    '"confidence": 0..1}'
)


def build_profiler_system(subjects: list[str] | None = None) -> str:
    """Статический системный промпт профилировщика: правила → схема → предметы."""
    subject_list = (
        "\n".join(f"- {name}" for name in (subjects or []) if str(name).strip())
        or "- (список пуст)"
    )
    return (
        f"{PROFILER_RULES}\n\n"
        f"СХЕМА ОТВЕТА:\n{PROFILER_SCHEMA}\n\n"
        f"СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ:\n{subject_list}"
    )


PROFILER_SYSTEM = build_profiler_system([])


def build_profiler_user(
    *,
    full_name: str,
    department_code: str | None,
    academic_degree: str | None,
    bio: str | None,
    reviews: list[str],
    subjects: list[str] | None = None,
    candidate_subjects: list[str] | None = None,
    max_input_chars: int = 3000,
) -> str:
    """Динамическая часть профилировщика: bio + отзывы (+ top-K кандидаты) в пределах `max_input_chars`."""
    limit = max(500, int(max_input_chars or 3000))
    bio_budget = min(1400, max(300, limit // 3))
    bio_text = truncate_llm_input((bio or "").strip(), bio_budget) or "(биография отсутствует)"
    reviews_lines = [
        f"{index}. {str(text)[:500]}" for index, text in enumerate(reviews[:25], start=1)
    ]
    reviews_budget = max(200, limit - bio_budget)
    reviews_text = truncate_llm_input("\n".join(reviews_lines), reviews_budget) or "(отзывов нет)"
    cand_lines = [str(c).strip() for c in (candidate_subjects or []) if str(c).strip()]
    candidates_block = (
        "\n\nКАНДИДАТЫ ПРЕДМЕТОВ:\n" + "\n".join(f"- {name}" for name in cand_lines)
        if cand_lines
        else ""
    )
    return (
        f"ФИО: {full_name}\n"
        f"Кафедра: {department_code or 'неизвестна'}\n"
        f"Учёная степень/звание: {academic_degree or 'неизвестно'}\n\n"
        f"Официальная биография:\n{bio_text}\n\n"
        f"Отзывы студентов ({len(reviews)}):\n{reviews_text}"
        f"{candidates_block}"
    )


STUB_CLASSIFICATION = {
    "is_educational": True,
    "confidence": 0.9,
    "material_type": "методичка",
    "canonical_subject": "Математический анализ",
    "new_subject_suggestion": None,
    "course": 1,
    "institute_number": 8,
    "teacher_name": None,
    "clean_title": "Демонстрационная методичка",
}

STUB_PROFILE = {
    "teaching_style": "строгий теоретик",
    "strictness_score": 4.0,
    "requirements_summary": "Требует полного письменного обоснования решения и аккуратного оформления.",
    "exam_tips": "Повторить теорию по конспекту, быть готовым объяснить каждый шаг решения.",
    "ai_assistant_instructions": [
        "Оформляй решение по шагам с пояснением каждого перехода.",
        "Всегда указывай используемые теоремы и условия их применимости.",
        "Избегай громоздких выкладок: сначала общая схема, затем подстановка чисел.",
    ],
    # Stub ничего не выдумывает: прозвища и предметы берутся только из реальных отзывов.
    "nicknames": [],
    "subjects": [],
    "confidence": 0.5,
}

__all__ = [
    "CLASSIFIER_RULES",
    "CLASSIFIER_SCHEMA",
    "CLASSIFIER_SYSTEM",
    "PROFILER_RULES",
    "PROFILER_SCHEMA",
    "PROFILER_SYSTEM",
    "STUB_CLASSIFICATION",
    "STUB_PROFILE",
    "build_classifier_system",
    "build_classifier_user",
    "build_profiler_system",
    "build_profiler_user",
]
