"""T0.3 自检脚本：校验新建法律专家包的结构合规 + 独立性 + 依赖自足。

用法：
  python scripts/check_legal_expert_package.py <单包目录>    # 校验一个包
  python scripts/check_legal_expert_package.py --all         # 校验 experts-new 下全部包

退出码：0=全过，1=有失败项。
注意：闭环的"独立跑通完整 case/输出完备"由 P1 批验收人工+case 验证，本脚本只做静态可判定项。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from prismclaw.engine.experts.manifest.expert_schema import validate_expert_package  # noqa: E402

NEW_ROOT = BACKEND / ".prismclaw" / "experts-new"

# 规范硬约束（team-spec.md / SKILL.md）
LEAD_TITLE_BANNED = ("团长", "主理人", "team lead")
CROSS_REF_PATTERN = re.compile(
    r"(改派|委派|交由)\s*[\u4e00-\u9fa5A-Za-z-]{2,20}专家|"
    r"experts/(legal-|contract-|civil-|criminal-|employment-|family-|ip-|privacy-|regulatory-|ma-|commercial-|personal-dispute)"
)


def check(pkg: Path) -> tuple[bool, list[str], list[str]]:
    errors: list[str] = []
    warns: list[str] = []
    mf = pkg / ".plugin" / "plugin.json"
    if not mf.exists():
        return False, [f"{pkg.name}: 缺 .plugin/plugin.json"], []

    raw = json.loads(mf.read_text(encoding="utf-8"))
    # 1. 校验器本体
    try:
        validate_expert_package(pkg, raw)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{pkg.name}: validate_expert_package 失败: {exc}")

    etype = raw.get("expertType")
    agent_name = raw.get("agentName")
    if etype not in ("agent", "team"):
        errors.append(f"{pkg.name}: expertType 非法 {etype}")

    # 2. 通用硬约束
    if raw.get("name") != pkg.name:
        errors.append(f"{pkg.name}: plugin.name({raw.get('name')}) != 目录名")
    dn = raw.get("displayName", {})
    if not (dn.get("zh") and dn.get("en")):
        errors.append(f"{pkg.name}: displayName 缺 zh/en")
    prof = raw.get("profession", {})
    if not (prof.get("zh") and prof.get("en")):
        errors.append(f"{pkg.name}: profession 缺 zh/en")
    dd = raw.get("displayDescription", {})
    dd_zh = dd.get("zh", "") if isinstance(dd, dict) else str(dd)
    if not (40 <= len(dd_zh) <= 50):
        warns.append(f"{pkg.name}: displayDescription.zh {len(dd_zh)} 字（建议40-50，warning）")
    for field in ("tags", "quickPrompts"):
        v = raw.get(field)
        if v is not None and len(v) != 3:
            warns.append(f"{pkg.name}: {field} 数量为 {len(v)}（规范建议3）")

    # 3. agent/team 结构
    agents = raw.get("agents", [])
    if etype == "agent":
        if len(agents) != 1:
            errors.append(f"{pkg.name}: agent 型应恰好 1 个 agents 定义，实际 {len(agents)}")
    elif etype == "team":
        ti = raw.get("teamInfo", {})
        members = raw.get("members", [])
        lead = ti.get("leadAgent")
        mids = ti.get("memberAgents", [])
        if not lead:
            errors.append(f"{pkg.name}: team 缺 teamInfo.leadAgent")
        if lead in mids:
            errors.append(f"{pkg.name}: teamInfo.memberAgents 不应包含主理人 {lead}")
        lead_rows = [m for m in members if m.get("role") == "lead"]
        if len(lead_rows) != 1 or lead_rows[0].get("id") != lead:
            errors.append(f"{pkg.name}: members 中 role=lead 必须恰好一条且等于 leadAgent")
        for m in members:
            if m.get("role") not in ("lead", "member"):
                errors.append(f"{pkg.name}: 成员 role 非法 {m.get('role')}")
            # 主理人 profession 禁通用 title
            if m.get("role") == "lead":
                mprof = m.get("profession", {})
                mprof_zh = mprof.get("zh", "") if isinstance(mprof, dict) else str(mprof)
                if any(b in mprof_zh for b in LEAD_TITLE_BANNED):
                    errors.append(f"{pkg.name}: 主理人 profession 含禁用词: {mprof_zh}")
            # profession 与 displayName 必须一致（expert_schema.py:220 强制，error 级）
            if m.get("profession") != m.get("displayName"):
                errors.append(f"{pkg.name}: 成员 {m.get('id')} profession != displayName（expert_schema.py:220 强制一致，否则插件安装失败）")
            # 头像存在
            av = m.get("avatar")
            if av and not (pkg / av).exists():
                errors.append(f"{pkg.name}: 成员头像不存在 {av}")
        settings = pkg / "settings.json"
        if not settings.exists():
            errors.append(f"{pkg.name}: team 缺 settings.json")
        else:
            sj = json.loads(settings.read_text(encoding="utf-8"))
            if sj.get("agent") != agent_name:
                errors.append(f"{pkg.name}: settings.json.agent({sj.get('agent')}) != agentName({agent_name})")
        # 主理人文件名带前缀
        agent_files = [f.name for f in (pkg / "agents").glob("*.md")] if (pkg / "agents").exists() else []
        if agent_name and not any(agent_name in f for f in agent_files):
            warns.append(f"{pkg.name}: 主理人文件名未体现 agentName({agent_name})")

    # 4. 依赖自足 + 跨包引用清洗 + token
    for md in (pkg / "agents").glob("*.md") if (pkg / "agents").exists() else []:
        body = md.read_text(encoding="utf-8")
        # 粗略 token：按空白切分
        if len(body.split()) > 4000:
            errors.append(f"{pkg.name}/{md.name}: body 超 4000 token")
        hit = CROSS_REF_PATTERN.search(body)
        if hit:
            errors.append(f"{pkg.name}/{md.name}: 跨包引用残留: {hit.group(0)}")
    for sk in (pkg / "skills").glob("*/SKILL.md") if (pkg / "skills").exists() else []:
        body = sk.read_text(encoding="utf-8")
        hit = CROSS_REF_PATTERN.search(body)
        if hit:
            errors.append(f"{pkg.name}/{sk.parent.name}: 跨包引用残留: {hit.group(0)}")

    # 5. 必需文件
    for rel in ("LICENSE", "avatars/expert.png"):
        if not (pkg / rel).exists():
            errors.append(f"{pkg.name}: 缺 {rel}")

    return (not errors), errors, warns


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    if args[0] == "--all":
        pkgs = sorted(p for p in NEW_ROOT.iterdir() if p.is_dir()) if NEW_ROOT.exists() else []
    else:
        pkgs = [Path(args[0]).resolve()]
    if not pkgs:
        print("无包可校验")
        return 0
    all_ok = True
    for pkg in pkgs:
        ok, errors, warns = check(pkg)
        print(f"[{'PASS' if ok else 'FAIL'}] {pkg.name}")
        for e in errors:
            print(f"  ERROR: {e}")
        for w in warns:
            print(f"  WARN : {w}")
        all_ok &= ok
    print(f"\n总计: {len(pkgs)} 包, {'全部通过' if all_ok else '存在失败项'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
