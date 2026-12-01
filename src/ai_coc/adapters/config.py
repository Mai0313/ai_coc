"""The one settings file every command reads."""

from __future__ import annotations

import os
import json
from pathlib import Path

from pydantic import Field, BaseModel

from ai_coc.models import AppConfig, GeminiSetting
from ai_coc.constants import input_root

# Development fallback for a machine with no key saved yet. Never written to,
# and always outranked by a key saved in the settings file.
ENV_VAR = "GEMINI_API_KEY"
DOTENV_PATH = Path(".env")


def dotenv_value(name: str, path: Path = DOTENV_PATH) -> str:
    """One value out of a .env file, so a checkout can run without saving a key first."""
    if not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator and key.strip() == name:
            # Quoting a value is ordinary .env syntax, and the quotes are not
            # part of the key: left on, they only surface as a failed request.
            return value.strip().strip("\"'")
    return ""


def gemini_key(setting: GeminiSetting) -> str:
    """The tier's saved key, or the development fallback when nothing has been saved."""
    return setting.api_key or os.environ.get(ENV_VAR, "") or dotenv_value(ENV_VAR)


class ConfigStore(BaseModel):
    path: Path = Field(default_factory=lambda: input_root() / "config.json")

    def load(self, *, rewrite: bool = True) -> AppConfig:
        """The saved settings, or the defaults where nothing has been saved yet.

        A file that will not parse raises rather than falling back to the
        defaults: those defaults mean "attack anything, stop at nothing", and
        arriving at them because a comma was typed wrong is exactly the silent
        failure this file exists to close.

        **A file holding anything the model no longer reads is rewritten to what
        it does.** Pydantic ignores an unknown key, which keeps an upgrade from
        failing and leaves the key sitting there looking like a setting still
        being honoured — `timings` stayed in every existing file for a release
        after every clock moved onto the plan, so a user editing 大守護者's
        thirty seconds would have been editing nothing at all. The same pass
        fills in a key the file never had, which is what makes it readable as a
        statement of what this run will do rather than of what was saved once.

        `rewrite=False` reads without writing, for a command that touches no
        emulator and may run beside a loop on another build's shape of the file.
        """
        if not self.path.is_file():
            return AppConfig()
        raw = self.path.read_text(encoding="utf-8")
        config = AppConfig.model_validate_json(raw)
        if rewrite and json.loads(raw) != json.loads(config.model_dump_json()):
            self.save(config)
        return config

    def save(self, config: AppConfig) -> None:
        """Replace the file rather than rewrite it, so no reader sees it half-built.

        The same reasoning as `_write_state`: `write_text` truncates before it
        writes, and every `commands.*` that farms or spends reads this file,
        from more than one process at a time. A read landing in that gap gets
        zero bytes, which `load` answers with a `ValidationError` on a file that
        was never broken, and `load` raises by design, so that ends the run.

        The scratch name carries this process's pid because the writers really
        are concurrent: `load` itself rewrites a file whose keys have moved, so
        two commands started together are two writers.
        """
        scratch = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        scratch.write_text(config.model_dump_json(indent=2), encoding="utf-8")
        os.replace(scratch, self.path)
