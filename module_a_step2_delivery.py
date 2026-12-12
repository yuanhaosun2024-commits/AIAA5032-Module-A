"""Delivery review and repeat-run comparison; no independent algorithm claim."""

from pathlib import Path
import argparse, csv, json, hashlib, shutil, zipfile, xml.etree.ElementTree as ET
from osgeo import ogr, osr
from shapely import to_wkb
from shapely.geometry import MultiPolygon

ogr.UseExceptions()
from shapely import from_wkb


def js(p, x):
    p.write_text(json.dumps(x, ensure_ascii=False, indent=2), encoding="utf-8")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True)
    ap.add_argument("--compare", required=True)
    a = ap.parse_args()
    out = Path(a.output)
    other = Path(a.compare)
    qa = json.loads((out / "04_质量检查/qa_summary.json").read_text(encoding="utf-8"))
    assert qa["passed"]
    dig = json.loads((out / "04_质量检查/spatial_semantic_digests.json").read_text())
    assert dig == json.loads((other / "04_质量检查/spatial_semantic_digests.json").read_text())
    matches = {
        p.name: sha(p) == sha(other / "02_结果表" / p.name)
        for p in (out / "02_结果表").glob("*.csv")
    }
    assert all(matches.values())
    js(
        out / "04_质量检查/rebuild_comparison.json",
        {
            "passed": True,
            "spatial_layers": dig,
            "csv_byte_identical": matches,
            "other_directory": str(other.resolve()),
            "note": "同一实现的可重复性检查，不是独立算法验证。",
        },
    )
    objs = read(out / "02_结果表/building_exposure.csv")
    parts = read(out / "02_结果表/building_community_exposure.csv")
    com = read(out / "02_结果表/community_summary.csv")
    reviews = []
    for sid in sorted({r["scenario_id"] for r in objs}):
        oo = [r for r in objs if r["scenario_id"] == sid]
        pp = [r for r in parts if r["scenario_id"] == sid]
        cc = [r for r in com if r["scenario_id"] == sid]
        ids = {r["object_id"] for r in oo if float(r["exposed_m2"]) > 0}
        assert ids == {r["object_id"] for r in pp if float(r["exposed_part_m2"]) > 0}
        assert all(
            r["exposure_status"] == "valid_zero"
            and r["depth_known_ratio"] == ""
            and float(r["exposed_ratio"]) == 0
            for r in oo
            if float(r["exposed_m2"]) == 0
        )
        assert all(
            (r["exposed_ratio"] == "" and r["ratio_reason"] == "no_buildings_in_study")
            if float(r["study_building_m2"]) == 0
            else r["exposed_ratio"] != ""
            for r in cc
        )
        assert all(r["loss_ready"] == "False" for r in oo + pp + cc)
        assert (
            abs(sum(float(r["exposed_m2"]) for r in oo) - sum(float(r["exposed_m2"]) for r in cc))
            < 0.01
        )
        reviews.append(
            {
                "scenario_id": sid,
                "checks_passed": [
                    "deduplicated_IDs",
                    "zero_vs_null",
                    "no_building_null",
                    "loss_ready_false",
                    "area_conservation",
                ],
                "unique_exposed": len(ids),
                "no_building_communities": sum(float(r["study_building_m2"]) == 0 for r in cc),
                "zero_exposure_buildings": sum(float(r["exposed_m2"]) == 0 for r in oo),
            }
        )
    js(out / "04_质量检查/output_readback_review.json", reviews)
    meanings = {
        "object_id": "原始NGD Building OSID，非房产或家庭ID",
        "source_fid": "原始建筑FID",
        "source_area_m2": "原始geometry_area_m2属性",
        "source_geometry_m2": "完整原始轮廓实测面积",
        "version_date": "建筑要素原始版本日期",
        "physical_state": "原始建筑状态",
        "building_use": "原始建筑用途",
        "description": "原始建筑描述",
        "building_source_id": "固定主建筑来源",
        "area_id": "冻结研究区标识",
        "study_building_m2": "对象∩研究区面积；社区表为各对象社区拆分面积之和",
        "study_fraction_of_original": "建筑研究区内面积/原始完整轮廓面积",
        "community_count": "正面积相交社区数",
        "unassigned_m2": "研究区内建筑未被社区并集覆盖面积，不强制分配",
        "split_signed_delta_m2": "拆分建筑面积之和减对象研究区内面积",
        "data_zone_id": "2011 Data Zone代码",
        "building_part_m2": "建筑∩研究区∩社区面积",
        "fraction_of_study_building": "建筑社区拆分面积/建筑研究区内面积",
        "community_ids": "分号分隔相交社区ID",
        "scenario_id": "独立洪水情景ID，不跨情景填缺失",
        "extent_source_layer": "第一步空间包范围来源层",
        "depth_source_layer": "第一步空间包水深来源层",
        "source_version": "SEPA版本v3_0",
        "exposed_m2": "对象或社区范围内建筑与有效洪水范围交集面积",
        "exposed_ratio": "暴露面积/同口径建筑面积；不是社区土地面积比例",
        "is_exposed": "面积严格大于0",
        "boundary_touch_only": "有相交但面积恰为0；不计暴露",
        "exposure_status": "exposed或valid_zero，后者为有效范围数据下真实零",
        "depth_known_m2": "暴露区与三个有效水深分档并集交集面积",
        "depth_explicit_missing_m2": "暴露区与GRIDCODE999交集面积",
        "depth_unclassified_m2": "暴露区未被任一已知或明确缺失水深面覆盖面积",
        "depth_known_ratio": "已知水深面积/暴露面积；无暴露为null",
        "depth_coverage_reason": "无暴露时no_exposure，其余null",
        "loss_ready": "固定false；分档不转换连续测量",
        "depth_band_1_m2": "暴露区中<0.3m分档面积",
        "depth_band_2_m2": "暴露区中0.3—1.0m分档面积",
        "depth_band_3_m2": "暴露区中>1.0m分档面积",
        "gridcode": "原始分类码1/2/3；999明确缺失",
        "band": "水深分类含义，非连续值",
        "area_m2": "该对象该水深分档暴露面积",
        "fraction_of_exposed": "分档面积/对象暴露面积",
        "source_layer": "第一步空间包水深来源层",
        "source_fids_json": "正面积贡献的原始SEPA水深FID集合JSON；面积使用合并分档计算",
        "exposed_part_m2": "建筑∩研究区∩社区∩有效洪水范围面积",
        "data_zone_name": "官方参考社区名",
        "simd_rank": "双源核对SIMD2020v2总体排名；1最贫困，6976最不贫困",
        "simd_decile": "官方全国十分位，1最贫困",
        "study_coverage_ratio": "社区∩研究区土地面积/完整社区土地面积",
        "community_area_m2": "完整社区土地面积",
        "community_in_study_m2": "社区∩研究区土地面积",
        "recommended_five": "第一步开发比较清单，非独立测试样本",
        "simd_version": "2020v2",
        "geography": "2011 Data Zones",
        "ratio_reason": "无建筑时no_buildings_in_study，其余null",
        "building_unique_count": "对应范围内正面积建筑唯一OSID数",
        "exposed_unique_count": "对应范围暴露唯一OSID数；社区计数不可相加代替全区",
        "boundary_touch_unique_count": "仅边界接触唯一OSID数",
        "extent_inappropriate_m2": "社区范围GRIDCODE999面积",
        "comparison_eligible": "研究区覆盖>=95%、有建筑、extent不适用<=0.01m²",
        "sum_community_exposed_counts": "各社区暴露唯一数之和，可能超过全区唯一数",
        "community_building_signed_delta_m2": "社区建筑面积之和减全区面积",
        "community_exposure_signed_delta_m2": "社区暴露面积之和减全区面积",
        "dissolved_extent_m2": "同情景有效洪水范围合并后面积",
        "sum_input_extent_m2": "合并前有效范围面面积和，仅审计",
        "extent_unavailable_m2": "洪水范围不适用面积",
        "known_depth_m2": "有效洪水范围内已知水深面积",
        "explicit_missing_m2": "有效范围内明确缺失水深面积",
        "unclassified_m2": "有效范围内未分类水深面积",
        "cross_band_overlap_m2": "不同水深分档两两重叠面积之和",
        "note": "审计备注",
    }
    meanings["signed_split_delta_m2"] = "社区拆分建筑面积之和减建筑研究区内面积（未归属审计表列名）"
    dd = []
    for p in sorted((out / "02_结果表").glob("*.csv")):
        with p.open(encoding="utf-8-sig") as f:
            fields = next(csv.reader(f))
        for k in fields:
            assert k in meanings, (p.name, k)
            dd.append(
                {
                    "table": p.name,
                    "field": k,
                    "description": meanings[k],
                    "unit": "m2"
                    if k.endswith("_m2")
                    else "dimensionless"
                    if "ratio" in k or "fraction" in k
                    else "",
                    "null_semantics": "CSV空白=JSON null；按reason字段解释；0为已计算零；布尔True/False",
                }
            )
    with (out / "01_输入与配置/result_dictionary.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        w = csv.DictWriter(f, list(dd[0]))
        w.writeheader()
        w.writerows(dd)
    gp = out / "03_空间结果/ModuleA_建筑暴露.gpkg"
    ds = ogr.Open(str(gp), 0)
    spatial_dictionary = []
    for layer in ds:
        definition = layer.GetLayerDefn()
        attrs = []
        for i in range(definition.GetFieldCount()):
            field = definition.GetFieldDefn(i)
            key = field.GetName()
            attrs.append(
                {
                    "field": key,
                    "type": field.GetTypeName(),
                    "description": meanings[key]
                    if key != "area_m2"
                    else "该图层几何的EPSG:27700平面面积m²",
                }
            )
        spatial_dictionary.append(
            {
                "layer": layer.GetName(),
                "crs": "EPSG:27700",
                "geometry_scope": "固定研究边界"
                if layer.GetName() == "study_boundary"
                else "研究区内几何；完整社区面积属性另列，建筑几何不代表完整原始轮廓",
                "fields": attrs,
            }
        )
    ds = None
    js(out / "01_输入与配置/spatial_dictionary.json", spatial_dictionary)
    print("Matched all output CSVs and spatial digests. Data dictionaries written.")


if __name__ == "__main__":
    main()
