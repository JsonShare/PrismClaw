#!/usr/bin/env python3
"""扫描 mcp_servers/*/mcp.service.yaml，生成 MCP 服务的容器定义与生产连接器注册表。

为什么需要生成器：docker compose 的 ``include`` 不支持 glob（实测写入
``path: svcs/*.yaml`` 会直接报 ``no such file or directory``），compose 本身也没有
任何服务自动发现能力。要做到「新增一个 mcp_servers/<name>/ 目录就自动成为独立
容器」，只能在启动/构建前把这些片段生成出来。

产物（全部提交进仓库，便于 review 与 git diff）：

    deploy/mcp/compose.generated.yaml   # 每个 MCP 一个 compose service
    deploy/mcp/deps.single.yaml         # app(prismclaw) 的 depends_on
    deploy/configs/mcp.json                     # app 侧连接器注册表（生产生成物）

用法：

    python3 scripts/gen-mcp-services.py           # 生成
    python3 scripts/gen-mcp-services.py --check    # 只校验产物是否与源一致（CI 用）

新增一个 MCP 的完整流程：建目录 → 写 Dockerfile → 写 mcp.service.yaml → 跑本脚本。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
MCP_ROOT = ROOT / "mcp_servers"
OUT_COMPOSE = ROOT / "deploy/mcp/compose.generated.yaml"
OUT_DEPS = ROOT / "deploy/mcp/deps.single.yaml"
OUT_REGISTRY = ROOT / "deploy/configs/mcp.json"

GEN_NOTE = "# 本文件由 scripts/gen-mcp-services.py 生成，勿手改；改 mcp_servers/*/mcp.service.yaml 后重跑。\n"

CONNECTOR_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "transport": "streamable-http",
    "trust_annotations": True,
    "deferred": False,
    "connect_timeout_seconds": 30.0,
    "call_timeout_seconds": 60.0,
}

CONNECTOR_KEY_ORDER = (
    "enabled",
    "transport",
    "url",
    "headers",
    "trust_annotations",
    "forced_tool_class",
    "server_read_only",
    "deferred",
    "connect_timeout_seconds",
    "call_timeout_seconds",
)


class SpecError(RuntimeError):
    pass


def _load_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for spec_path in sorted(MCP_ROOT.glob("*/mcp.service.yaml")):
        service_dir = spec_path.parent
        raw = yaml.safe_load(spec_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise SpecError(f"{spec_path}: 顶层必须是映射")
        if not (service_dir / "Dockerfile").is_file():
            raise SpecError(f"{service_dir}: 缺少 Dockerfile（服务目录必须可自建镜像）")
        port = raw.get("port")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise SpecError(f"{spec_path}: port 必须是 1-65535 的整数")
        image = raw.get("image")
        if not isinstance(image, str) or not image:
            raise SpecError(f"{spec_path}: image 必须是非空字符串（完整镜像名）")
        specs.append(
            {
                "name": raw.get("name") or service_dir.name,
                "image": image,
                "dir": service_dir.name,
                "port": port,
                "health_path": raw.get("health_path", "/health"),
                "profile": raw.get("profile", "mcp"),
                "env": raw.get("env") or {},
                "volumes": raw.get("volumes") or [],
                "resources": raw.get("resources") or {"cpus": "1.0", "memory": "512m"},
                "connector": raw.get("connector") or {},
            }
        )

    if not specs:
        raise SpecError(f"{MCP_ROOT} 下没有任何 */mcp.service.yaml")
    names = [s["name"] for s in specs]
    if len(set(names)) != len(names):
        raise SpecError(f"服务名重复：{names}")
    ports = [s["port"] for s in specs]
    if len(set(ports)) != len(ports):
        raise SpecError(f"端口重复：{ports}")
    return sorted(specs, key=lambda s: s["name"])


def _compose_service(spec: dict[str, Any]) -> dict[str, Any]:
    service: dict[str, Any] = {
        "profiles": [spec["profile"]],
        "build": {
            "context": f"../../mcp_servers/{spec['dir']}",
            "dockerfile": "Dockerfile",
            # 构建依赖源默认清华镜像（与 app/runtime/web compose 片段保持一致）。
            # 用 `-` 而非 `:-`：留空表示「用官方源」，`:-` 会把留空回填成镜像站。
            "args": {
                "UV_INDEX_URL": "${UV_INDEX_URL-https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple}",
                "PIP_INDEX_URL": "${PIP_INDEX_URL-https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple}",
                "APT_MIRROR": "${APT_MIRROR-http://mirrors.tuna.tsinghua.edu.cn}",
            },
        },
        "image": spec["image"],
    }
    if spec["env"]:
        service["environment"] = spec["env"]
    if spec["volumes"]:
        service["volumes"] = spec["volumes"]
    service["expose"] = [str(spec["port"])]
    service["deploy"] = {"resources": {"limits": dict(spec["resources"])}}
    service["healthcheck"] = {
        "test": [
            "CMD",
            "python",
            "-c",
            (
                "import urllib.request,sys; sys.exit(0 if "
                f"urllib.request.urlopen('http://127.0.0.1:{spec['port']}{spec['health_path']}', "
                "timeout=3).status==200 else 1)"
            ),
        ],
        "interval": "30s",
        "timeout": "5s",
        "retries": 3,
        "start_period": "20s",
    }
    service["restart"] = "unless-stopped"
    return service


def _connector(spec: dict[str, Any]) -> dict[str, Any]:
    merged = dict(CONNECTOR_DEFAULTS)
    merged.update(spec["connector"])
    merged.setdefault("url", f"http://{spec['name']}:{spec['port']}/mcp")
    ordered = {k: merged[k] for k in CONNECTOR_KEY_ORDER if k in merged}
    ordered.update({k: v for k, v in merged.items() if k not in ordered})
    return ordered


def render() -> dict[Path, str]:
    specs = _load_specs()

    compose_body = {
        "services": {spec["name"]: _compose_service(spec) for spec in specs}
    }
    compose_text = GEN_NOTE + yaml.safe_dump(
        compose_body,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        # 不限宽：safe_dump 默认 80 列折行，而折行会把一个长标量拆成多行、并在拼接处
        # 插入一个空格——image 里的 ${PRISMCLAW_TAG:?...} 被折开后值就变了。
        width=4096,
    )

    deps_body = {
        "services": {
            "prismclaw": {
                "depends_on": {
                    spec["name"]: {"condition": "service_healthy", "required": False}
                    for spec in specs
                }
            }
        }
    }
    deps_text = (
        GEN_NOTE
        + "# app 的 depends_on 由生成器汇总：容器起不来时 app 仍可启动（required: false），\n"
        + "# transport 级连接失败由 MCPClientManager 后台重试，健康依赖仍避免首连竞态。\n"
        + yaml.safe_dump(deps_body, sort_keys=False, allow_unicode=True, default_flow_style=False)
    )

    registry_body = {
        "connectors": {spec["name"]: _connector(spec) for spec in specs}
    }
    registry_text = json.dumps(registry_body, ensure_ascii=False, indent=2) + "\n"

    return {OUT_COMPOSE: compose_text, OUT_DEPS: deps_text, OUT_REGISTRY: registry_text}


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 MCP 服务的 compose 片段与连接器注册表")
    parser.add_argument("--check", action="store_true", help="只校验产物是否最新，不写文件")
    args = parser.parse_args()

    try:
        artifacts = render()
    except SpecError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    stale: list[Path] = []
    for path, text in artifacts.items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        stale.append(path)
        if not args.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")

    if args.check:
        if stale:
            print(
                "error: 以下产物与 mcp_servers/*/mcp.service.yaml 不一致，请运行 "
                "`make mcp-scan`：\n  " + "\n  ".join(str(p.relative_to(ROOT)) for p in stale),
                file=sys.stderr,
            )
            return 1
        print("mcp 产物已是最新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
