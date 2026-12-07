"""Flat key/value translations. Bundled files are immutable; overrides live in the data dir."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Optional

from flask import g, has_request_context

BUNDLED_DIR = Path(__file__).parent / "locales"
DEFAULT_LOCALE = "en"
_CODE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


PLACEHOLDER = re.compile(r"\{([a-zA-Z_]+)\}")
MAX_VALUE = 2000


def valid_code(code: str) -> bool:
    return bool(_CODE_RE.match(code))


class Translator:
    def __init__(self, override_dir: Optional[Path] = None):
        self.override_dir = override_dir
        self.bundled: dict[str, dict[str, str]] = {}
        for path in sorted(BUNDLED_DIR.glob("*.json")):
            if _CODE_RE.match(path.stem):
                self.bundled[path.stem] = self._load(path)
        self.catalogs: dict[str, dict[str, str]] = {}
        self._stamp = None
        self.refresh(force=True)

    def _dir_stamp(self):
        """Changes whenever an override file is added, removed or edited."""
        if not self.override_dir:
            return 0
        try:
            stamp = [self.override_dir.stat().st_mtime_ns]
            for entry in os.scandir(self.override_dir):
                if entry.name.endswith(".json"):
                    stamp.append((entry.name, entry.stat().st_mtime_ns, entry.stat().st_size))
            return tuple(sorted(stamp, key=str))
        except OSError:
            return 0

    def refresh(self, force: bool = False) -> None:
        """Pick up edits made in the browser, in this process or another worker."""
        stamp = self._dir_stamp()
        if not force and stamp == self._stamp:
            return
        catalogs = {code: dict(values) for code, values in self.bundled.items()}
        if self.override_dir and self.override_dir.is_dir():
            for path in sorted(self.override_dir.glob("*.json")):
                if _CODE_RE.match(path.stem):
                    try:
                        catalogs.setdefault(path.stem, {}).update(self._load(path))
                    except (OSError, ValueError):
                        continue
        self.catalogs, self._stamp = catalogs, stamp

    def overrides(self, code: str) -> dict[str, str]:
        path = self.override_dir / f"{code}.json" if self.override_dir else None
        if not valid_code(code) or path is None or not path.is_file():
            return {}
        try:
            return self._load(path)
        except (OSError, ValueError):
            return {}

    def check_value(self, key: str, value: str) -> Optional[str]:
        """Return a problem code, or None. Placeholders must exist in the English text,
        so a translation can never ask for a value the page does not supply."""
        english = self.bundled.get(DEFAULT_LOCALE, {})
        if key != "_name" and key not in english:
            return "unknown_key"
        if not isinstance(value, str) or len(value) > MAX_VALUE or any(ord(c) < 32 and c not in "\n\t" for c in value):
            return "bad_value"
        if key != "_name" and not set(PLACEHOLDER.findall(value)) <= set(PLACEHOLDER.findall(english[key])):
            return "bad_placeholder"
        if "{" in PLACEHOLDER.sub("", value) or "}" in PLACEHOLDER.sub("", value):
            return "bad_placeholder"  # a brace that is not exactly {word}
        return None

    def save_overrides(self, code: str, values: dict[str, str]) -> None:
        """Replace a locale's override file atomically. Empty values are dropped, which
        falls back to the bundled text (or English)."""
        if not valid_code(code) or self.override_dir is None:
            raise ValueError("bad locale code")
        self.override_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        cleaned = {k: v for k, v in sorted(values.items()) if v != ""}
        target = self.override_dir / f"{code}.json"
        tmp = self.override_dir / f".{code}.tmp"
        tmp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(target)
        self.refresh(force=True)

    def remove_locale(self, code: str) -> bool:
        """Only languages added in the browser can be removed; bundled ones lose their edits."""
        if not valid_code(code) or self.override_dir is None:
            return False
        (self.override_dir / f"{code}.json").unlink(missing_ok=True)
        self.refresh(force=True)
        return code not in self.bundled

    def completeness(self, code: str) -> tuple[int, int]:
        english = [k for k in self.bundled.get(DEFAULT_LOCALE, {}) if k != "_name"]
        have = self.catalogs.get(code, {})
        return sum(1 for k in english if k in have), len(english)

    @staticmethod
    def _load(path: Path) -> dict[str, str]:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    @property
    def locales(self) -> list[str]:
        return sorted(self.catalogs)

    def name(self, code: str) -> str:
        return self.catalogs.get(code, {}).get("_name", code)

    def translate(self, locale: str, key: str, **params) -> str:
        """Look a text up and fill in {word} placeholders by plain substitution. No format
        mini-language is involved, so a translation cannot reach attributes or pad output."""
        text = self.catalogs.get(locale, {}).get(key)
        if text is None:
            text = self.catalogs.get(DEFAULT_LOCALE, {}).get(key, key)
        if params:
            return PLACEHOLDER.sub(lambda m: str(params[m.group(1)]) if m.group(1) in params else m.group(0), text)
        return text

    def pick(self, *candidates: Optional[str]) -> str:
        for code in candidates:
            if code and code in self.catalogs:
                return code
            if code and code.split("-")[0] in self.catalogs:
                return code.split("-")[0]
        return DEFAULT_LOCALE


def current_locale() -> str:
    if has_request_context():
        return g.get("locale", DEFAULT_LOCALE)
    return DEFAULT_LOCALE
