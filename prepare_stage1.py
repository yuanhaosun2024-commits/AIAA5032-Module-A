"""Rebuild the official SIMD lookup and compare local attributes. Supply inputs offline."""

from pathlib import Path
import os

root = Path(os.environ["MODULEA_DATA_ROOT"]).resolve()
out = Path(os.environ["MODULEA_STAGE1_OUTPUT"]).resolve()
evi = out / "01_来源证据"
import csv
from osgeo import ogr

# Flatten official ranks to an implementation-neutral CSV (no pandas runtime dependency).
rows = list(csv.DictReader((evi / "SIMD2020_official_long.csv").open(encoding="utf-8-sig")))
official = {}
for r in rows:
    if r["GeographyType"] != "2011 Data Zones" or r["DateCode"] != "2020":
        continue
    k = r["GeographyCode"]
    x = official.setdefault(k, {"data_zone_id": k, "data_zone_name": r["GeographyName"]})
    if r["Measurement"] == "Rank":
        x[r["Simd Domain"] + "_rank"] = float(r["Value"])
    if r["Simd Domain"] == "SIMD" and r["Measurement"] in ["Decile", "Quintile"]:
        x["SIMD_" + r["Measurement"].lower()] = int(float(r["Value"]))
fields = list(next(iter(official.values())))
with (out / "02_核验表/SIMD2020v2_官方核对基表.csv").open(
    "w", encoding="utf-8-sig", newline=""
) as f:
    w = csv.DictWriter(f, fields)
    w.writeheader()
    w.writerows(official.values())
print("Official datazones", len(official), "fields", fields)
d = ogr.Open(str(root / "WEBMAP源数据/Data_for_Webmap_check/Data_for_Webmap/simd-flood.gdb"))
l = d.GetLayer(0)
checks = []
mapping = {
    "Rankv2": "SIMD_rank",
    "IncRankv2": "Income_rank",
    "EmpRank": "Employment_rank",
    "HlthRank": "Health_rank",
    "EduRank": "Education Skills And Training_rank",
    "GAccRank": "Access To Services_rank",
    "CrimeRank": "Crime_rank",
    "HouseRank": "Housing_rank",
    "Decilev2": "SIMD_decile",
    "Quintilev2": "SIMD_quintile",
}
for f in l:
    key = f.GetField("DataZone")
    ref = official.get(key, {})
    for old, new in mapping.items():
        a = f.GetField(old)
        b = ref.get(new)
        checks.append(
            {
                "data_zone_id": key,
                "local_field": old,
                "official_field": new,
                "local_value": a,
                "official_value": b,
                "match": a is not None and b is not None and abs(float(a) - float(b)) < 1e-8,
            }
        )
with (out / "02_核验表/SIMD_逐字段核对.csv").open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, list(checks[0]))
    w.writeheader()
    w.writerows(checks)
from collections import Counter

print("SIMD mismatches", Counter(r["local_field"] for r in checks if not r["match"]))
d = ogr.Open(
    str(
        root
        / "Green Space Data/JADE/Building_Property_Datasets/ngd-bld_6136032/ngd-bld_6136032.gpkg"
    )
)
l = d.GetLayerByName("Building")
print("Building states", Counter(f.GetField("physicalstate") for f in l))
print("Prepared", str(out))
