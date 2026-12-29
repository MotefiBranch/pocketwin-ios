"""Shared result types for forum source adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class RawThread:
    source: str
    url: str
    title: str
    developer: str = ""
    version: str = ""
    updated: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Resolution:
    """Result of looking a game up on one source."""

    source: str
    matched: bool = False
    url: Optional[str] = None
    confidence: float = 0.0
    thread: Optional[RawThread] = None
    alternatives: list[dict] = field(default_factory=list)
    error: Optional[str] = None
    needs_auth: bool = False
