from pathlib import Path
import json, csv, hashlib, datetime, os

ROOT = Path(__file__).resolve().parent
BASE = Path(os.environ["MODULEA_DATA_ROOT"]).resolve()
OUT = Path(os.environ["MODULE_A_STEP4_OUTPUT_ROOT"]).resolve()
S1 = BASE / "ModuleA_01_数据核验"
S2 = BASE / "ModuleA_02_暴露计算"
S3 = ROOT
MANIFEST = BASE / "ModuleA_03_查询工具" / "query_source_manifest.json"
GP = S1 / "03_空间核验/ModuleA_数据核验.gpkg"
SIDS = ["SEPA_RIVER_M_V3_0", "SEPA_RIVER_M_CC_V3_0"]


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def sha(p):
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for b in iter(lambda: f.read(1048576), b""):
            h.update(b)
    return h.hexdigest()


def read(p):
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))


def write(p, v):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(v, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )


def rows(p):
    with Path(p).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def table(p, rs):
    rs = list(rs)
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, list(rs[0]))
        w.writeheader()
        w.writerows(rs)


def tol(a):
    return max(0.01, 0.001 * abs(a))
