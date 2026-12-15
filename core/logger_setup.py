# core/logger_setup.py
"""Единый RunContext на запуск: run.log + ролевые логи + JSONL-трейс."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


class RunLogPaths:
    """Пути артефактов одного запуска: логи, JSONL-трейс и каталог бэкапов."""

    def __init__(self, run_dir: Path) -> None:
        """Инициализирует пути внутри каталога запуска.

        Args:
            run_dir: Каталог конкретного запуска.
        """
        self.run_dir: Path = run_dir
        self.run_log: Path = run_dir / "run.log"
        self.jsonl_path: Path = run_dir / "structured_trace.jsonl"
        self.backups_dir: Path = run_dir / "backups"
        self.agent_logs: dict[str, Path] = {}


def _formatter() -> logging.Formatter:
    """Создаёт форматтер с временем, ролью/моделью и уровнем.

    Returns:
        Настроенный ``logging.Formatter``.
    """
    fmt = "[%(asctime)s.%(msecs)03d] [%(role)s/%(model)s] [%(levelname)s] %(message)s"
    return logging.Formatter(fmt=fmt, datefmt="%Y-%m-%d %H:%M:%S")


class _RoleModelFilter(logging.Filter):
    """Подставляет ``role``/``model`` в записи логов, если их нет."""

    def __init__(self, role: str, model: str) -> None:
        """Запоминает роль и модель для подстановки.

        Args:
            role: Роль компонента (например, ``api``).
            model: Имя модели/компонента для логов.
        """
        super().__init__()
        self._role = role
        self._model = model

    def filter(self, record: logging.LogRecord) -> bool:
        """Дополняет запись полями ``role`` и ``model``.

        Args:
            record: Запись лога.

        Returns:
            Всегда ``True`` — запись не отбрасывается.
        """
        if not hasattr(record, "role"):
            record.role = self._role  # type: ignore[attr-defined]
        if not hasattr(record, "model"):
            record.model = self._model  # type: ignore[attr-defined]
        return True


def create_run_directory(base_log_dir: Path) -> RunLogPaths:
    """Создаёт уникальный каталог запуска с отметкой времени.

    Args:
        base_log_dir: Базовая директория для логов.

    Returns:
        ``RunLogPaths`` с путями внутри нового каталога.
    """
    dt = datetime.now()
    run_dir = base_log_dir / f"run_{dt:%Y-%m-%d_%H-%M-%S}_{dt.microsecond // 1000:03d}"
    run_dir.mkdir(parents=True, exist_ok=True)
    return RunLogPaths(run_dir)


def setup_agent_logger(
    name: str,
    role: str,
    model: str,
    run_paths: RunLogPaths,
    level: str = "DEBUG",
) -> logging.Logger:
    """Настраивает логгер с файловыми и консольным обработчиками.

    Пишет в общий ``run.log`` и отдельный ``<name>.log``, подставляет
    ``role``/``model`` в формат строки. При повторном вызове закрывает и очищает
    старые обработчики, чтобы избежать дублей строк и утечки дескрипторов.

    Args:
        name: Имя логгера и файла ``<name>.log``.
        role: Роль компонента для логов.
        model: Имя модели/компонента для логов.
        run_paths: Пути текущего запуска.
        level: Уровень логирования в консоль.

    Returns:
        Настроенный ``logging.Logger`` с привязанными ``run_paths``.
    """
    run_handler = logging.FileHandler(run_paths.run_log, encoding="utf-8")
    run_handler.setLevel(logging.DEBUG)
    run_handler.setFormatter(_formatter())

    agent_log = run_paths.run_dir / f"{name}.log"
    run_paths.agent_logs[name] = agent_log
    agent_handler = logging.FileHandler(agent_log, encoding="utf-8")
    agent_handler.setLevel(logging.DEBUG)
    agent_handler.setFormatter(_formatter())

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, level.upper(), logging.DEBUG))
    console.setFormatter(_formatter())

    logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    # Повторный setup: закрываем старые хендлеры (утечка FD + дубли строк)
    for h in logger.handlers:
        h.close()
    logger.handlers.clear()
    logger.addHandler(run_handler)
    logger.addHandler(agent_handler)
    logger.addHandler(console)
    logger.propagate = False

    role_filter = _RoleModelFilter(role, model)
    for h in logger.handlers:
        h.addFilter(role_filter)

    logger.run_paths = run_paths  # type: ignore[attr-defined]
    return logger


def emit_structured_event(
    logger: logging.Logger,
    event_type: str,
    role: str,
    model: str,
    success: bool,
    tokens_used: Optional[dict[str, int]] = None,
    **extra: Any,
) -> None:
    """Дописывает событие в JSONL-трейс запуска.

    Ничего не делает, если логгеру не привязаны пути запуска (он создан не через
    ``setup_agent_logger``).

    Args:
        logger: Логгер, полученный из ``setup_agent_logger``.
        event_type: Тип события (например, ``analyze``).
        role: Роль компонента.
        model: Имя использованной модели.
        success: Признак успешности операции.
        tokens_used: Необязательная статистика токенов.
        **extra: Дополнительные поля, добавляемые в запись события.
    """
    run_paths: Optional[RunLogPaths] = getattr(logger, "run_paths", None)
    if run_paths is None:
        return
    record: dict[str, Any] = {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "event": event_type,
        "role": role,
        "model": model,
        "success": success,
        "tokens_used": tokens_used,
    }
    record.update(extra)
    try:
        with run_paths.jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError as e:
        logger.warning("Не удалось записать JSONL-событие: %s", e)
