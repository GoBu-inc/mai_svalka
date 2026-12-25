"""Слой доступа к данным (SQLAlchemy / PostgreSQL / Redis) — W5-02 / P2-03.

Роутеры (`app/routers/*.py`) не выполняют SQL и не обращаются к MinIO/Redis/Celery
напрямую: вся работа с хранилищами сосредоточена в `repositories/` и `services/`.
"""
