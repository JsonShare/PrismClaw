#!/usr/bin/env python3
"""Replay the five central-template LibreOffice smoke renders.

The default output is a new temporary directory, not the frozen audit evidence.
Runs conversion inside the prismclaw-app container because the host soffice
wrapper was broken during this audit. No production document is modified.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SAMPLES = (
    "民事诉讼/民事起诉状.docx",
    "民事诉讼/证据目录.docx",
    "法律报告/尽职调查报告.docx",
    "企业函件/催告函（催款函）.docx",
    "婚姻家庭/婚内财产协议.docx",
)


def run(*args: str, data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(args, input=data, capture_output=True, check=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", default="prismclaw-app")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    out = args.output_dir or Path(tempfile.mkdtemp(prefix="pdoc-central-render-"))
    out.mkdir(parents=True, exist_ok=True)

    version = run("docker", "exec", args.container, "libreoffice", "--version")
    if version.returncode:
        raise SystemExit(version.stderr.decode(errors="replace"))
    records = []
    for index, rel in enumerate(SAMPLES, 1):
        source = ROOT / "backend/.prismclaw/legal-templates" / rel
        payload = source.read_bytes()
        stem = f"{index:02d}-{source.stem}"
        remote = f"/tmp/pdoc-replay-{index}"
        setup = run(
            "docker",
            "exec",
            args.container,
            "sh",
            "-c",
            f"rm -rf {remote} && mkdir -p {remote}/out && cat > {remote}/input.docx",
            data=payload,
        )
        if setup.returncode:
            raise SystemExit(setup.stderr.decode(errors="replace"))
        converted = run(
            "docker",
            "exec",
            args.container,
            "libreoffice",
            f"-env:UserInstallation=file://{remote}/profile",
            "--headless",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            f"{remote}/out",
            f"{remote}/input.docx",
        )
        if converted.returncode:
            raise SystemExit(converted.stderr.decode(errors="replace"))
        pdf = run("docker", "exec", args.container, "cat", f"{remote}/out/input.pdf")
        if pdf.returncode or not pdf.stdout.startswith(b"%PDF"):
            raise SystemExit(f"PDF retrieval failed: {rel}")
        target = out / f"{stem}.pdf"
        target.write_bytes(pdf.stdout)
        records.append(
            {
                "source": rel,
                "source_sha256": hashlib.sha256(payload).hexdigest(),
                "pdf": str(target),
                "pdf_sha256": hashlib.sha256(pdf.stdout).hexdigest(),
                "pdf_bytes": len(pdf.stdout),
                "conversion_message": converted.stderr.decode(errors="replace").strip(),
            }
        )
        run("docker", "exec", args.container, "rm", "-rf", remote)

    report = {
        "libreoffice": version.stdout.decode(errors="replace").strip(),
        "note": "Smoke conversion only; no visual or target-font pagination pass.",
        "records": records,
    }
    (out / "replay.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"output_dir": str(out), "samples": len(records)}, ensure_ascii=False
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
