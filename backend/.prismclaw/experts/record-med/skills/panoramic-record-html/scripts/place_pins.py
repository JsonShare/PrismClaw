#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按器官锚点生成或替换人体图上的病灶针点。

用法：
    python3 scripts/place_pins.py --list                     # 看有哪些器官、坐标多少
    python3 scripts/place_pins.py --list --sex female        # 只看女性图有坐标的器官
    python3 scripts/place_pins.py --sex female \
        --pin 胃:胃窦腺癌 --pin 肝右叶:"肝右叶转移<br>42×31 mm"     # 只打印 HTML 片段
    python3 scripts/place_pins.py --file 全景病历-陈美娟.html --sex female \
        --pin 胃窦:胃窦腺癌 --pin liver:肝右叶转移              # 直接改写页面

器官名可以用中文名、别名或 key（brain / lung_r / stomach …）。
--file 模式会同时改 `data-sex`、替换 `.bodymap` 里所有针点（含贴在图上的病灶名称）、更新「共 N 处」。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "assets" / "organ-anchors.json"
SEXES = ("male", "female")


def load_registry() -> dict:
    try:
        return json.loads(REGISTRY.read_text(encoding="utf-8"))
    except FileNotFoundError:
        sys.exit(f"找不到锚点库：{REGISTRY}")
    except json.JSONDecodeError as exc:
        sys.exit(f"锚点库不是合法 JSON：{exc}")


def resolve_organ(organs: dict, token: str) -> str:
    token = token.strip()
    if token in organs:
        return token
    for key, meta in organs.items():
        names = [meta["name"], *meta.get("alias", [])]
        if token in names:
            return key
    for key, meta in organs.items():
        names = [meta["name"], *meta.get("alias", [])]
        if any(token and (token in n or n in token) for n in names):
            return key
    import difflib
    near = difflib.get_close_matches(token, list(organs), n=3, cutoff=0.4)
    hint = f"，可能的 key：{'、'.join(near)}" if near else ""
    sys.exit(f"锚点库里没有「{token}」{hint}。用 --list 查看全部器官。")


def coords_for(meta: dict, sex: str, token: str) -> tuple[float, float]:
    pair = meta.get(sex)
    if not pair:
        sys.exit(f"「{meta['name']}」在 {sex} 图上没有锚点（这是性别专属器官）。")
    return float(pair[0]), float(pair[1])


def build_pin(key: str, meta: dict, sex: str, label: str, lb: int | None, side: str | None) -> str:
    """针点 + 贴在图上的病灶名称（.pin-lb），图下不放任何文字。"""
    x, y = coords_for(meta, sex, key)
    side = side or meta.get("side") or ("left" if x < 50 else "right")
    if side not in ("left", "right"):
        sys.exit(f"side 只能是 left / right：{side}")
    offset = lb if lb is not None else int(meta.get("lb", 20))
    attrs = f'data-organ="{key}" style="--x:{x:g}%;--y:{y:g}%;--lb:{offset}px"'
    if side == "left":
        attrs += ' data-side="left"'
    return (
        f'        <span class="pin" {attrs}>\n'
        f'          <span class="pin-dot" aria-hidden="true"></span>\n'
        f'          <span class="pin-lb">{label}</span>\n'
        f'        </span>'
    )


def list_organs(organs: dict, sex: str | None) -> None:
    rows = []
    for key, meta in organs.items():
        if sex and not meta.get(sex):
            continue
        pair = meta.get(sex) if sex else (meta.get("male") or meta.get("female"))
        if sex:
            x, y = pair
        else:
            x, y = meta.get("male") or meta.get("female")
        rows.append((key, meta["name"], f"{x:.1f}", f"{y:.1f}"))
    print(f"{'key':<14}{'中文名':<16}{'x%':>6}{'y%':>6}")
    for r in rows:
        print(f"{r[0]:<14}{r[1]:<16}{r[2]:>6}{r[3]:>6}")
    print(f"\n共 {len(rows)} 个锚点{'（' + sex + '）' if sex else ''}；坐标相对图片框，图左为患者右侧。")


def parse_pin_arg(raw: str) -> tuple[str, str]:
    if ":" not in raw:
        sys.exit(f"--pin 需要写成 器官:标签，收到：{raw}")
    key, label = raw.split(":", 1)
    if not label.strip():
        sys.exit(f"--pin 的标签不能为空：{raw}")
    return key.strip(), label.strip()


def assert_bodymap_intact(html: str) -> None:
    """打点写回前确认四张底图完整：缺图会让图卡塌陷、气泡漂出卡片。"""
    need = {("male", "light"), ("male", "dark"), ("female", "light"), ("female", "dark")}
    combo = set()
    for tag in re.findall(r"<img\b[^>]*>", html):
        cls = re.search(r'class="([^"]*)"', tag)
        if not cls or "bmap" not in cls.group(1).split():
            continue
        classes = cls.group(1).split()
        s = "male" if "bmap--male" in classes else ("female" if "bmap--female" in classes else None)
        t = "light" if "bmap--light" in classes else ("dark" if "bmap--dark" in classes else None)
        if s and t:
            combo.add((s, t))
    missing = need - combo
    if missing:
        sys.exit(
            "人体底图不完整（缺 " + "、".join(f"{s}-{t}" for s, t in sorted(missing))
            + "），写回后图卡会塌陷；先恢复模板里的四张内联图再打点。"
        )


def replace_on_page(path: Path, sex: str, pins_html: str, count: int) -> None:
    html = path.read_text(encoding="utf-8")
    # 属性顺序可能被其他工具重排，不能用 `<figure class="figure-card"` 硬匹配
    fig = re.search(r'<figure[^>]*class="figure-card"[^>]*>', html)
    if not fig:
        sys.exit("页面里没有 .figure-card 人体图块，先复制模板再打点。")
    html = html[: fig.start()] + re.sub(r'data-sex="[a-z]+"', f'data-sex="{sex}"', fig.group(0)) + html[fig.end():]

    start_m = re.search(r'<div[^>]*class="bodymap"[^>]*>', html)
    if not start_m:
        sys.exit("人体图块里没有 .bodymap 容器。")
    start = start_m.start()
    end = html.find("</div>", start)
    block = html[start:end]
    block = re.sub(r'<span class="pin-lb">.*?</span>', "", block, flags=re.S)
    block = re.sub(
        r'\s*<span class="pin"[^>]*>\s*<span class="pin-dot" aria-hidden="true"></span>\s*</span>',
        "",
        block,
        flags=re.S,
    )
    block = block.rstrip() + "\n" + pins_html + "\n      "
    html = html[:start] + block + html[end:]

    # 兼容旧版页面：清掉图下图例与说明，名称只留在图上
    html = re.sub(r'\s*<div class="map-legend"[^>]*>.*?</div>', "", html, flags=re.S)
    html = re.sub(r'\s*<figcaption[^>]*>.*?</figcaption>', "", html, flags=re.S)

    html = re.sub(r"共\s*\d+\s*处", f"共 {count} 处", html, count=1)
    assert_bodymap_intact(html)
    path.write_text(html, encoding="utf-8")
    print(f"已写入 {path.name}：data-sex={sex}，{count} 个针点，{path.stat().st_size/1024:.1f} KB")


def main() -> int:
    ap = argparse.ArgumentParser(description="人体图病灶针点：按器官锚点生成或替换")
    ap.add_argument("--list", action="store_true", help="列出锚点")
    ap.add_argument("--sex", choices=SEXES, help="患者性别（改写页面时必填）")
    ap.add_argument("--pin", action="append", default=[], metavar="器官:标签", help="可多次")
    ap.add_argument("--lb", action="append", default=[], metavar="器官=像素", help="覆盖标签偏移")
    ap.add_argument("--side", action="append", default=[], metavar="器官=left|right", help="覆盖标签方位")
    ap.add_argument("--file", help="直接改写这个 HTML 文件")
    args = ap.parse_args()

    data = load_registry()
    organs = data["organs"]

    if args.list:
        list_organs(organs, args.sex)
        return 0

    if not args.pin:
        ap.error("至少给一个 --pin 器官:标签")
    if args.file and not args.sex:
        ap.error("--file 模式需要 --sex male|female")

    lb_over = {k: int(v) for item in args.lb for k, v in [item.split("=", 1)]}
    side_over = {k: v for item in args.side for k, v in [item.split("=", 1)]}

    pieces = []
    for raw in args.pin:
        token, label = parse_pin_arg(raw)
        key = resolve_organ(organs, token)
        meta = organs[key]
        sex = args.sex or ("female" if not meta.get("male") else "male")
        lb = lb_over.get(key) or lb_over.get(token)
        side = side_over.get(key) or side_over.get(token)
        pieces.append(build_pin(key, meta, sex, label, lb, side))

    pins_html = "\n".join(pieces)

    if args.file:
        replace_on_page(Path(args.file), args.sex, pins_html, len(pieces))
    else:
        print(pins_html)
    return 0


if __name__ == "__main__":
    sys.exit(main())