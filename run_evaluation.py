"""Replay the sealed study cases in an isolated working directory using QGIS Python."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

CODE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root, out = args.data_root.resolve(), args.output.resolve()
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE", "") not in ("", "0"):
        parser.error("Use a standard Python interpreter with assertions enabled.")
    if out.exists() or out.is_relative_to(CODE):
        parser.error("Output must be a new folder outside the repository.")
    protocol = root / "ModuleA_04_独立验证" / "01_protocol"
    seal = json.loads((protocol / "freeze_seal.json").read_text(encoding="utf-8-sig"))
    expected = {
        "development_overlap.json",
        "input_manifest.json",
        "interface_tasks_v1.json",
        "protocol_v1.json",
        "samples_v1.csv",
    }
    if {item["path"] for item in seal["files"]} != expected:
        raise ValueError("Unexpected frozen protocol. Check your archive version.")
    out.mkdir(parents=True)
    (out / "01_protocol").mkdir()
    (out / "02_reference").mkdir()
    for name in expected | {"freeze_seal.json"}:
        shutil.copyfile(protocol / name, out / "01_protocol" / name)
    env = dict(
        os.environ,
        MODULEA_DATA_ROOT=str(root),
        MODULE_A_STEP4_OUTPUT_ROOT=str(out),
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    for script in (
        "module_a_step4_reference_v1_0_5.py",
        "module_a_step4_evaluate.py",
        "module_a_step4_control.py",
    ):
        print(f"Running {script}", flush=True)
        subprocess.run([sys.executable, "-u", str(CODE / script)], cwd=out, check=True, env=env)
    stats = json.loads(
        (out / "evaluation_v1.0.5/03_comparison/summary.json").read_text(encoding="utf-8")
    )
    if not (
        stats["area_checks"]
        and stats["area_failures"] == 0
        and stats["id_sets_equal"]
        and stats["association_set_equal"]
        and not stats["boundary_mismatches"]
        and not stats["community_count_errors"]
        and stats["sample_queries"] == 144
        and stats["sample_failures"] == 0
        and stats["interface_total"] == stats["interface_passed"] == 50
        and stats["all_timing_outputs_consistent"]
    ):
        raise RuntimeError("Evaluation mismatch. Inspect the comparison files.")
    print("All reference and interface checks passed.")


if __name__ == "__main__":
    main()
