from pathlib import Path
from collections import Counter, defaultdict
import json, csv, hashlib, datetime, re, sys, time, os
import numpy as np
import shapely
from shapely import from_wkb, to_wkb, union_all, make_valid, normalize
from shapely.geometry import box, MultiPolygon
from shapely.strtree import STRtree
from osgeo import ogr, osr, gdal

ogr.UseExceptions()
from pathlib import Path
import os

root = Path(os.environ["MODULEA_DATA_ROOT"]).resolve()
out = Path(os.environ["MODULEA_STAGE1_OUTPUT"]).resolve()
evi = out / "01_来源证据"

tables = out / "02_核验表"
space = out / "03_空间核验"
evi = out / "01_来源证据"
start = time.time()


def savejson(p, v):
    p.write_text(json.dumps(v, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def csvout(name, rows, fields=None):
    if not rows and fields is None:
        return
    with (tables / name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fields or list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def getgeom(f):
    return from_wkb(bytes(f.GetGeometryRef().ExportToWkb())) if f.GetGeometryRef() else None


sources = {
    "building": root
    / "Green Space Data/JADE/Building_Property_Datasets/ngd-bld_6136032/ngd-bld_6136032.gpkg",
    "flood": root
    / "Green Space Data/JADE/SEPA_River_Flood_Maps_v3_0/Data/FRM_River_Flood_Hazard_Layers_v3_0.gdb",
    "simd_local": root / "WEBMAP源数据/Data_for_Webmap_check/Data_for_Webmap/simd-flood.gdb",
    "dz2011": root
    / "Green Space Data/JADE/Orig_Datasets/DataZones_StudyArea/2011/SG_DataZoneBdry_2011/SG_DataZone_Bdry_2011.shp",
    "nrfa_local": root / "Green Space Data/Boundary/nrfa_19006/NRFA_catchments.shp",
    "pva": root / "WEBMAP源数据/Data_for_Webmap_check/Data_for_Webmap/WOL_PVA.shp",
}
official = {
    r["data_zone_id"]: r
    for r in csv.DictReader((tables / "SIMD2020v2_官方核对基表.csv").open(encoding="utf-8-sig"))
}
phs = {
    r["DataZone"]: r
    for r in csv.DictReader((evi / "SIMD2020v2_PHS_official.csv").open(encoding="utf-8-sig"))
}
local = {}
d = ogr.Open(str(sources["simd_local"]))
for f in d.GetLayer(0):
    local[f.GetField("DataZone")] = {"geom": getgeom(f), "attrs": f.items()}
dz = {}
d = ogr.Open(str(sources["dz2011"]))
for f in d.GetLayer(0):
    key = f.GetField("DataZone")
    if key in local:
        dz[key] = {"geom": getgeom(f), "attrs": f.items()}
assert len(dz) == len(local) == 597
boundary_check = []
for key, x in local.items():
    a = x["geom"]
    b = dz[key]["geom"]
    delta = a.symmetric_difference(b).area
    boundary_check.append(
        {
            "data_zone_id": key,
            "symmetric_difference_m2": delta,
            "relative_difference": delta / b.area,
            "same_2011_boundary_within_0_01pct": delta / max(1, b.area) <= 0.0001,
            "local_rank": x["attrs"]["Rankv2"],
            "official_rank": float(official[key]["SIMD_rank"]),
            "phs_official_rank": int(phs[key]["SIMD2020V2Rank"]),
            "rank_matches_both_sources": float(official[key]["SIMD_rank"])
            == float(x["attrs"]["Rankv2"])
            == int(phs[key]["SIMD2020V2Rank"]),
        }
    )
csvout("DataZone_2011边界与排名双源核验.csv", boundary_check)
print(
    "Boundary checks",
    sum(r["same_2011_boundary_within_0_01pct"] for r in boundary_check),
    "rank double matches",
    sum(r["rank_matches_both_sources"] for r in boundary_check),
    flush=True,
)
d = ogr.Open(str(sources["nrfa_local"]))
nrfa = getgeom(d.GetLayer(0).GetNextFeature())
refpath = next((evi / "NRFA_19006_reference").glob("*.shp"))
d = ogr.Open(str(refpath))
nrfa_ref = getgeom(d.GetLayer(0).GetNextFeature())
nrfa_delta = nrfa.symmetric_difference(nrfa_ref).area
d = ogr.Open(str(sources["pva"]))
pva = getgeom(d.GetLayer(0).GetNextFeature())
(order_file,) = evi.glob("contents_order_*.txt")
order_id = order_file.stem.removeprefix("contents_order_")
contents = order_file.read_text(encoding="utf-8", errors="replace")
section = contents.split("Folder:           ngd-bld_6136032")[1].split(
    "-------------------------------------------------------------------------------"
)[0]
coords = [
    float(v)
    for v in re.search(r"Extent:\s+([\d.]+), ([\d.]+) - ([\d.]+), ([\d.]+)", section).groups()
]
supply = box(*coords)
dzunion = union_all([x["geom"] for x in dz.values()])
study = nrfa.intersection(supply).intersection(dzunion)
assert study.is_valid and study.area > 0
print(
    "Study km2",
    study.area / 1e6,
    "supply bounds",
    coords,
    "NRFA reference delta",
    nrfa_delta,
    flush=True,
)
# New verification package. Refuse to overwrite any existing package silently.
gp = space / "ModuleA_数据核验.gpkg"
if gp.exists():
    raise RuntimeError("Output package already exists; use a new version before rerunning")
driver = ogr.GetDriverByName("GPKG")
gpds = driver.CreateDataSource(str(gp))
sr = osr.SpatialReference()
sr.ImportFromEPSG(27700)
dictionary = []


def write_layer(name, records, desc):
    records = list(records)
    if not records:
        return
    keys = [k for k in records[0] if k != "geom"]
    ly = gpds.CreateLayer(name, sr, ogr.wkbUnknown)
    for key in keys:
        vals = [r.get(key) for r in records if r.get(key) is not None]
        v = vals[0] if vals else None
        typ = (
            ogr.OFTInteger64
            if isinstance(v, (bool, int, np.integer))
            else ogr.OFTReal
            if isinstance(v, (float, np.floating))
            else ogr.OFTString
        )
        ly.CreateField(ogr.FieldDefn(key, typ))
        dictionary.append(
            {
                "layer": name,
                "field": key,
                "ogr_type": ogr.GetFieldTypeName(typ),
                "description": desc.get(key, ""),
                "null_semantics": "unknown/not applicable; never implicitly zero",
            }
        )
    ly.StartTransaction()
    for r in records:
        f = ogr.Feature(ly.GetLayerDefn())
        for k in keys:
            v = r.get(k)
            if v is not None:
                f.SetField(
                    k,
                    int(v)
                    if isinstance(v, (bool, np.integer))
                    else float(v)
                    if isinstance(v, np.floating)
                    else v,
                )
        f.SetGeometry(ogr.CreateGeometryFromWkb(to_wkb(r["geom"])))
        ly.CreateFeature(f)
    ly.CommitTransaction()
    print("Written", name, len(records), flush=True)


write_layer(
    "study_boundary",
    [
        {
            "geom": study,
            "area_id": "WOL_MURRAYFIELD_NGD_2025_V1",
            "area_m2": study.area,
            "scope_rule": "NRFA19006 intersection documented NGD order rectangle intersection matched 2011 DataZone coverage",
        }
    ],
    {
        "area_id": "Frozen study scope identifier",
        "area_m2": "Planar area in EPSG:27700; m2",
        "scope_rule": "Deterministic inclusion rule",
    },
)
write_layer(
    "building_supply_boundary",
    [{"geom": supply, "order_id": order_id, "area_m2": supply.area}],
    {
        "order_id": f"Digimap order documented in {order_file.name}",
        "area_m2": "Documented order rectangle area; not object envelope",
    },
)
write_layer(
    "nrfa19006_catchment",
    [{"geom": nrfa, "station_id": "19006", "area_m2": nrfa.area}],
    {
        "station_id": "Murrayfield gauging-station upstream catchment, not entire river basin",
        "area_m2": "m2",
    },
)
write_layer(
    "pva_reference_only",
    [{"geom": pva, "use_role": "reference_only", "area_m2": pva.area}],
    {"use_role": "Not used as hydrological study boundary", "area_m2": "m2"},
)
# Scenario layers are independently read; invalid depth is retained and never called zero.
flood = {}
scenario_stats = []
d = ogr.Open(str(sources["flood"]))
for code, suffix, label in [
    ("PD", "M", "Present Day"),
    ("CC", "M_CC", "2080s High Emissions, 67th percentile"),
]:
    flood[code] = {}
    for metric, part in [("extent", "EXTENT"), ("depth", "DEPTH")]:
        name = f"FRM_FH_RIVER_{part}_{suffix}"
        l = d.GetLayerByName(name)
        l.SetSpatialFilterRect(*study.bounds)
        rec = []
        repairs = []
        for f in l:
            g = getgeom(f)
            if g is None or g.is_empty:
                continue
            if not g.is_valid:
                fixed = make_valid(g)
                repairs.append(
                    {
                        "source_layer": name,
                        "source_fid": f.GetFID(),
                        "before_m2": g.area,
                        "after_m2": fixed.area,
                        "reason": shapely.is_valid_reason(g),
                    }
                )
                g = fixed
            if not g.intersects(study):
                continue
            clipped = g.intersection(study)
            if clipped.area <= 0:
                continue
            assert (
                f.GetField("PROB") == suffix
                and f.GetField("SOURCE") == "River"
                and f.GetField("VERSION") == "v3_0"
            )
            grid = f.GetField("GRIDCODE")
            band = f.GetField("BAND_DESC")
            rec.append(
                {
                    "geom": clipped,
                    "source_fid": f.GetFID(),
                    "scenario_id": "SEPA_RIVER_" + suffix + "_V3_0",
                    "gridcode": grid,
                    "band_desc": band,
                    "data_available": grid != 999,
                    "source_scenario": f.GetField("SCENARIO"),
                    "source_version": f.GetField("VERSION"),
                }
            )
        flood[code][metric] = rec
        write_layer(
            code.lower() + "_" + metric,
            rec,
            {
                "source_fid": "Original feature ID in registered source layer",
                "scenario_id": "Immutable scenario identifier; PD and CC never combined",
                "gridcode": "SEPA classification; 999 unavailable/inappropriate, not depth",
                "band_desc": "Original class description",
                "data_available": "False for code 999",
                "source_scenario": "Original SEPA scenario",
                "source_version": "Original SEPA release",
            },
        )
        if repairs:
            csvout(code + "_" + metric + "_geometry_repairs.csv", repairs)
        for grid in sorted(set(r["gridcode"] for r in rec)):
            rr = [r for r in rec if r["gridcode"] == grid]
            u = union_all([r["geom"] for r in rr])
            scenario_stats.append(
                {
                    "scenario_id": "SEPA_RIVER_" + suffix + "_V3_0",
                    "metric": metric,
                    "gridcode": grid,
                    "band_desc": rr[0]["band_desc"],
                    "clipped_feature_count": len(rr),
                    "unique_area_m2": u.area,
                    "fraction_of_study": u.area / study.area,
                }
            )
csvout("洪水情景与分档覆盖核验.csv", scenario_stats)


def fu(code, metric, available):
    return union_all([r["geom"] for r in flood[code][metric] if r["data_available"] == available])


extent = fu("PD", "extent", True)
extent_bad = fu("PD", "extent", False)
depth = fu("PD", "depth", True)
depth_missing = fu("PD", "depth", False)
dep_all = union_all([depth, depth_missing])
depth_conflict = depth.intersection(depth_missing)
# Inventory all raw Building objects; no building-part or category-layer mixing.
d = ogr.Open(str(sources["building"]))
l = d.GetLayerByName("Building")
allids = []
versions = Counter()
states = Counter()
bad = []
bld = []
hashes = defaultdict(list)
empty = zero = 0
for f in l:
    oid = f.GetField("osid")
    allids.append(oid)
    versions[str(f.GetField("versiondate"))] += 1
    states[str(f.GetField("physicalstate"))] += 1
    g = getgeom(f)
    if g is None or g.is_empty:
        empty += 1
        continue
    if g.area <= 0:
        zero += 1
        continue
    if not g.is_valid:
        bad.append({"object_id": oid, "reason": shapely.is_valid_reason(g)})
        continue
    hashes[hashlib.sha256(to_wkb(normalize(g))).hexdigest()].append(oid)
    if not g.intersects(study) or g.intersection(study).area <= 0:
        continue
    bld.append(
        {
            "geom": g,
            "object_id": oid,
            "source_fid": f.GetFID(),
            "source_area_m2": f.GetField("geometry_area_m2"),
            "source_geometry_m2": g.area,
            "version_date": f.GetField("versiondate"),
            "physical_state": f.GetField("physicalstate"),
            "building_use": f.GetField("buildinguse"),
            "description": f.GetField("description"),
        }
    )
write_layer(
    "building_candidates",
    bld,
    {
        "object_id": "Original NGD Building OSID; not property/household ID",
        "source_fid": "Original GPKG feature ID",
        "source_area_m2": "Original NGD geometry_area_m2",
        "source_geometry_m2": "Measured original footprint area in m2; NOT clipped/exposed area",
        "version_date": "Feature version date; not acquisition date",
        "physical_state": "Original NGD state",
        "building_use": "Original classification, not inferred from map",
        "description": "Original description",
    },
)
csvout("建筑无效几何.csv", bad, ["object_id", "reason"])
geomdups = [
    {"geometry_sha256": k, "object_ids": ";".join(v), "count": len(v)}
    for k, v in hashes.items()
    if len(v) > 1
]
csvout("建筑相同几何检查.csv", geomdups, ["geometry_sha256", "object_ids", "count"])
tree = STRtree([r["geom"] for r in bld])
bg = [r["geom"] for r in bld]
communities = []
dzrecords = []
for key, x in dz.items():
    g = x["geom"]
    cut = g.intersection(study)
    if cut.area <= 0:
        continue
    ref = official[key]
    idx = tree.query(cut, predicate="intersects")
    n = sum(bg[i].intersection(cut).area > 0 for i in idx)
    ex = cut.intersection(extent)
    exarea = ex.area
    validdepth = ex.intersection(depth).area
    coverage = cut.area / g.area
    badarea = 0.0 if extent_bad.is_empty else cut.intersection(extent_bad).area
    pilot_exposed = (
        sum(bg[i].intersection(ex).area > 0 for i in tree.query(ex, predicate="intersects"))
        if exarea > 0
        else 0
    )
    row = {
        "data_zone_id": key,
        "data_zone_name": ref["data_zone_name"],
        "simd_rank": int(float(ref["SIMD_rank"])),
        "simd_decile": int(ref["SIMD_decile"]),
        "study_coverage_ratio": coverage,
        "community_area_m2": g.area,
        "community_in_study_m2": cut.area,
        "building_candidate_count": n,
        "flood_extent_m2": exarea,
        "extent_inappropriate_m2": badarea,
        "depth_known_in_extent_m2": validdepth,
        "depth_coverage_of_flood_extent": validdepth / exarea if exarea > 0 else None,
        "missing_depth_in_extent_m2": ex.intersection(depth_missing).area,
        "depth_unclassified_in_extent_m2": ex.difference(dep_all).area,
        "exposure_comparable": coverage >= 0.95 and n > 0 and badarea <= 0.01,
        "positive_flood_extent": exarea > 0,
        "geometry_valid": g.is_valid,
    }
    row["pilot_exposed_building_count"] = pilot_exposed
    communities.append(row)
    dzrecords.append({"geom": g, **row})
flood_eligible = [r for r in communities if r["exposure_comparable"] and r["positive_flood_extent"]]
eligible = [r for r in flood_eligible if r["pilot_exposed_building_count"] > 0]
# Deterministic geographic spread: choose five approximately evenly spaced northing positions,
# from all eligible communities. No ranking or future exposure output is used to cherry-pick.
eligible.sort(key=lambda r: (dz[r["data_zone_id"]]["geom"].centroid.y, r["data_zone_id"]))
assert len(eligible) >= 5, "Fewer than five comparable communities"
picked = [eligible[int(round(i * (len(eligible) - 1) / 4))]["data_zone_id"] for i in range(5)]
for r in communities:
    r["recommended_five"] = r["data_zone_id"] in picked
for r in dzrecords:
    r["recommended_five"] = r["data_zone_id"] in picked
csvout("全部候选社区_覆盖与可比性.csv", sorted(communities, key=lambda r: r["data_zone_id"]))
csvout("建议五社区.csv", [r for r in communities if r["recommended_five"]])
write_layer(
    "community_candidates",
    dzrecords,
    {
        "data_zone_id": "2011 Data Zone code",
        "data_zone_name": "Official reference name",
        "simd_rank": "Official overall SIMD2020v2 rank; 1 most deprived, 6976 least",
        "simd_decile": "Official national decile; 1 most deprived",
        "study_coverage_ratio": "Area(community intersect study)/full community area",
        "community_area_m2": "Full original 2011 community area",
        "community_in_study_m2": "Community area inside study; m2",
        "building_candidate_count": "Number of distinct input building IDs positively intersecting community within study; NOT exposed count",
        "flood_extent_m2": "Positive valid flood extent area, NOT building-exposed area",
        "extent_inappropriate_m2": "Area with SEPA extent GRIDCODE999",
        "depth_known_in_extent_m2": "Flood extent area with an available depth band",
        "depth_coverage_of_flood_extent": "Known-depth area divided by valid flood extent area; null if no flood extent",
        "missing_depth_in_extent_m2": "Flood extent area explicitly mapped depth unavailable",
        "depth_unclassified_in_extent_m2": "Flood extent area not in local queried depth polygons",
        "exposure_comparable": "Study area coverage >=95%, buildings >0, inappropriate extent <=0.01m2; does not require depth",
        "positive_flood_extent": "Flood extent positive; not proof any building exposed",
        "geometry_valid": "Validity of full community polygon",
        "recommended_five": "Deterministic geographically spread five for initial comparison",
    },
)
write_layer("recommended_five", [r for r in dzrecords if r["recommended_five"]], {})
gpds = None
csvout("空间数据字段字典.csv", dictionary)
quality = {
    "created_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "shapely_version": shapely.__version__,
    "gdal_version": gdal.VersionInfo("--version"),
    "source_root": str(root),
    "nrfa_reference_symmetric_difference_m2": nrfa_delta,
    "documented_supply_bounds": coords,
    "documented_supply_area_km2": supply.area / 1e6,
    "study_area_km2": study.area / 1e6,
    "study_is_valid": study.is_valid,
    "study_boundary_rule": f"NRFA19006 ∩ NGD order {order_id} rectangle ∩ matched 2011 DataZone coverage",
    "pva_used_to_define_study": False,
    "local_2011_boundary_matches": sum(
        r["same_2011_boundary_within_0_01pct"] for r in boundary_check
    ),
    "local_overall_rank_matches_both_official_sources": sum(
        r["rank_matches_both_sources"] for r in boundary_check
    ),
    "building_raw_count": len(allids),
    "building_unique_ids": len(set(allids)),
    "building_missing_ids": sum(not v for v in allids),
    "building_invalid_geometry": len(bad),
    "building_empty_geometry": empty,
    "building_zero_area": zero,
    "building_identical_geometry_groups": len(geomdups),
    "building_state_counts": dict(states),
    "building_feature_version_counts": dict(versions),
    "building_study_candidates": len(bld),
    "community_candidates": len(communities),
    "exposure_comparable_communities": sum(r["exposure_comparable"] for r in communities),
    "comparable_communities_with_flood_extent": len(flood_eligible),
    "comparable_communities_with_pilot_exposed_buildings": len(eligible),
    "recommended_five": picked,
    "pd_valid_flood_extent_m2": extent.area,
    "pd_inappropriate_extent_m2": extent_bad.area,
    "pd_known_depth_in_extent_m2": extent.intersection(depth).area,
    "pd_known_depth_fraction_of_extent": extent.intersection(depth).area / extent.area,
    "pd_explicit_missing_depth_in_extent_m2": extent.intersection(depth_missing).area,
    "pd_depth_unclassified_in_extent_m2": extent.difference(dep_all).area,
    "pd_known_and_missing_depth_overlap_m2": depth_conflict.area,
    "loss_ready_default": False,
    "loss_ready_reason": "Available depth is categorical, with incomplete coverage. No approved band-to-depth rule or D agreement. Exposure remains supported.",
    "elapsed_seconds": time.time() - start,
}
savejson(out / "05_报告/核验指标.json", quality)
savejson(
    out / "04_配置与字典/analysis_config.json",
    {
        "config_version": "1.0.0",
        "data_version": "moduleA-2026-11-11-step1-v1",
        "area_id": "WOL_MURRAYFIELD_NGD_2025_V1",
        "crs": "EPSG:27700",
        "area_unit": "m2",
        "spatial_package": "../03_空间核验/ModuleA_数据核验.gpkg",
        "study_boundary_layer": "study_boundary",
        "building_source_id": "OS_NGD_BUILDING_6136032_MAY2025",
        "building_layer": "building_candidates",
        "community_layer": "community_candidates",
        "community_geography": "2011 Data Zones",
        "simd_version": "2020v2",
        "simd_source": "Scottish Government official CSV; overall rank cross-checked with PHS2020v2",
        "main_scenario_id": "SEPA_RIVER_M_V3_0",
        "scenario_ids": ["SEPA_RIVER_M_V3_0", "SEPA_RIVER_M_CC_V3_0"],
        "scenarios": {
            "SEPA_RIVER_M_V3_0": {
                "source": "River",
                "prob": "M",
                "scenario": "Present Day",
                "return_period_years": 200,
                "aep": 0.005,
                "version": "v3_0",
                "extent_layer": "pd_extent",
                "depth_layer": "pd_depth",
            },
            "SEPA_RIVER_M_CC_V3_0": {
                "source": "River",
                "prob": "M_CC",
                "scenario": "2080s High Emissions, 67th percentile",
                "return_period_years": 200,
                "aep": 0.005,
                "version": "v3_0",
                "extent_layer": "cc_extent",
                "depth_layer": "cc_depth",
                "usage": "separate secondary scenario; never merge with present day",
            },
        },
        "rules": {
            "exposure": "strict positive planar area intersection after scenario extent dissolve; boundary touch excluded",
            "depth_kind": "categorical",
            "depth_missing_codes": [999],
            "missing_depth_value": None,
            "band_to_continuous_depth_conversion": None,
            "loss_ready_default": False,
            "community_comparison_min_study_coverage_ratio": 0.95,
            "community_counts_additive": False,
            "area_tolerance_for_future_validation": "max(0.01 m2,0.001 * reference_area); freeze after development, not map accuracy",
        },
        "recommended_community_ids": picked,
        "implementation_status": "step1_data_verification_only; no query_exposure implementation or final exposure outputs",
        "source_paths": {k: str(v.relative_to(root)) for k, v in sources.items()},
    },
)
print(json.dumps(quality, ensure_ascii=False), flush=True)
