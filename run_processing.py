"""Replay the frozen Module A data checks and overlays in a fresh local folder."""

import argparse
import csv
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys

CODE = Path(__file__).resolve().parent
STEP1 = "ModuleA_01_数据核验"
STEP2 = "ModuleA_02_暴露计算"
HASH_LIST = Path("02_核验表/输入文件_SHA256清单.csv")


def verify_inputs(root, baseline):
    """Check every file in the original inventory before doing any processing."""
    with (baseline / HASH_LIST).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError("No input hashes in the baseline")
    for record in rows:
        path = (root / record["relative_path"].replace("\\", "/")).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError(f"Missing or invalid input: {record['relative_path']}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != record["sha256"] or path.stat().st_size != int(record["bytes"]):
            raise ValueError(f"Input checksum mismatch: {path.name}")
    print(f"Verified {len(rows)} local inputs.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-root", required=True, type=Path, help="Authorised local archive root"
    )
    parser.add_argument(
        "--output", required=True, type=Path, help="A new directory outside this repository"
    )
    args = parser.parse_args()
    root, out = args.data_root.resolve(), args.output.resolve()
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE", "") not in ("", "0"):
        parser.error("Use a standard Python interpreter with assertions enabled.")
    if out.is_relative_to(CODE) or out.exists():
        parser.error("Use a fresh output directory outside the code directory.")
    baseline = root / STEP1
    verify_inputs(root, baseline)
    work = out / STEP1
    out.mkdir(parents=True)
    for sub in (
        "01_来源证据",
        "02_核验表",
        "03_空间核验",
        "04_配置与字典",
        "05_报告",
        "06_脚本与日志",
    ):
        (work / sub).mkdir(parents=True)
    # Retain attribution and the original methodology. Recompute all numerical checks.
    for rel in (HASH_LIST, "04_配置与字典/source_registry.json", "05_报告/第一步_数据核验结论.md"):
        shutil.copy2(baseline / rel, work / rel)
    evidence = baseline / "01_来源证据"
    destination = work / "01_来源证据"
    (order,) = evidence.glob("contents_order_*.txt")
    for file in (
        order,
        evidence / "SIMD2020_official_long.csv",
        evidence / "SIMD2020v2_PHS_official.csv",
    ):
        shutil.copy2(file, destination / file.name)
    shutil.copytree(evidence / "NRFA_19006_reference", destination / "NRFA_19006_reference")
    env = dict(
        os.environ,
        MODULEA_DATA_ROOT=str(root),
        MODULEA_STAGE1_BASELINE=str(baseline),
        MODULEA_STAGE1_OUTPUT=str(work),
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
    )

    def run(script, *params):
        print(f"Running {script}", flush=True)
        subprocess.run(
            [sys.executable, "-u", str(CODE / script), *map(str, params)],
            env=env,
            check=True,
            cwd=out,
        )

    for script in (
        "prepare_stage1.py",
        "stage1_spatial.py",
        "stage1_verify.py",
        "stage1_compare.py",
    ):
        run(script)
    run("module_a_step2.py", "--baseline", work, "--output", out / STEP2)
    run("module_a_step2_delivery.py", "--output", out / STEP2, "--compare", root / STEP2)
    print("Processing and semantic comparison complete.")


if __name__ == "__main__":
    main()
