from pathlib import Path
from osgeo import ogr
import sqlite3, json, csv, hashlib, os
from shapely import from_wkb, union_all
from shapely.strtree import STRtree

root = Path(os.environ["MODULEA_STAGE1_OUTPUT"]).resolve()
gp = root / "03_空间核验/ModuleA_数据核验.gpkg"
d = ogr.Open(str(gp))


def load(name):
    l = d.GetLayerByName(name)
    return [(f.items(), from_wkb(bytes(f.GetGeometryRef().ExportToWkb()))) for f in l]


study = load("study_boundary")[0][1]
supply = load("building_supply_boundary")[0][1]
nrfa = load("nrfa19006_catchment")[0][1]
communities = load("community_candidates")
bld = load("building_candidates")
pd = union_all([g for a, g in load("pd_extent") if a["data_available"]])
dep = union_all([g for a, g in load("pd_depth") if a["data_available"]])
missing = union_all([g for a, g in load("pd_depth") if not a["data_available"]])
checks = []


def check(n, ok, detail):
    checks.append({"check": n, "passed": bool(ok), "detail": str(detail)})


con = sqlite3.connect(gp.as_uri() + "?mode=ro", uri=True)
check(
    "sqlite_integrity",
    con.execute("pragma integrity_check").fetchone()[0] == "ok",
    "SQLite integrity_check",
)
con.close()
check(
    "scope_inside_documented_supply",
    study.difference(supply).area < 0.01,
    study.difference(supply).area,
)
check(
    "scope_inside_station_catchment",
    study.difference(nrfa).area < 0.01,
    study.difference(nrfa).area,
)
invalid = []
empty = []
scenario_errors = []
counts = {}
mapdata = {}
for l in d:
    name = l.GetName()
    counts[name] = l.GetFeatureCount()
    srs = l.GetSpatialRef()
    check("crs_" + name, srs.GetAuthorityCode(None) == "27700", srs.GetAuthorityCode(None))
    collection = []
    for f in l:
        g = from_wkb(bytes(f.GetGeometryRef().ExportToWkb()))
        if not g.is_valid:
            invalid.append([name, f.GetFID()])
        if g.is_empty or g.area <= 0:
            empty.append([name, f.GetFID()])
        if name.startswith(("pd_", "cc_")):
            expected = "SEPA_RIVER_M_V3_0" if name.startswith("pd_") else "SEPA_RIVER_M_CC_V3_0"
            if f.GetField("scenario_id") != expected:
                scenario_errors.append([name, f.GetFID()])
        if name in [
            "study_boundary",
            "building_supply_boundary",
            "nrfa19006_catchment",
            "pva_reference_only",
            "community_candidates",
            "recommended_five",
            "pd_extent",
            "pd_depth",
        ]:
            collection.append(
                {
                    "type": "Feature",
                    "properties": f.items(),
                    "geometry": json.loads(f.GetGeometryRef().ExportToJson()),
                }
            )
    if collection:
        mapdata[name] = {"type": "FeatureCollection", "features": collection}
check("all_output_geometry_valid", not invalid, invalid[:10])
check("all_output_geometry_positive", not empty, empty[:10])
check("scenario_separation", not scenario_errors, scenario_errors)
check("building_unique_ids", len(bld) == len({a["object_id"] for a, g in bld}), len(bld))
check("five_community_selection", len(load("recommended_five")) == 5, len(load("recommended_five")))
cg = [g.intersection(study) for a, g in communities]
cg = [g for g in cg if g.area > 0]
csum = sum(g.area for g in cg)
cu = union_all(cg)
check("community_covers_study", study.difference(cu).area < 0.01, study.difference(cu).area)
check("community_overlap_area", abs(csum - cu.area) < 0.01, csum - cu.area)
tree = STRtree([g for a, g in bld])
pilot = []
for a, g in load("recommended_five"):
    scope = g.intersection(study)
    flood = scope.intersection(pd)
    ids = []
    for i in tree.query(flood, predicate="intersects"):
        if bld[i][1].intersection(flood).area > 0:
            ids.append(bld[i][0]["object_id"])
    pilot.append(
        {
            "data_zone_id": a["data_zone_id"],
            "data_zone_name": a["data_zone_name"],
            "pilot_positive_building_count": len(set(ids)),
            "note": "Step1 availability pilot only; not final step2 exposure output",
        }
    )
    check("pilot_exposed_building_present_" + a["data_zone_id"], len(ids) > 0, len(set(ids)))
with (root / "02_核验表/建议五社区_暴露可用性抽核.csv").open(
    "w", encoding="utf-8-sig", newline=""
) as f:
    w = csv.DictWriter(f, list(pilot[0]))
    w.writeheader()
    w.writerows(pilot)
with (root / "02_核验表/输出文件验收.csv").open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, ["check", "passed", "detail"])
    w.writeheader()
    w.writerows(checks)
result = {
    "checks": len(checks),
    "passed": sum(r["passed"] for r in checks),
    "failed": [r for r in checks if not r["passed"]],
    "layer_counts": counts,
    "community_gap_m2": study.difference(cu).area,
    "community_overlap_m2": csum - cu.area,
    "pilot_five": pilot,
}
(root / "05_报告/输出验收.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
(root / "06_脚本与日志/map_data.json").write_text(
    json.dumps(mapdata, ensure_ascii=False), encoding="utf-8"
)
# Populate shared field definitions for selection subset.
p = root / "02_核验表/空间数据字段字典.csv"
rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
defs = {r["field"]: r["description"] for r in rows if r["description"]}
for r in rows:
    if not r["description"]:
        r["description"] = defs.get(
            r["field"],
            "Availability-pilot count only; not frozen step2 exposure result"
            if r["field"] == "pilot_exposed_building_count"
            else "Source attribute retained without inference",
        )
with p.open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, list(rows[0]))
    w.writeheader()
    w.writerows(rows)
print(json.dumps(result, ensure_ascii=False))
assert not result["failed"], "Output verification failed"
