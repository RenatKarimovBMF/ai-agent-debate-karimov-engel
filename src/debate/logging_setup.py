from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from debate.config import LoggingConfig


class RotatingJsonlHandler(logging.Handler):
    """Structured logs: up to N files, M lines each (config.toml)."""

    def __init__(self, config: LoggingConfig, base_name: str = "debate") -> None:
        super().__init__()
        self._config = config
        self._base_name = base_name
        self._log_dir = Path(config.log_dir)
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._file_index = 0
        self._line_count = 0
        self._current_path = self._next_path()
        self._file = self._current_path.open("a", encoding="utf-8")

    def _next_path(self) -> Path:
        path = self._log_dir / f"{self._base_name}_{self._file_index:03d}.jsonl"
        self._file_index = (self._file_index + 1) % self._config.max_files
        return path

    def _rotate_if_needed(self) -> None:
        if self._line_count < self._config.max_lines_per_file:
            return
        self._file.close()
        self._line_count = 0
        self._current_path = self._next_path()
        self._file = self._current_path.open("a", encoding="utf-8")

    def emit(self, record: logging.LogRecord) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if hasattr(record, "extra_data"):
            entry["data"] = record.extra_data  # type: ignore[attr-defined]
        self._file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._file.flush()
        self._line_count += 1
        self._rotate_if_needed()

    def close(self) -> None:
        self._file.close()
        super().close()


def setup_logging(config: LoggingConfig) -> logging.Logger:
    logger = logging.getLogger("debate")
    logger.setLevel(getattr(logging, config.level.upper(), logging.INFO))
    if not logger.handlers:
        handler = RotatingJsonlHandler(config)
        logger.addHandler(handler)
    return logger
