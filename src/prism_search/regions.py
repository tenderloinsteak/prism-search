"""Declarative Region Pack loader, URL rewriter, and live clock context."""

from __future__ import annotations

import datetime as dt
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field

from prism_search.contracts import NowContext

REGIONS_DIR = Path(__file__).resolve().parent / "regions"


class UrlRewriteRule(BaseModel):
    match: str
    replace: str | None = None
    keep: bool = False
    reason: str = ""


class RegionPack(BaseModel):
    code: str
    name: str
    timezone: str = "UTC"
    default_langs: list[str] = Field(default_factory=lambda: ["en"])
    date_order: Literal["YMD", "MDY", "DMY"] = "YMD"
    official_domain_suffixes: list[str] = Field(default_factory=list)
    providers: dict[str, list[str]] = Field(default_factory=dict)
    url_rewrites: list[UrlRewriteRule] = Field(default_factory=list)
    gnews_params: dict[str, str] = Field(default_factory=dict)
    bing_params: dict[str, str] = Field(default_factory=dict)

    def rewrite_url(self, url: str) -> str:
        """Apply declarative regional URL rewrites (e.g., desktop Naver Blog -> mobile)."""
        for rule in self.url_rewrites:
            pattern = re.compile(rule.match)
            if pattern.search(url):
                if rule.keep or rule.replace is None:
                    return url
                return pattern.sub(rule.replace, url, count=1)
        return url

    def is_official_host(self, host: str) -> bool:
        h = host.lower().rstrip(".")
        return any(h.endswith(suffix.lower()) for suffix in self.official_domain_suffixes)

    def now_context(self, now_utc: dt.datetime | None = None) -> NowContext:
        tz = ZoneInfo(self.timezone)
        current = (now_utc or dt.datetime.now(dt.UTC)).astimezone(tz)
        quarter = (current.month - 1) // 3 + 1
        return NowContext(
            iso_date=current.strftime("%Y-%m-%d"),
            iso_datetime=current.isoformat(timespec="seconds"),
            year=current.year,
            month=current.month,
            day=current.day,
            quarter=quarter,
            day_of_week=current.strftime("%A"),
            timezone=self.timezone,
            region=self.code,
            date_order=self.date_order,
        )


def list_region_codes(regions_dir: Path = REGIONS_DIR) -> list[str]:
    if not regions_dir.exists():
        return []
    return sorted(p.stem.lower() for p in regions_dir.glob("*.yaml"))


@lru_cache(maxsize=32)
def load_region_pack(code: str = "global", regions_dir: Path = REGIONS_DIR) -> RegionPack:
    normalized = (code or "global").strip().lower()
    aliases = {
        "ko": "kr",
        "ko-kr": "kr",
        "en-us": "us",
        "ja": "jp",
        "ja-jp": "jp",
        "de": "eu",
        "fr": "eu",
        "uk": "eu",
        "gb": "eu",
    }
    target = aliases.get(normalized, normalized)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", target):
        target = "global"
    path = regions_dir / f"{target}.yaml"
    if not path.exists():
        path = regions_dir / "global.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return RegionPack.model_validate(data)


def detect_region_from_text(text: str, explicit_region: str | None = None) -> RegionPack:
    """Detect the best RegionPack from explicit hint or script heuristics."""
    if explicit_region and explicit_region.strip().lower() != "auto":
        return load_region_pack(explicit_region)
    if re.search(r"[\uac00-\ud7a3]", text):
        return load_region_pack("kr")
    if re.search(r"[\u3040-\u30ff]", text):
        return load_region_pack("jp")
    return load_region_pack("us")
