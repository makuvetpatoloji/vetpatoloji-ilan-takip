from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from ..config import Config
    from ..extract import Doc
    from ..net import Http
    from ..ocr import Ocr
    from ..state import State


class SourceError(Exception):
    """Kaynağın kendisi okunamadı (liste/dizin sayfası). Sağlık uyarısını tetikler."""


@dataclass
class Candidate:
    key: str  # durum dosyasındaki benzersiz anahtar (ör. rg:20261207-4-5)
    source: str  # görünen kaynak adı
    url: str
    fetch: Callable[[], "Doc"]
    title: str = ""
    published: str | None = None  # ISO tarih
    kesin_only: bool = False
    meta: dict = field(default_factory=dict)


@dataclass
class Context:
    now: datetime
    first_run: bool
    cfg: "Config"
    state: "State"
    http: "Http"
    ocr: "Ocr"
    log: logging.Logger
    warnings: list[str] = field(default_factory=list)
    deadline: float = 0.0  # time.monotonic() sınırı; 0 = sınırsız

    def out_of_time(self) -> bool:
        import time

        return bool(self.deadline) and time.monotonic() > self.deadline
