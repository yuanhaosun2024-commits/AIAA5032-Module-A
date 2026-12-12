"""Module A step 2. Deterministic planar overlay; no precision snapping or repairs.
Run with QGIS Python, --output pointing to a NEW directory.
Read the verified baseline without modifying it.
"""

from pathlib import Path
import argparse, csv, datetime, hashlib, itertools, json, platform, shutil, sqlite3, sys, time, traceback
from collections import defaultdict
import numpy as np
import shapely
from shapely import from_wkb, to_wkb, union_all, normalize
from shapely.geometry import GeometryCollection
from shapely.strtree import STRtree
from osgeo import ogr, osr, gdal

ogr.UseExceptions()
VERSION = "moduleA-step2-v1.0.0"
EMPTY = GeometryCollection()
BANDS = {1: "<0.3m", 2: "0.3-1.0m", 3: ">1.0m", 999: "explicit_missing"}


def js(p, v):
    p.write_text(json.dumps(v, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def cut(a, b):
    if a.is_empty or b.is_empty or not b.intersects(a):
        return EMPTY
    return a if b.covers(a) else a.intersection(b)


def tol(a):
    return max(0.01, 1e-9 * abs(a))


def read_layer(ds, name):
    ly = ds.GetLayerByName(name)
    assert ly is not None and ly.GetSpatialRef().GetAuthorityCode(None) == "27700", name
    return [dict(f.items(), geom=from_wkb(bytes(f.GetGeometryRef().ExportToWkb()))) for f in ly]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    base = Path(args.baseline)
    out = Path(args.output)
    if out.exists() and any(out.iterdir()):
        raise RuntimeError("Refuse nonempty output directory; select a new version/run directory")
    out.mkdir(parents=True, exist_ok=True)
    for d in [
        "01_输入与配置",
        "02_结果表",
        "03_空间结果",
        "04_质量检查",
        "05_报告",
        "06_代码与日志",
    ]:
        (out / d).mkdir()
    start = time.time()
    checks = []
    exceptions = []
    dictionary = []
    semantic = {}

    def check(name, ok, detail=None):
        checks.append({"check": name, "passed": bool(ok), "detail": detail})
        if not ok:
            raise AssertionError(name + ": " + str(detail))

    def table(name, rows, fields=None):
        rows = list(rows)
        fields = fields or list(rows[0])
        with (out / "02_结果表" / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fields)
            w.writeheader()
            w.writerows(rows)

    try:
        cfgpath = base / "04_配置与字典/analysis_config.json"
        cfg = json.loads(cfgpath.read_text(encoding="utf-8-sig"))
        gp = (cfgpath.parent / cfg["spatial_package"]).resolve()
        inputs = [
            cfgpath,
            gp,
            base / "04_配置与字典/source_registry.json",
            base / "05_报告/第一步_数据核验结论.md",
            base / "05_报告/核验指标.json",
            base / "05_报告/输出验收.json",
            base / "05_报告/重建一致性核验.json",
            base / "02_核验表/输入文件_SHA256清单.csv",
            base / "02_核验表/SIMD2020v2_官方核对基表.csv",
        ]
        manifest = [{"path": str(p), "bytes": p.stat().st_size, "sha256": sha(p)} for p in inputs]
        js(out / "01_输入与配置/input_manifest.json", manifest)
        for p in inputs:
            if p != gp:
                shutil.copy2(p, out / "01_输入与配置" / p.name)
        check(
            "step1_acceptance_passed",
            json.loads(inputs[5].read_text(encoding="utf-8-sig"))["passed"] == 26,
        )
        check(
            "frozen_source_and_scenarios",
            cfg["building_source_id"] == "OS_NGD_BUILDING_6136032_MAY2025"
            and cfg["scenario_ids"] == ["SEPA_RIVER_M_V3_0", "SEPA_RIVER_M_CC_V3_0"],
        )
        rules = {
            "version": VERSION,
            "baseline_config_version": cfg["config_version"],
            "baseline_data_version": cfg["data_version"],
            "area_id": cfg["area_id"],
            "crs": cfg["crs"],
            "area_unit": "m2",
            "exposure_rule": "area > 0 exactly; no tolerance threshold; boundary-only contact excluded",
            "qa_area_tolerance": "max(0.01 m2, 1e-9 * abs(reference area)); arithmetic QA only; does not alter exposure or assign residuals",
            "ratio_denominator": "building footprint intersect study; community ratios use summed building-community footprint area",
            "depth_coverage_denominator": "positive exposed building area; null for no exposure",
            "community_counts_additive": False,
            "depth_kind": "categorical",
            "loss_ready": False,
            "scope_change": None,
            "team_scope_confirmed": False,
            "contribution": "现有数据制作、处理及已有分析成果全部由用户本人完成；本步骤在用户个人成果基础上实现可重复计算。",
            "independent_validation_completed": False,
        }
        js(out / "01_输入与配置/step2_config.json", dict(rules, baseline=cfg))
        ds = ogr.Open(str(gp), 0)
        study = read_layer(ds, "study_boundary")[0]["geom"]
        shapely.prepare(study)
        buildings = sorted(read_layer(ds, cfg["building_layer"]), key=lambda r: r["object_id"])
        communities = sorted(
            read_layer(ds, cfg["community_layer"]), key=lambda r: r["data_zone_id"]
        )
        check(
            "input_geometry_valid",
            all(r["geom"].is_valid and r["geom"].area > 0 for r in buildings + communities)
            and study.is_valid,
        )
        check(
            "input_building_ids",
            len(buildings) == len({r["object_id"] for r in buildings}) == 20288
            and all(r["object_id"] for r in buildings),
        )
        check(
            "input_community_ids",
            len(communities) == len({r["data_zone_id"] for r in communities}) == 134,
        )
        cgeom = [cut(c["geom"], study) for c in communities]
        ctree = STRtree(cgeom)
        cu = union_all(cgeom)
        shapely.prepare(cu)
        gap = study.difference(cu).area
        overlap = sum(g.area for g in cgeom) - cu.area
        check("community_coverage_gap", gap <= tol(study.area), gap)
        check("community_overlap", abs(overlap) <= tol(study.area), overlap)
        gpout = out / "03_空间结果/ModuleA_建筑暴露.gpkg"
        dst = ogr.GetDriverByName("GPKG").CreateDataSource(str(gpout))
        sr = osr.SpatialReference()
        sr.ImportFromEPSG(27700)

        def layer(name, records):
            records = list(records)
            if not records:
                return
            keys = [k for k in records[0] if k != "geom"]
            ly = dst.CreateLayer(name, sr, ogr.wkbUnknown)
            for k in keys:
                vs = [r[k] for r in records if r[k] is not None]
                v = vs[0] if vs else None
                t = (
                    ogr.OFTInteger64
                    if isinstance(v, (int, bool, np.integer))
                    else ogr.OFTReal
                    if isinstance(v, (float, np.floating))
                    else ogr.OFTString
                )
                ly.CreateField(ogr.FieldDefn(k, t))
            ly.StartTransaction()
            hashes = []
            for r in records:
                f = ogr.Feature(ly.GetLayerDefn())
                for k in keys:
                    if r[k] is not None:
                        f.SetField(k, int(r[k]) if isinstance(r[k], (bool, np.integer)) else r[k])
                f.SetGeometry(ogr.CreateGeometryFromWkb(to_wkb(r["geom"])))
                ly.CreateFeature(f)
                attrs = {k: r[k] for k in keys}
                hashes.append(
                    hashlib.sha256(
                        json.dumps(attrs, sort_keys=True, ensure_ascii=False).encode()
                        + to_wkb(normalize(r["geom"]))
                    ).hexdigest()
                )
            ly.CommitTransaction()
            semantic[name] = {
                "count": len(records),
                "semantic_sha256": hashlib.sha256("".join(sorted(hashes)).encode()).hexdigest(),
            }
            print("Written", name, len(records), flush=True)

        layer("study_boundary", [{"geom": study, "area_id": cfg["area_id"]}])
        bbase = []
        assoc = []
        bg = []
        parts = defaultdict(list)
        multi = []
        unassigned = []
        for bi, b in enumerate(buildings):
            g = cut(b["geom"], study)
            bg.append(g)
            oid = b["object_id"]
            local = []
            for ci in sorted(ctree.query(g, predicate="intersects")):
                p = cut(g, cgeom[ci])
                if p.area <= 0:
                    continue
                row = {
                    "object_id": oid,
                    "data_zone_id": communities[ci]["data_zone_id"],
                    "building_part_m2": p.area,
                    "fraction_of_study_building": p.area / g.area,
                    "geom": p,
                }
                local.append(row)
                assoc.append(row)
                parts[bi].append(row)
            residual = 0.0 if cu.covers(g) else g.difference(cu).area
            delta = sum(r["building_part_m2"] for r in local) - g.area
            check(
                "building_conservation:" + oid,
                abs(delta) <= tol(g.area) and residual <= tol(g.area),
                {"signed_delta_m2": delta, "unassigned_m2": residual},
            )
            if residual > 0:
                unassigned.append(
                    {"object_id": oid, "unassigned_m2": residual, "signed_split_delta_m2": delta}
                )
            if len(local) > 1:
                multi.append(
                    {
                        "object_id": oid,
                        "community_count": len(local),
                        "community_ids": ";".join(r["data_zone_id"] for r in local),
                    }
                )
            bbase.append(
                {
                    **{k: v for k, v in b.items() if k != "geom"},
                    "building_source_id": cfg["building_source_id"],
                    "area_id": cfg["area_id"],
                    "study_building_m2": g.area,
                    "study_fraction_of_original": g.area / b["geom"].area,
                    "community_count": len(local),
                    "unassigned_m2": residual,
                    "split_signed_delta_m2": delta,
                    "geom": g,
                }
            )
        layer("buildings_in_study", bbase)
        layer("building_community_parts", assoc)
        table("building_base.csv", ({k: v for k, v in r.items() if k != "geom"} for r in bbase))
        table(
            "building_community.csv", ({k: v for k, v in r.items() if k != "geom"} for r in assoc)
        )
        table(
            "cross_community_objects.csv", multi, ["object_id", "community_count", "community_ids"]
        )
        table(
            "unassigned_building_residuals.csv",
            unassigned,
            ["object_id", "unassigned_m2", "signed_split_delta_m2"],
        )
        objects = []
        splitrows = []
        depth_rows = []
        summaries = []
        totals = []
        floodstats = []
        tiny = []
        for sid, sc in cfg["scenarios"].items():
            exsrc = read_layer(ds, sc["extent_layer"])
            dsrc = read_layer(ds, sc["depth_layer"])
            check("scenario_lineage:" + sid, all(r["scenario_id"] == sid for r in exsrc + dsrc))
            ext = union_all([r["geom"] for r in exsrc if r["data_available"]])
            bad = union_all([r["geom"] for r in exsrc if not r["data_available"]])
            check("extent_coverage_available:" + sid, bad.area == 0, {"inappropriate_m2": bad.area})
            check("depth_codes:" + sid, set(r["gridcode"] for r in dsrc) <= set(BANDS))
            bands = {
                code: cut(union_all([r["geom"] for r in dsrc if r["gridcode"] == code]), ext)
                for code in BANDS
            }
            conflicts = {
                f"{a}:{b}": cut(bands[a], bands[b]).area
                for a, b in itertools.combinations(BANDS, 2)
            }
            check(
                "depth_cross_band_overlap:" + sid,
                max(conflicts.values()) <= tol(ext.area),
                conflicts,
            )
            known = union_all([bands[k] for k in (1, 2, 3)])
            shapely.prepare(ext)
            shapely.prepare(known)
            [shapely.prepare(g) for g in bands.values()]
            all_depth = union_all(list(bands.values()))
            unc = ext.difference(all_depth)
            floodstats.append(
                {
                    "scenario_id": sid,
                    "dissolved_extent_m2": ext.area,
                    "sum_input_extent_m2": sum(
                        r["geom"].area for r in exsrc if r["data_available"]
                    ),
                    "extent_unavailable_m2": bad.area,
                    "known_depth_m2": known.area,
                    "explicit_missing_m2": bands[999].area,
                    "unclassified_m2": unc.area,
                    "cross_band_overlap_m2": sum(conflicts.values()),
                }
            )
            layer(
                sc["extent_layer"] + "_dissolved",
                [{"geom": ext, "scenario_id": sid, "area_m2": ext.area}],
            )
            layer(
                sc["depth_layer"] + "_bands",
                [
                    {"geom": g, "scenario_id": sid, "gridcode": k, "band": BANDS[k]}
                    for k, g in bands.items()
                    if not g.is_empty
                ],
            )
            dtree = STRtree([r["geom"] for r in dsrc])
            scobjs = []
            scparts = []
            splitgeom = []
            for bi, (b, g) in enumerate(zip(buildings, bg)):
                e = cut(g, ext)
                ea = e.area
                ba = g.area
                knowna = cut(e, known).area
                missing = cut(e, bands[999]).area
                unknown = cut(e, unc).area
                row = {
                    "object_id": b["object_id"],
                    "scenario_id": sid,
                    "area_id": cfg["area_id"],
                    "building_source_id": cfg["building_source_id"],
                    "extent_source_layer": sc["extent_layer"],
                    "depth_source_layer": sc["depth_layer"],
                    "source_version": sc["version"],
                    "study_building_m2": ba,
                    "exposed_m2": ea,
                    "exposed_ratio": ea / ba,
                    "is_exposed": ea > 0,
                    "boundary_touch_only": ea == 0 and g.intersects(ext),
                    "exposure_status": "exposed" if ea > 0 else "valid_zero",
                    "depth_known_m2": knowna,
                    "depth_explicit_missing_m2": missing,
                    "depth_unclassified_m2": unknown,
                    "depth_known_ratio": knowna / ea if ea > 0 else None,
                    "depth_coverage_reason": None if ea > 0 else "no_exposure",
                    "loss_ready": False,
                }
                for k in (1, 2, 3):
                    row["depth_band_" + str(k) + "_m2"] = cut(e, bands[k]).area
                check(
                    "exposure_bounds:" + sid + ":" + b["object_id"],
                    ea >= 0 and ea <= ba + tol(ba) and 0 <= row["exposed_ratio"] <= 1 + 1e-12,
                )
                check(
                    "depth_conservation:" + sid + ":" + b["object_id"],
                    abs(knowna + missing + unknown - ea) <= tol(ea)
                    and abs(sum(row["depth_band_" + str(k) + "_m2"] for k in (1, 2, 3)) - knowna)
                    <= tol(ea),
                )
                if 0 < ea <= 0.01:
                    tiny.append(
                        {
                            "object_id": b["object_id"],
                            "scenario_id": sid,
                            "exposed_m2": ea,
                            "note": "Retained strict-positive exposure, no threshold applied",
                        }
                    )
                objects.append(row)
                scobjs.append(dict(row, geom=e) if ea > 0 else row)
                if ea > 0:
                    candidates = dtree.query(e, predicate="intersects")
                    for k in BANDS:
                        ar = cut(e, bands[k]).area
                        # Keep zeros too: four rows per exposed object, with original contributing feature IDs.
                        fids = sorted(
                            {
                                int(dsrc[i]["source_fid"])
                                for i in candidates
                                if dsrc[i]["gridcode"] == k and cut(e, dsrc[i]["geom"]).area > 0
                            }
                        )
                        depth_rows.append(
                            {
                                "object_id": b["object_id"],
                                "scenario_id": sid,
                                "gridcode": k,
                                "band": BANDS[k],
                                "area_m2": ar,
                                "fraction_of_exposed": ar / ea,
                                "source_layer": sc["depth_layer"],
                                "source_fids_json": json.dumps(fids),
                                "source_version": sc["version"],
                                "loss_ready": False,
                            }
                        )
                allocated = []
                for p in parts[bi]:
                    pe = cut(p["geom"], ext)
                    pa = pe.area
                    r = {
                        "object_id": b["object_id"],
                        "data_zone_id": p["data_zone_id"],
                        "scenario_id": sid,
                        "building_part_m2": p["building_part_m2"],
                        "exposed_part_m2": pa,
                        "exposed_ratio": pa / p["building_part_m2"],
                        "is_exposed": pa > 0,
                        "boundary_touch_only": pa == 0 and p["geom"].intersects(ext),
                        "depth_known_m2": cut(pe, known).area,
                        "depth_explicit_missing_m2": cut(pe, bands[999]).area,
                        "depth_unclassified_m2": cut(pe, unc).area,
                        "loss_ready": False,
                    }
                    splitrows.append(r)
                    scparts.append(r)
                    allocated.append(pa)
                    if pa > 0:
                        splitgeom.append(dict(r, geom=pe))
                delta = sum(allocated) - ea
                unexp = (0.0 if cu.covers(e) else e.difference(cu).area) if ea > 0 else 0
                check(
                    "exposure_split_conservation:" + sid + ":" + b["object_id"],
                    abs(delta) <= tol(ea) and unexp <= tol(ea),
                    {"signed_delta_m2": delta, "unassigned_m2": unexp},
                )
            short = "pd" if sid == cfg["main_scenario_id"] else "cc"
            layer(short + "_exposed_buildings", [r for r in scobjs if r["exposed_m2"] > 0])
            layer(short + "_exposed_community_parts", splitgeom)
            grouped = defaultdict(list)
            for r in scparts:
                grouped[r["data_zone_id"]].append(r)
            crows = []
            for c, cg in zip(communities, cgeom):
                rr = grouped[c["data_zone_id"]]
                total = sum(r["building_part_m2"] for r in rr)
                exposed = sum(r["exposed_part_m2"] for r in rr)
                ka = sum(r["depth_known_m2"] for r in rr)
                r = {
                    k: c[k]
                    for k in [
                        "data_zone_id",
                        "data_zone_name",
                        "simd_rank",
                        "simd_decile",
                        "study_coverage_ratio",
                        "community_area_m2",
                        "community_in_study_m2",
                        "recommended_five",
                    ]
                }
                r.update(
                    {
                        "scenario_id": sid,
                        "area_id": cfg["area_id"],
                        "simd_version": "2020v2",
                        "geography": "2011 Data Zones",
                        "study_building_m2": total,
                        "exposed_m2": exposed,
                        "exposed_ratio": exposed / total if total > 0 else None,
                        "ratio_reason": None if total > 0 else "no_buildings_in_study",
                        "building_unique_count": len({x["object_id"] for x in rr}),
                        "exposed_unique_count": len(
                            {x["object_id"] for x in rr if x["is_exposed"]}
                        ),
                        "boundary_touch_unique_count": len(
                            {x["object_id"] for x in rr if x["boundary_touch_only"]}
                        ),
                        "extent_inappropriate_m2": cut(cg, bad).area,
                        "comparison_eligible": c["study_coverage_ratio"] >= 0.95
                        and total > 0
                        and cut(cg, bad).area <= 0.01,
                        "depth_known_m2": ka,
                        "depth_explicit_missing_m2": sum(
                            x["depth_explicit_missing_m2"] for x in rr
                        ),
                        "depth_unclassified_m2": sum(x["depth_unclassified_m2"] for x in rr),
                        "depth_known_ratio": ka / exposed if exposed > 0 else None,
                        "depth_coverage_reason": None if exposed > 0 else "no_exposure",
                        "loss_ready": False,
                    }
                )
                check(
                    "community_summary_bounds:" + sid + ":" + c["data_zone_id"],
                    0 <= exposed <= total + tol(total)
                    and (
                        r["exposed_ratio"] is None
                        if total == 0
                        else 0 <= r["exposed_ratio"] <= 1 + 1e-12
                    ),
                )
                summaries.append(r)
                crows.append(dict(r, geom=cg))
            layer(short + "_community_summary", crows)
            tr = {
                "scenario_id": sid,
                "study_building_m2": sum(g.area for g in bg),
                "exposed_m2": sum(r["exposed_m2"] for r in scobjs),
                "building_unique_count": len(buildings),
                "exposed_unique_count": sum(r["is_exposed"] for r in scobjs),
                "boundary_touch_unique_count": sum(r["boundary_touch_only"] for r in scobjs),
                "sum_community_exposed_counts": sum(r["exposed_unique_count"] for r in crows),
                "depth_known_m2": sum(r["depth_known_m2"] for r in scobjs),
                "depth_explicit_missing_m2": sum(r["depth_explicit_missing_m2"] for r in scobjs),
                "depth_unclassified_m2": sum(r["depth_unclassified_m2"] for r in scobjs),
                "loss_ready": False,
            }
            tr["exposed_ratio"] = tr["exposed_m2"] / tr["study_building_m2"]
            tr["depth_known_ratio"] = (
                tr["depth_known_m2"] / tr["exposed_m2"] if tr["exposed_m2"] else None
            )
            tr["community_building_signed_delta_m2"] = (
                sum(r["study_building_m2"] for r in crows) - tr["study_building_m2"]
            )
            tr["community_exposure_signed_delta_m2"] = (
                sum(r["exposed_m2"] for r in crows) - tr["exposed_m2"]
            )
            check(
                "global_conservation:" + sid,
                abs(tr["community_building_signed_delta_m2"]) <= tol(tr["study_building_m2"])
                and abs(tr["community_exposure_signed_delta_m2"]) <= tol(tr["exposed_m2"]),
            )
            totals.append(tr)
            print("Scenario totals", json.dumps(tr), flush=True)
        table("building_exposure.csv", objects)
        table("building_community_exposure.csv", splitrows)
        table("building_depth_bands.csv", depth_rows)
        table("community_summary.csv", summaries)
        table("recommended_five_summary.csv", [r for r in summaries if r["recommended_five"]])
        table("study_summary.csv", totals)
        table("scenario_coverage.csv", floodstats)
        table(
            "tiny_positive_exposure.csv", tiny, ["object_id", "scenario_id", "exposed_m2", "note"]
        )
        check(
            "object_scenario_uniqueness",
            len(objects)
            == len({(r["object_id"], r["scenario_id"]) for r in objects})
            == 2 * len(buildings),
        )
        check(
            "split_scenario_uniqueness",
            len(splitrows)
            == len({(r["object_id"], r["data_zone_id"], r["scenario_id"]) for r in splitrows})
            == 2 * len(assoc),
        )
        check(
            "community_scenario_uniqueness",
            len(summaries)
            == len({(r["data_zone_id"], r["scenario_id"]) for r in summaries})
            == 268,
        )
        dst = None
        ds = None
        # Reopen delivered files and check geometry, SQL integrity, table cardinalities.
        rd = ogr.Open(str(gpout), 0)
        for ly in rd:
            invalid = 0
            for f in ly:
                g = from_wkb(bytes(f.GetGeometryRef().ExportToWkb()))
                invalid += not g.is_valid or g.area <= 0
            check(
                "output_geometry:" + ly.GetName(),
                invalid == 0,
                {"count": ly.GetFeatureCount(), "invalid_or_nonpositive": invalid},
            )
        rd = None
        with sqlite3.connect("file:" + gpout.as_posix() + "?mode=ro", uri=True) as conn:
            check("gpkg_integrity", conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        for name, expected in [
            ("building_exposure.csv", 40576),
            ("community_summary.csv", 268),
            ("building_community_exposure.csv", len(splitrows)),
        ]:
            with (out / "02_结果表" / name).open(encoding="utf-8-sig", newline="") as f:
                check("csv_rows:" + name, sum(1 for _ in csv.DictReader(f)) == expected)
        check(
            "baseline_inputs_unchanged", all(sha(Path(r["path"])) == r["sha256"] for r in manifest)
        )
        js(out / "04_质量检查/spatial_semantic_digests.json", semantic)
        # Store all arithmetic residuals; compact QA headline avoids tens of thousands of successful rows.
        js(
            out / "04_质量检查/checks.json",
            {
                "checks": len(checks),
                "passed": sum(x["passed"] for x in checks),
                "failed": [x for x in checks if not x["passed"]],
                "records": checks,
            },
        )
        js(
            out / "04_质量检查/qa_summary.json",
            {
                "version": VERSION,
                "passed": True,
                "checks": len(checks),
                "building_count": len(buildings),
                "association_rows": len(assoc),
                "cross_community_objects": len(multi),
                "community_count": len(communities),
                "community_gap_m2": gap,
                "community_signed_overlap_m2": overlap,
                "unassigned_positive_residual_objects": len(unassigned),
                "max_unassigned_building_m2": max(
                    [r["unassigned_m2"] for r in unassigned], default=0
                ),
                "tiny_positive_exposure_count": len(tiny),
                "scenarios": totals,
                "flood_coverage": floodstats,
                "tolerance": rules["qa_area_tolerance"],
                "independent_validation": False,
            },
        )
        js(
            out / "06_代码与日志/environment.json",
            {
                "python": sys.version,
                "executable": sys.executable,
                "platform": platform.platform(),
                "shapely": shapely.__version__,
                "numpy": np.__version__,
                "gdal": gdal.VersionInfo("--version"),
                "created_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "elapsed_seconds": time.time() - start,
                "command": sys.argv,
            },
        )
        shutil.copy2(Path(__file__), out / "06_代码与日志/module_a_step2.py")
        print("PASS", len(checks), "checks; elapsed", time.time() - start, flush=True)
    except Exception:
        js(
            out / "04_质量检查/failure_record.json",
            {"traceback": traceback.format_exc(), "checks": checks[-20:]},
        )
        raise


if __name__ == "__main__":
    main()
