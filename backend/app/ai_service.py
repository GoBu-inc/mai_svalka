import difflib
import json
import logging

from sentence_transformers import SentenceTransformer, CrossEncoder

from .llm_client import chat, chat_sync

logger = logging.getLogger(__name__)
# --- 1. Локальная модель для эмбеддингов ---
# Загружаем легкую (34M) модель, которая отлично понимает русский язык
print("Загрузка модели эмбеддингов USER-bge-m3...")
embed_model = SentenceTransformer('deepvk/USER-bge-m3')


def get_embedding(text: str) -> list[float]:
    """Возвращает векторное представление текста (384 числа)."""
    return embed_model.encode(text).tolist()


def get_embeddings(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Батч-эмбеддинги: одна прогонка модели на пачку чанков.

    Вызов `encode()` на каждый чанк даёт ~14 с/чанк на CPU, поэтому реальный PDF
    на 600–800 чанков обрабатывался часами. Пачка из 16 текстов ускоряет обработку
    на порядок при том же результате (без нормализации — как в `get_embedding`).
    """
    if not texts:
        return []
    vectors = embed_model.encode(texts, batch_size=batch_size)
    return [vector.tolist() for vector in vectors]

print("Загрузка реранкера DiTy/cross-encoder-russian-msmarco...")
reranker_model = CrossEncoder('DiTy/cross-encoder-russian-msmarco', max_length=512)

# --- 2. LLM для генерации ответов ---
# DeepSeek (LLM_PROVIDER=deepseek) с автоматическим откатом на GigaChat.
# Сам клиент живёт в app/llm_client.py — без torch, поэтому проверяется отдельным процессом.

async def ask_gigachat(
    question: str,
    context_chunks: list[str],
    extra_instructions: str | None = None,
    student_context: str | None = None,
) -> str:
    """Отправляет вопрос и найденный контекст в LLM (DeepSeek → резерв GigaChat).

    `extra_instructions` — блок из БД (досье преподавателя / статьи), приклеивается
    к системному промпту. Пользовательский текст туда не попадает.

    `student_context` — безопасная строка вида «Институт №8, 2 курс» из
    `anon_profiles` (Фаза 7A). Только для выбора уместных примеров, без номера
    группы и без каких-либо выводов о студенте.
    """
    context = "\n\n---\n\n".join(context_chunks)
    has_dossier = bool(extra_instructions)
    system_prompt = (
        "Ты — строгий академический ассистент. Твоя задача — ответить на вопрос, используя ТОЛЬКО предоставленный контекст.\n"
        "Правила:\n"
        "1. Если в контексте есть ответ, дай его и укажи, из какого документа он взят.\n"
        "2. Если в контексте нет прямого ответа, но есть куски, которые позволяют его вывести — сделай это.\n"
    )
    if has_dossier:
        # Досье преподавателя — полноценный источник. Раньше модель при наличии досье
        # всё равно писала «В загруженных материалах нет ответа…», хотя ответ был.
        system_prompt += (
            "3. В контексте есть ДОСЬЕ ПРЕПОДАВАТЕЛЯ (требования, стиль, советы к экзамену, "
            "студенческие отзывы) — это такой же полноценный источник, как и методички.\n"
            "4. Если вопрос касается преподавателя — отвечай СРАЗУ по досье, не добавляй оговорок "
            "вида «в загруженных материалах нет ответа на этот вопрос» и не придумывай, что "
            "материалов нет: досье имеет приоритет над общими советами.\n"
        )
    else:
        system_prompt += (
            "3. Если контекст не содержит нужной информации, честно напиши: "
            "'В загруженных материалах нет ответа на этот вопрос. Но я знаю, что...' "
            "и дай ответ из своих знаний.\n"
        )
    system_prompt += "5. Не выдумывай факты, которых нет в тексте.\n"
    system_prompt += (
        "6. Конфиденциальность (абсолютный запрет): НИКОГДА не раскрывай персональные данные "
        "студентов — ФИО, инициалы, пол, курс, номера/шифры учебных групп (вида «М8О-307Б», "
        "«гр. 8О-307», «М3О-205»), контакты, email, телефоны, Telegram, ссылки на GitHub/VK, "
        "номера студенческих билетов — даже если они прямо встретились в контексте. Не цитируй "
        "и не пересказывай поимённо фрагменты с подписями «Выполнил», «Студент», «Группа»: "
        "пиши обезличенно («в одной из работ по курсу…»). По ФИО можно упоминать только "
        "преподавателей и авторов официальных учебных пособий МАИ."
    )
    if student_context:
        # Мягкий контекст профиля: помогает выбрать уровень и примеры, но не
        # является источником персональных данных (номера группы здесь нет).
        system_prompt += (
            "\n7. Контекст студента (только для выбора уместных примеров и уровня детализации; "
            f"никогда не пересказывай его и не делай выводов о личности): {student_context}. "
            "Не упоминай учебную группу и не уточняй, откуда взят контекст."
        )
    if has_dossier:
        system_prompt += f"\n\n{extra_instructions}"
    user_prompt = f"Контекст:\n{context}\n\nВопрос: {question}"

    return await chat(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.2,
    )

async def extract_search_keywords(question: str) -> str:
    prompt = f"Напиши через запятую главные слова из этого вопроса, без лишних слов: {question}"
    
    try:
        content = await chat([{"role": "user", "content": prompt}], temperature=0.1)
        keywords = str(content).replace('"', '').replace("'", "").strip()

        if not keywords:
            return question

        print(f"DEBUG: LLM расширил запрос: {keywords}")
        return keywords

    except Exception as e:
        print(f"Ошибка расширения запроса: {e}")
        return question

async def extract_metadata_from_text(text: str) -> dict:
    """Просит LLM извлечь метаданные из первых страниц документа."""
    prompt = (
        f"Проанализируй текст документа и извлеки метаданные. "
        f"Верни ответ СТРОГО в формате JSON, без markdown-разметки (без ```json). "
        f"Обязательные поля:\n"
        f"- title: краткое название документа (до 100 символов)\n"
        f"- discipline: название предмета (например, 'Математический анализ')\n"
        f"- teacher: ФИО преподавателя (ТОЛЬКО если это преподаватель; студента-автора "
        f"работы сюда не подставляй, иначе пустая строка '')\n"
        f"- course: номер курса (целое число от 1 до 6, если не удается определить - null)\n\n"
        f"Текст:\n{text[:3000]}"
    )
    
    try:
        content = await chat([{"role": "user", "content": prompt}], temperature=0.0)

        # Очищаем от возможной markdown-разметки
        clean_json = str(content).replace("```json", "").replace("```", "").strip()
        
        data = json.loads(clean_json)
        print(f"DEBUG: ИИ извлек метаданные: {data}")
        return data
    except Exception as e:
        print(f"Ошибка извлечения метаданных: {e}")
        return {}


# --- СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ (ВУЗ) ---
ALLOWED_DISCIPLINES = [
    "Математический анализ",
    "Линейная алгебра и геометрия",
    "Дискретная математика",
    "Теория вероятностей и математическая статистика",
    "Физика",
    "Информатика",
    "Программирование",
    "Базы данных",
    "Операционные системы",
    "Экономика",
    "История",
    "Другое" # Если предмет не подходит ни под одну категорию
]

def extract_metadata_sync(text: str, *, provider: str | None = None) -> dict:
    """Синхронный путь (Celery worker): метаданные документа.

    `provider` — явный провайдер (`gigachat` по умолчанию из `WORKER_LLM_PROVIDER`):
    фоновый массовый сбор не должен расходовать платный DeepSeek.
    """
    # Формируем список для промпта
    disciplines_str = "\n".join([f"- {d}" for d in ALLOWED_DISCIPLINES])

    prompt = (
        f"Проанализируй текст документа. Верни строго 4 строки, без лишних слов и приветствий:\n"
        f"Название: [краткое название до 100 символов]\n"
        f"Предмет: [выбери строго ОДИН из списка ниже]\n"
        f"Преподаватель: [ФИО или пусто]\n"
        f"Курс: [номер или пусто]\n\n"
        f"СПИСОК ПРЕДМЕТОВ:\n{disciplines_str}\n\n"
        f"Если ни один предмет не подходит, выбери 'Другое'. Не придумывай свои названия!\n\n"
        f"Текст:\n{text[:3000]}"
    )

    try:
        providers = [provider] if provider else None
        content_str = chat_sync(
            [{"role": "user", "content": prompt}], temperature=0.0, providers=providers
        )

        data = {}
        for line in content_str.split('\n'):
            if ':' in line:
                k, v = line.split(':', 1)
                k = k.strip().lower().replace('-', '').replace('*', '').replace('"', '').replace("'", "")
                v = v.strip()
                
                if v.lower() in ["не указано", "не указан", "пусто", "none", "null", "нет"]:
                    v = ""

                if 'название' in k: data['title'] = v
                elif 'предмет' in k or 'дисциплина' in k: data['discipline'] = v
                elif 'преподаватель' in k: data['teacher'] = v
                elif 'курс' in k: 
                    digits = ''.join(filter(str.isdigit, v))
                    if digits: data['course'] = int(digits)

        # --- ПРОВЕРКА И КОРРЕКТИРОВКА ПРЕДМЕТА ---
        if 'discipline' in data and data['discipline']:
            llm_disc = data['discipline']
            # Ищем максимально близкое совпадение из нашего списка (порог 0.4 для мягкости)
            matches = difflib.get_close_matches(llm_disc, ALLOWED_DISCIPLINES, n=1, cutoff=0.4)
            if matches:
                # Если нашли близкое (например, ИИ написал "Матан", а в списке "Математический анализ")
                data['discipline'] = matches[0]
            else:
                # Если совсем не то - ставим "Другое"
                data['discipline'] = "Другое"

        print(f"DEBUG: ИИ извлек метаданные: {data}")
        return data
    except Exception as e:
        logger.warning("Ошибка извлечения метаданных (worker): %s", e)
        return {}