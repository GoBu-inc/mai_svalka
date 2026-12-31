"""Тесты Milestone 2A: реформа `privacy_core`, `TeacherNameIndex`, `sanitize_code_text` и callers.

Автономный сьют без обязательной живой БД, сети, LLM и torch.
Запуск: `docker compose exec -T backend python -m tests.test_privacy_overredaction_fixes`
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import mai_common.privacy_core as privacy_core  # noqa: E402
from app.services import downloads, privacy, public_sanitize  # noqa: E402
from app.services.teacher_name_index import (  # noqa: E402
    TeacherNameIndex,
    invalidate_teacher_name_index_cache,
    set_cached_teacher_name_index,
)


def test_ingenernaya_and_non_surname_suffixes() -> None:
    samples = (
        "Инженерная и компьютерная графика",
        "Конструкторов",
        "Параметров",
        "Объектов",
        "Классов",
        "Узлов",
        "Блоков",
        "Сантиметров",
        "Транспорт Нижнего Новгорода",
        "Класс A. Конструктор",
        "Блок B. Схема",
        "Деталь Е",
        "Эпюр 1",
    )
    for sample in samples:
        assert privacy.sanitize_title(sample) == sample, f"title over-redacted: {sample!r}"
        cleaned_body = privacy.sanitize_text(sample, strict=True, body_mode=True)
        assert cleaned_body == sample, f"body over-redacted: {sample!r} -> {cleaned_body!r}"
        assert privacy.residual_pii(sample, body_mode=True) == [], f"residual_pii on {sample!r}"
        assert privacy.residual_pii(sample, body_mode=False) == [], f"residual_pii(title) on {sample!r}"


def test_scientists_designers_rulers_and_toponyms() -> None:
    preserved = (
        "Формула Циолковского К.Э.",
        "Кривые Жуковского Н.Е.",
        "Самолёт братьев Райт",
        "Диаграмма Хассе",
        "Теорема Ферма",
        "Точка Ферма",
        "Спираль Ферма",
        "Принцип наименьшего времени Ферма",
        "Алгоритм Дейкстры и алгоритм Хоара",
        "Эпоха Ивана IV и реформы Александра I",
        "Указы Петра I и манифест Екатерины II",
        "Правление Николая II и Павла I",
        "Век Людовика XIV и походы Карла XII",
        "Дмитрий Донской, Кузьма Минин и Дмитрий Пожарский",
        "Александр Суворов, Михаил Кутузов и Константин Рокоссовский",
        "Двигатель Кузнецова Н.Д. и ОКБ Антонова",
        "Вертолёт Камова и КБ Миля",
        "Самолёты Сухого, Туполева, Ильюшина, Яковлева, Микояна и Гуревича",
        "КБ Бериева, Петлякова, Мясищева, Поликарпова, Лавочкина",
        "Работы Глушко, Янгеля, Челомея, Люльки, Изотова, Климова, Швецова",
        "Сикорский, Можайский, Черемухин, Братухин, Стечкин, Микулин, Туманский",
        "Геометрия Лобачевского, законы Кеплера, дифракция Фраунгофера",
        "Нижний Новгород, Великий Новгород, Санкт-Петербург, Казань, Самара",
        "Саратов, Уфа, Пермь, Воронеж, Новосибирск, Екатеринбург",
        "Химки, Дубна, Тушино, Волоколамск, Байконур, Плесецк, Восточный",
    )
    for sample in preserved:
        cleaned = privacy.sanitize_text(sample, strict=True, body_mode=True)
        assert cleaned == sample, f"scientist/ruler/toponym damaged: {sample!r} -> {cleaned!r}"
        assert privacy.residual_pii(sample, body_mode=True) == [], f"false residual_pii: {sample!r}"

    # Многострочное окно для `Ферма` (`Теорема\nФерма`, `Точка\nФерма`)
    multi_fermat = "Великая теорема\nФерма\nТочка\nФерма"
    assert privacy.sanitize_text(multi_fermat, strict=True, body_mode=True) == multi_fermat
    assert privacy.residual_pii(multi_fermat, body_mode=True) == []

    # `student_budget` НЕ отключает защиту учёных и правителей с [IVX]+,
    # но явная студенческая строка — отключает!
    budget_block = "Выполнил:\nИванов И.И.\nЭпоха Ивана IV\nТеорема Ферма"
    cleaned_budget = privacy.sanitize_text(budget_block, strict=True, body_mode=True)
    assert "Иванов" not in cleaned_budget
    assert "Ивана IV" in cleaned_budget
    assert "Теорема Ферма" in cleaned_budget

    explicit_student = "Студент: Гаусс М8О-307Б"
    cleaned_explicit = privacy.sanitize_text(explicit_student, strict=True, body_mode=True)
    assert "Гаусс" not in cleaned_explicit and "М8О-307Б" not in cleaned_explicit


def test_teacher_lines_multicolumn_and_title_cleanup() -> None:
    # Новые маркеры преподавателей и несколько преподавателей
    t_lines = (
        "Пров. Петров П.П.",
        "Н. контр. Сидорова Е.В.",
        "Т. контр. Смирнов А.В.",
        "Утв. Кузнецов К.К.",
        "Сост. Иванова М.С.",
        "Под ред. Волкова С.Н.",
        "Лектор: Орлов Д.А.",
        "Ст. преп. Козлов Н.Н.",
        "Зав. каф. Морозов А.И.",
        "Научн. рук. Соколов В.В.",
        "Проверил: доц. Петров П.П., проф. Смирнов А.В.",
        "Автор пособия: Смирнов А.В.",
    )
    for line in t_lines:
        assert privacy.sanitize_text(line, strict=True, body_mode=True) == line, line
        assert privacy.residual_pii(line, body_mode=True) == [], line

    # `автор` удалён из _STUDENT_LABEL_RE
    author_line = "Автор учебника: доктор технических наук"
    assert privacy.sanitize_text(author_line, strict=True, body_mode=True) == author_line

    # Многоколоночная строка: слева студент -> скрыть, справа преподаватель -> сохранить
    multicol = "Выполнил: Иванов И.И.    Проверил: Петров П.П."
    cleaned_mc = privacy.sanitize_text(multicol, strict=True, body_mode=True)
    assert "Иванов" not in cleaned_mc, cleaned_mc
    assert "Проверил: Петров П.П." in cleaned_mc, cleaned_mc
    assert privacy.residual_pii(cleaned_mc, body_mode=True) == []

    multicol2 = "Разраб. Сидоров А.А.    Пров. Смирнов В.В."
    cleaned_mc2 = privacy.sanitize_text(multicol2, strict=True, body_mode=True)
    assert "Сидоров" not in cleaned_mc2, cleaned_mc2
    assert "Пров. Смирнов В.В." in cleaned_mc2, cleaned_mc2

    # Чистка заголовков: МАИ, гр. 30-109Б, //, ||, препода зовут
    assert privacy.sanitize_title("Лабораторная работа, МАИ, гр. 30-109Б") == "Лабораторная работа"
    assert privacy.sanitize_title("Конспект // Лекция 1 || Часть 2") == "Конспект Лекция 1 Часть 2"
    assert privacy.sanitize_title("Вопросы к экзамену, препода зовут") == "Вопросы к экзамену"
    assert "30-" not in privacy.sanitize_title("МАИ, гр. 30-109Б")


def test_code_sanitizer() -> None:
    cpp_code = (
        "// Выполнил: Иванов И.И., гр. М8О-211Б-23\n"
        "// Автор: Петров П.П.\n"
        "/// @brief Вычисление Транспорт Нижнего Новгорода\n"
        "/// @tparam T тип Конструкторов и Параметров\n"
        "/// @param cfg конфигурация\n"
        "/// @retval 0 успех\n"
        "/// @details @todo оптимизировать\n"
        "/// @note класс A. Конструктор\n"
        "/// @warning не удалять @return\n"
        "@Override\n"
        "int main() {\n"
        '    const char* path = "C:\\\\Users\\\\ivanov\\\\lab.cpp";\n'
        '    const char* home = "/home/ivanov/work/main.py";\n'
        '    const char* key = "sk-proj-abcdefghijklmnopqrstuvwxyz1234";\n'
        '    const char* mail = "ivanov@gmail.com";\n'
        '    const char* tg = "@ivanov_student";\n'
        "    return 0;\n"
        "}\n"
    )
    cleaned = privacy.sanitize_code_text(cpp_code, owner_login="ivanov_dev", repo_name="mai-oop")
    for keep in (
        "@brief", "@tparam", "@param", "@retval", "@details", "@todo", "@note",
        "@warning", "@return", "@Override", "Транспорт Нижнего Новгорода",
        "Конструкторов", "Параметров", "класс A. Конструктор", "    return 0;",
    ):
        assert keep in cleaned, f"lost {keep!r} in code:\n{cleaned}"
    for secret in ("Иванов", "Петров", "М8О-211Б-23", "Users\\ivanov", "/home/ivanov", "sk-proj-", "ivanov@gmail.com", "@ivanov_student"):
        assert secret not in cleaned, f"leaked {secret!r} in code:\n{cleaned}"
    assert privacy_core.residual_code_pii(cleaned, owner_login="ivanov_dev", repo_name="mai-oop") == []


def test_teacher_name_index_and_callers() -> None:
    idx = TeacherNameIndex.from_names(
        [
            "Волков Сергей Николаевич",
            "Ушаков Игорь Владимирович",
            "Смирнова Елена Викторовна",
        ]
    )
    try:
        set_cached_teacher_name_index(idx, ttl_sec=300.0)

        # Защита ФИО преподавателя в тексте, Vision summary, маркере и downloads
        text_ok = "Конспект лекций. Преподаватель не указан: Волков С.Н. и Смирнова Е.В."
        res_ok = privacy.sanitize_text(
            text_ok,
            strict=True,
            body_mode=True,
            context=privacy.SanitizeContext(body_mode=True, protected_teachers=idx),
        )
        assert "Волков С.Н." in res_ok and "Смирнова Е.В." in res_ok, res_ok

        # Одиночная фамилия `Волков` или несовпадающие инициалы `Волков А.Б.` или на студенческой строке -> скрывается
        student_line = "Выполнил: Волков С.Н., гр. М8О-211Б-23"
        res_st = privacy.sanitize_text(
            student_line,
            strict=True,
            body_mode=True,
            context=privacy.SanitizeContext(body_mode=True, protected_teachers=idx),
        )
        assert "Волков" not in res_st, res_st

        assert not idx.is_protected_teacher("Волков")
        assert not idx.is_protected_teacher("Волков А.Б.")
        assert not idx.is_protected_teacher("Студент: Волков С.Н.")
        assert not idx.is_protected_teacher("Разраб. Волков С.Н.")
        assert not idx.is_protected_teacher("гр. М8О-211Б Волков С.Н.")
        assert idx.is_protected_teacher("Волков С.Н.")
        assert idx.is_protected_teacher("Волкова С.Н.")
        assert idx.is_protected_teacher("Волков Сергей Николаевич")

        # public_sanitize: sanitize_vision_summary и _sanitize_vision_marker_body
        vis_ok = public_sanitize.sanitize_vision_summary(
            "Лекция по теме Инженерная и компьютерная графика, лектор Волков С.Н., теорема Ферма",
            teacher_index=idx,
        )
        assert vis_ok is not None
        assert "Инженерная и компьютерная графика" in vis_ok
        assert "Волков С.Н." in vis_ok
        assert "Ферма" in vis_ok

        err_msg = public_sanitize.sanitize_public_error_message(
            "[Vision: Транспорт Нижнего Новгорода, Волков С.Н., студент Иванов И.И.]",
            status="ready",
        )
        assert err_msg is not None
        assert "Транспорт Нижнего Новгорода" in err_msg
        assert "Волков С.Н." in err_msg
        assert "Иванов" not in err_msg

        # downloads._strip_explicit_pii_only
        dl = downloads._strip_explicit_pii_only(
            "Инженерная и компьютерная графика Волков С.Н. Теорема Ферма Иванов И.И.",
            teacher_index=idx,
        )
        assert "Инженерная и компьютерная графика" in dl
        assert "Волков С.Н." in dl
        assert "Ферма" in dl
        assert "Иванов" not in dl
    finally:
        invalidate_teacher_name_index_cache()


def test_phase2_critic_regressions() -> None:
    # BUG-P2-04: AWS access keys + escaped Windows paths inside C++/Python/JSON literals
    aws_sample = "aws_key = 'AKIAIOSFODNN7EXAMPLE'; temp = 'ASIA1234567890ABCDEF'"
    assert "secret" in privacy.residual_pii(aws_sample, body_mode=True)
    cleaned_aws = privacy.sanitize_code_text(aws_sample)
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned_aws and "ASIA1234567890ABCDEF" not in cleaned_aws
    assert "secret" in privacy_core.residual_code_pii(aws_sample)

    escaped_path = 'const char* p = "C:\\\\Users\\\\petrov\\\\labs\\\\main.cpp";'
    assert "local_path" in privacy.residual_pii(escaped_path, body_mode=True)
    assert "local_path" in privacy_core.residual_code_pii(escaped_path)
    cleaned_path = privacy.sanitize_code_text(escaped_path)
    assert "petrov" not in cleaned_path

    # BUG-P2-05: CODE_AT_TOKENS preserved in sanitize_text(body_mode=True, strict=True) & sanitize_title
    dox = "@tparam x Параметров"
    assert privacy.sanitize_text(dox, strict=True, body_mode=True) == dox
    assert privacy.residual_pii(dox, body_mode=True) == []
    assert privacy.sanitize_title(dox) == dox
    for tag in ("@retval", "@details", "@todo", "@brief", "@param", "@return", "@note", "@warning", "@Override"):
        s_tag = f"{tag} Конструкторов"
        assert privacy.sanitize_text(s_tag, strict=True, body_mode=True) == s_tag, s_tag
        assert privacy.residual_pii(s_tag, body_mode=True) == [], s_tag

    # BUG-P2-06: multi-line `Малая теорема\nФерма:`, `гр. 30-`, start `препода зовут`, single-space multicolumn
    fermat_colon = "Малая теорема\nФерма:"
    assert privacy.sanitize_text(fermat_colon, strict=True, body_mode=True) == fermat_colon
    assert privacy.residual_pii(fermat_colon, body_mode=True) == []

    assert "group" in privacy.residual_pii("гр. 30-", body_mode=True)
    cleaned_gr = privacy.sanitize_text("Лабораторная работа, МАИ, гр. 30-", strict=True, body_mode=True)
    assert "30-" not in cleaned_gr, cleaned_gr
    assert "30-" not in privacy.sanitize_title("Лабораторная работа, МАИ, гр. 30-")

    assert privacy.sanitize_title("препода зовут") == "Учебный материал"
    assert privacy.sanitize_title("препода зовут Иван Петрович") == "Учебный материал"

    mc_single = "Выполнил: Иванов И.И. Проверил: Петров П.П."
    cleaned_mc_single = privacy.sanitize_text(mc_single, strict=True, body_mode=True)
    assert "Иванов" not in cleaned_mc_single, cleaned_mc_single
    assert "Проверил: Петров П.П." in cleaned_mc_single, cleaned_mc_single
    assert privacy.residual_pii(cleaned_mc_single, body_mode=True) == []

    # BUG-P2-07: TeacherNameIndex academic prefixes + First Patronymic Surname + worker_moderation._sanitize_vision_text
    from app import worker_moderation

    idx = TeacherNameIndex.from_names(
        [
            "доц. к.т.н. Иван Сергеевич Волков",
            "ст. преп. д.т.н. Смирнова Е.В.",
        ]
    )
    try:
        set_cached_teacher_name_index(idx, ttl_sec=300.0)
        assert idx.is_protected_teacher("Волков И.С.")
        assert idx.is_protected_teacher("Иван Сергеевич Волков")
        assert idx.is_protected_teacher("Смирнова Е.В.")
        assert not idx.is_protected_teacher("Волков А.Б.")
        assert not idx.is_protected_teacher("Волков")

        vt, vs = worker_moderation._sanitize_vision_text(
            "Транспорт Нижнего Новгорода",
            "Лекции Волкова И.С. и теорема Ферма; студент Иванов И.И.",
            student_source=True,
        )
        assert "Транспорт Нижнего Новгорода" in vt, vt
        assert "Волкова И.С." in vs and "Ферма" in vs and "Иванов" not in vs, vs
    finally:
        invalidate_teacher_name_index_cache()


def main() -> int:
    checks = [
        ("ingenernaya_and_non_surname_suffixes", test_ingenernaya_and_non_surname_suffixes),
        ("scientists_designers_rulers_and_toponyms", test_scientists_designers_rulers_and_toponyms),
        ("teacher_lines_multicolumn_and_title_cleanup", test_teacher_lines_multicolumn_and_title_cleanup),
        ("code_sanitizer", test_code_sanitizer),
        ("teacher_name_index_and_callers", test_teacher_name_index_and_callers),
        ("phase2_critic_regressions", test_phase2_critic_regressions),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks) - failed}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
