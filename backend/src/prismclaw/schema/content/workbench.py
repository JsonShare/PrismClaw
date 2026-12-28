"""工作台元数据信封契约（跨域通用，L0 领域模型）。

``workbench-data.json`` 的顶层结构由本模块统一裁决：核心只校验信封字段与
``data`` 的容器形态（object + 保留字段 ``data.schemaVersion`` 为 int），
``data`` 内部字段归各业务域。读写/锁/扫描在 ``infra/workbench_store.py``。

只依赖 pydantic + stdlib（import-linter c1：schema 不得依赖上层）。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

ENVELOPE_SCHEMA_VERSION = 1
#: 核心兜底上限；域可收窄（legal 64）。
ENVELOPE_NAME_MAX = 200
#: ``data`` 序列化上限（写时守卫，防把正文塞进元数据）；域可在 domains.yaml 覆盖。
ENVELOPE_DATA_MAX_BYTES = 256 * 1024

_DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]*$")

# 稳定错误码（前端按 code 分支，禁止改字面量）。
ENVELOPE_INVALID = "ENVELOPE_INVALID"
ENVELOPE_DATA_TOO_LARGE = "ENVELOPE_DATA_TOO_LARGE"
ENVELOPE_CORRUPT_JSON = "ENVELOPE_CORRUPT_JSON"
WORKSPACE_ID_INVALID = "WORKSPACE_ID_INVALID"
WORKSPACE_NOT_FOUND = "WORKSPACE_NOT_FOUND"
ENVELOPE_ID_MISMATCH = "ENVELOPE_ID_MISMATCH"
ENVELOPE_DOMAIN_INVALID = "ENVELOPE_DOMAIN_INVALID"
ENVELOPE_FUTURE_VERSION = "ENVELOPE_FUTURE_VERSION"
ENVELOPE_DOMAIN_CONFLICT = "ENVELOPE_DOMAIN_CONFLICT"
ENVELOPE_DATA_VERSION_CONFLICT = "ENVELOPE_DATA_VERSION_CONFLICT"
ENVELOPE_ARCHIVED = "ENVELOPE_ARCHIVED"
#: 该域由自有后端深管（domain manifest 声明关闭核心 PUT 通道），通用受控写入拒绝。
ENVELOPE_DOMAIN_MANAGED = "ENVELOPE_DOMAIN_MANAGED"


class EnvelopeValidationError(ValueError):
    """信封校验失败；``code`` 为稳定错误码，``message`` 为可读原因。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class WorkbenchEnvelope(BaseModel):
    """跨域工作台元数据信封。

    ``extra="allow"``：未知信封字段原样保留（向前兼容），写路径必须用
    ``model_dump()`` 序列化，禁止字段重建丢 extras。
    """

    model_config = ConfigDict(extra="allow")

    schemaVersion: int = ENVELOPE_SCHEMA_VERSION
    id: str
    domain: str
    name: str
    status: Literal["active", "archived"] = "active"
    owner: str = ""
    createdAt: str = ""
    updatedAt: str = ""
    archivedAt: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(str(part) for part in err.get("loc", ()))
    msg = str(err.get("msg", "invalid"))
    return f"{loc}: {msg}" if loc else msg


def _has_control_char(text: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in text)


def is_valid_domain(value: object) -> bool:
    """``domain`` 是否满足核心格式约束（``^[a-z][a-z0-9_]*$``）。"""
    return isinstance(value, str) and bool(_DOMAIN_RE.fullmatch(value))


def validate_envelope(
    raw: Mapping[str, Any],
    *,
    data_max_bytes: int | None = None,
) -> WorkbenchEnvelope:
    """校验信封并返回模型；失败抛 :class:`EnvelopeValidationError`。

    ``data_max_bytes`` 为 ``None`` 时跳过 ``data`` 体积检查——体积是**写时守卫**
    （各域上限可不同，读路径不能因默认上限把合法的大 data 误判为 corrupt）。
    """
    if not isinstance(raw, Mapping):
        raise EnvelopeValidationError(ENVELOPE_INVALID, "envelope must be a JSON object")
    # schemaVersion 必须严格是 int（pydantic lax 会把 "2"/2.0/True 强转成 int，
    # 从而绕过 is_future_envelope 的只读保护）；缺失按默认版本处理。
    if "schemaVersion" in raw:
        version = raw["schemaVersion"]
        if not isinstance(version, int) or isinstance(version, bool):
            raise EnvelopeValidationError(ENVELOPE_INVALID, "schemaVersion must be an integer")
    try:
        env = WorkbenchEnvelope.model_validate(dict(raw))
    except ValidationError as exc:
        raise EnvelopeValidationError(ENVELOPE_INVALID, _first_error(exc)) from exc

    if not env.id.strip():
        raise EnvelopeValidationError(ENVELOPE_INVALID, "id must not be empty")
    if not is_valid_domain(env.domain):
        raise EnvelopeValidationError(ENVELOPE_INVALID, "domain must match ^[a-z][a-z0-9_]*$")
    if env.schemaVersion < 1:
        raise EnvelopeValidationError(ENVELOPE_INVALID, "schemaVersion must be >= 1")

    # name：strip 后非空 + 长度上限 + 拒绝控制字符（Cc）；允许任意可打印字符。
    # 业务命名约束（如 legal 的字符白名单）由域侧收窄，核心不替域做业务裁决。
    name = env.name.strip()
    if not name:
        raise EnvelopeValidationError(ENVELOPE_INVALID, "name must not be empty")
    if len(name) > ENVELOPE_NAME_MAX:
        raise EnvelopeValidationError(ENVELOPE_INVALID, f"name too long (max {ENVELOPE_NAME_MAX})")
    if _has_control_char(env.name):
        raise EnvelopeValidationError(ENVELOPE_INVALID, "name contains control characters")

    if "schemaVersion" in env.data:
        data_version = env.data["schemaVersion"]
        if not isinstance(data_version, int) or isinstance(data_version, bool):
            raise EnvelopeValidationError(ENVELOPE_INVALID, "data.schemaVersion must be an integer")

    if data_max_bytes is not None:
        size = len(json.dumps(env.data, ensure_ascii=False).encode("utf-8"))
        if size > data_max_bytes:
            raise EnvelopeValidationError(
                ENVELOPE_DATA_TOO_LARGE,
                f"data too large ({size} bytes, max {data_max_bytes})",
            )
    return env


def is_future_envelope(raw: Mapping[str, Any]) -> bool:
    """原始信封的 ``schemaVersion`` 是否高于当前核心版本（只读展示，不迁移不覆盖）。"""
    version = raw.get("schemaVersion")
    return (
        isinstance(version, int)
        and not isinstance(version, bool)
        and (version > ENVELOPE_SCHEMA_VERSION)
    )


#: 信封迁移链注册表：``{from_version: fn}``，读时链式升级。当前只有 v1（无迁移）。
_MIGRATIONS: dict[int, Callable[[Mapping[str, Any]], Mapping[str, Any]]] = {}


def migrate_envelope(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """把旧版本信封链式升级到当前版本；无迁移函数时原样返回。

    迁移函数必须返回 Mapping 且把 ``schemaVersion`` 严格递增，否则抛
    :class:`EnvelopeValidationError`（防注册表写错导致死循环）。
    """
    current = raw
    while True:
        version = current.get("schemaVersion", ENVELOPE_SCHEMA_VERSION)
        if not isinstance(version, int) or isinstance(version, bool):
            return current
        fn = _MIGRATIONS.get(version)
        if fn is None:
            return current
        upgraded = fn(current)
        if upgraded is current:
            return current
        if not isinstance(upgraded, Mapping):
            raise EnvelopeValidationError(
                ENVELOPE_INVALID, f"migration from v{version} must return a mapping"
            )
        next_version = upgraded.get("schemaVersion")
        if (
            not isinstance(next_version, int)
            or isinstance(next_version, bool)
            or next_version <= version
        ):
            raise EnvelopeValidationError(
                ENVELOPE_INVALID, f"migration from v{version} must increase schemaVersion"
            )
        current = upgraded
