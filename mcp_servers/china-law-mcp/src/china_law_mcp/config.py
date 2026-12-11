"""Where the law record lives, and which jurisdictions to serve."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_PACKAGE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLM_",
        env_file=(_PACKAGE_DIR / ".env", Path.cwd() / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    global_law_root: str = "~/.prismclaw/database/global-law"
    """The global-law clone: ``manifest.json`` at its root, ``china/jurisdiction.json`` inside."""

    acts_root: str = "~/.prismclaw/database/china-law"
    """The china-law clone, linked in as ``global-law/china/national/acts``.

    Empty means a submodule is expected at that path instead.
    """

    jurisdictions: str = "china"
    """Passed to the server as ``GLOBAL_LAW_JURISDICTIONS``; comma-separated, empty serves all."""

    citation_jurisdiction: str = "china"
    """Jurisdiction owning the deterministic Chinese citation corpus."""

    citation_corpus: str = "china/national/acts"
    """Canonical corpus prefix used by citation resolution and path validation."""

    citation_batch_limit: int = 100
    """Maximum citations processed by one resolve_citation call."""

    citation_deadline_s: float = 30.0
    """Request-local resolution budget, below the upstream 120 s tool deadline."""

    token: str = ""
    """HTTP 传输的共享 token（``CLM_TOKEN``）。留空则不校验鉴权。"""

    upstream_workers: int = 2
    """独立 stdio 上游进程数。vendor 的慢检索在单 worker 内串行，多实例才能并发。

    每个进程会维护自己的 git/标题缓存并占用较多内存；在 2g 容器上限下默认 2，
    不要再按 CPU 核数盲目调大。
    """

    @property
    def global_law_path(self) -> Path:
        return Path(self.global_law_root).expanduser().resolve()

    @property
    def acts_path(self) -> Path | None:
        return Path(self.acts_root).expanduser().resolve() if self.acts_root else None
