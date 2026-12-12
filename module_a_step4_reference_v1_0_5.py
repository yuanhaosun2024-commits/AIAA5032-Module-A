"""Independent QGIS native overlay. Does NOT import tested implementation or step2."""

from step4_common import *
import sys, time, traceback, platform
from collections import defaultdict
from qgis.core import *
from qgis.PyQt.QtCore import QT_VERSION_STR

app = QgsApplication([], False)
app.initQgis()
sys.path.append(str(Path(QgsApplication.pkgDataPath()) / "python/plugins"))
import processing
from processing.core.Processing import Processing

Processing.initialize()
ctx = QgsProcessingContext()
ctx.setInvalidGeometryCheck(QgsFeatureRequest.GeometryAbortOnInvalid)
events = []


class Feedback(QgsProcessingFeedback):
    def reportError(self, error, fatalError=False):
        events.append(dict(error=error, fatal=fatalError))
        print("GIS message", error, flush=True)


feedback = Feedback()
import argparse

ap = argparse.ArgumentParser()
ap.add_argument("--run-name", default="run6_v1.0.5")
args = ap.parse_args()
assert Path(args.run_name).name == args.run_name
out = OUT / "02_reference" / args.run_name
out.mkdir()
assert not (out / "reference_objects.csv").exists(), "Reference already exists; do not overwrite"


def layer(name):
    l = QgsVectorLayer(str(GP) + "|layername=" + name, name, "ogr")
    assert l.isValid() and l.crs().authid() == "EPSG:27700"
    return l


def polygons(l, name):
    # QGIS memory polygon sink rejects mixed GeometryCollections. Extract only
    # polygon members recursively, retaining original IDs, no snapping/repair.
    result = QgsVectorLayer("MultiPolygon?crs=EPSG:27700", name, "memory")
    pr = result.dataProvider()
    pr.addAttributes([f for f in l.fields() if f.name() != "fid"])
    result.updateFields()
    audit = []

    def components(g):
        if g.isMultipart() or QgsWkbTypes.geometryType(g.wkbType()) == Qgis.GeometryType.Unknown:
            return [p for child in g.asGeometryCollection() for p in components(child)]
        return [g] if QgsWkbTypes.geometryType(g.wkbType()) == Qgis.GeometryType.Polygon else []

    for f in l.getFeatures():
        gg = components(f.geometry())
        area = sum(g.area() for g in gg)
        assert abs(area - f.geometry().area()) <= 1e-8
        audit.append(
            dict(
                source_fid=f["source_fid"],
                original_wkb=QgsWkbTypes.displayString(f.geometry().wkbType()),
                original_area=f.geometry().area(),
                polygon_area=area,
            )
        )
        if gg:
            g = QgsGeometry.collectGeometry(gg)
            g.convertToMultiType()
            nf = QgsFeature(result.fields())
            nf.setAttributes([f[x.name()] for x in result.fields()])
            nf.setGeometry(g)
            assert pr.addFeatures([nf])[0]
    write(out / (name + "_adapter_audit.json"), audit)
    return result


def run(name, alg, params):
    start = time.perf_counter()
    params = {**params, "OUTPUT": "memory:"}
    algobj = QgsApplication.processingRegistry().algorithmById(alg)
    assert algobj, alg

    # Retain human-readable parameters before replacing layer handles.
    def serial(v):
        if isinstance(v, QgsVectorLayer):
            return v.name()
        if isinstance(v, QgsCoordinateReferenceSystem):
            return v.authid()
        if isinstance(v, list):
            return [serial(x) for x in v]
        return v

    evidence = {k: serial(v) for k, v in params.items()}
    result = processing.run(alg, params, context=ctx, feedback=feedback)["OUTPUT"]
    result.setName(name)
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = name
    # Native processing may infer Polygon from the first feature even when later
    # records are MultiPolygon. Declare a compatible polygon family explicitly.
    # Promotion changes storage type only; coordinates and area remain unchanged.
    if QgsWkbTypes.geometryType(result.wkbType()) == Qgis.GeometryType.Polygon:
        options.overrideGeometryType = QgsWkbTypes.MultiPolygon
        options.forceMulti = True
    path = out / (name + ".gpkg")
    assert not path.exists()
    err = QgsVectorFileWriter.writeAsVectorFormatV3(
        result, str(path), ctx.transformContext(), options
    )
    assert err[0] == QgsVectorFileWriter.NoError, err
    events.append(
        dict(
            name=name,
            algorithm=alg,
            parameters=evidence,
            count=result.featureCount(),
            seconds=time.perf_counter() - start,
            path=str(path),
            sha256=sha(path),
        )
    )
    write(out / "processing_log.json", events)
    print(name, result.featureCount(), round(events[-1]["seconds"], 3), flush=True)
    return result


def slim(l, fields, name):
    return run(name, "native:retainfields", dict(INPUT=l, FIELDS=fields))


def clip(a, b, name):
    return run(name, "native:clip", dict(INPUT=a, OVERLAY=b))


def dissolve(a, name):
    return run(name, "native:dissolve", dict(INPUT=a, FIELD=[], SEPARATE_DISJOINT=False))


def areas(l, key):
    d = defaultdict(float)
    for f in l.getFeatures():
        d[f[key]] += f.geometry().area()
    return d


def intersect(a, b, name):
    return run(
        name,
        "native:intersection",
        dict(
            INPUT=a,
            OVERLAY=b,
            INPUT_FIELDS=["object_id"],
            OVERLAY_FIELDS=["data_zone_id"],
            OVERLAY_FIELDS_PREFIX="",
        ),
    )


start = time.perf_counter()
try:
    seal = read(OUT / "01_protocol/freeze_seal.json")
    assert all(sha(OUT / "01_protocol" / x["path"]) == x["sha256"] for x in seal["files"])
    b = slim(layer("building_candidates"), ["object_id"], "input_buildings")
    c = slim(layer("community_candidates"), ["data_zone_id"], "input_communities")
    study = layer("study_boundary")
    bg = clip(b, study, "buildings_clipped")
    cg = clip(c, study, "communities_clipped")
    parts = intersect(bg, cg, "building_community_parts")
    ba = areas(bg, "object_id")
    ca = areas(cg, "data_zone_id")
    origca = areas(c, "data_zone_id")
    origba = areas(b, "object_id")
    partareas = defaultdict(float)
    for f in parts.getFeatures():
        ar = f.geometry().area()
        if ar > 0:
            partareas[f["object_id"], f["data_zone_id"]] += ar
    assoc = defaultdict(list)
    for (oid, cid), ar in partareas.items():
        assoc[oid].append(cid)
    allobjects = []
    allparts = []
    allcommunities = []
    totals = []
    for sid, short in zip(SIDS, ["pd", "cc"]):
        original_extent = layer(short + "_extent")
        boundary_flood = QgsGeometry.unaryUnion(
            [f.geometry() for f in original_extent.getFeatures() if f["data_available"] == 1]
        )
        ext = run(
            short + "_valid_extent",
            "native:extractbyexpression",
            dict(
                INPUT=polygons(original_extent, short + "_extent_polygon_adapter"),
                EXPRESSION='"data_available" = 1',
            ),
        )
        ext = dissolve(ext, short + "_dissolved_extent")
        eg = clip(bg, ext, short + "_exposed_buildings")
        ea = areas(eg, "object_id")
        ep = clip(parts, ext, short + "_exposed_parts")
        epa = defaultdict(float)
        for f in ep.getFeatures():
            ar = f.geometry().area()
            if ar > 0:
                epa[f["object_id"], f["data_zone_id"]] += ar
        bands = {}
        bandmaps = {}
        for code in [1, 2, 3, 999]:
            dep = run(
                f"{short}_depth_{code}_selected",
                "native:extractbyexpression",
                dict(
                    INPUT=polygons(layer(short + "_depth"), short + "_depth_polygon_adapter"),
                    EXPRESSION=f'"gridcode" = {code}',
                ),
            )
            dep = dissolve(dep, f"{short}_depth_{code}_dissolved")
            dep = clip(dep, ext, f"{short}_depth_{code}_in_extent")
            bands[code] = dep
            bandmaps[code] = areas(clip(eg, dep, f"{short}_building_depth_{code}"), "object_id")
        merged_depth = run(
            short + "_all_depth",
            "native:mergevectorlayers",
            dict(LAYERS=list(bands.values()), CRS=QgsCoordinateReferenceSystem("EPSG:27700")),
        )
        all_depth = dissolve(merged_depth, short + "_all_depth_dissolved")
        unclassified = run(
            short + "_unclassified", "native:difference", dict(INPUT=ext, OVERLAY=all_depth)
        )
        unknownmap = areas(clip(eg, unclassified, short + "_building_unclassified"), "object_id")
        flood = boundary_flood
        boundary = {}
        for f in bg.getFeatures():
            boundary[f["object_id"]] = ea.get(f["object_id"], 0) == 0 and f.geometry().intersects(
                flood
            )
        for oid in sorted(ba):
            ex = ea.get(oid, 0)
            known = sum(bandmaps[k].get(oid, 0) for k in [1, 2, 3])
            missing = bandmaps[999].get(oid, 0)
            allobjects.append(
                dict(
                    object_id=oid,
                    scenario_id=sid,
                    study_building_m2=ba[oid],
                    exposed_m2=ex,
                    is_exposed=ex > 0,
                    boundary_touch_only=boundary[oid],
                    community_ids=";".join(sorted(assoc[oid])),
                    community_count=len(assoc[oid]),
                    study_fraction_of_original=ba[oid] / origba[oid],
                    depth_known_m2=known,
                    depth_explicit_missing_m2=missing,
                    depth_unclassified_m2=unknownmap.get(oid, 0),
                    depth_1_m2=bandmaps[1].get(oid, 0),
                    depth_2_m2=bandmaps[2].get(oid, 0),
                    depth_3_m2=bandmaps[3].get(oid, 0),
                )
            )
        for (oid, cid), ar in sorted(partareas.items()):
            allparts.append(
                dict(
                    object_id=oid,
                    data_zone_id=cid,
                    scenario_id=sid,
                    building_part_m2=ar,
                    exposed_part_m2=epa.get((oid, cid), 0),
                )
            )
        for cid in sorted(ca):
            pp = [(oid, ar) for (oid, c), ar in partareas.items() if c == cid]
            total = sum(ar for oid, ar in pp)
            ex = sum(epa.get((oid, cid), 0) for oid, ar in pp)
            allcommunities.append(
                dict(
                    data_zone_id=cid,
                    scenario_id=sid,
                    study_building_m2=total,
                    exposed_m2=ex,
                    building_unique_count=len(pp),
                    exposed_unique_count=sum(epa.get((oid, cid), 0) > 0 for oid, ar in pp),
                    exposed_ratio=ex / total if total else None,
                    study_coverage_ratio=ca[cid] / origca[cid],
                )
            )
        totals.append(
            dict(
                scenario_id=sid,
                building_unique_count=len(ba),
                exposed_unique_count=sum(ar > 0 for ar in ea.values()),
                study_building_m2=sum(ba.values()),
                exposed_m2=sum(ea.values()),
                community_exposed_m2=sum(epa.values()),
                signed_conservation_residual_m2=sum(epa.values()) - sum(ea.values()),
            )
        )
    table(out / "reference_objects.csv", allobjects)
    table(out / "reference_associations.csv", allparts)
    table(out / "reference_communities.csv", allcommunities)
    table(out / "reference_study.csv", totals)
    write(
        out / "reference_seal.json",
        dict(
            completed_at_utc=now(),
            qgis=Qgis.QGIS_VERSION,
            geos=Qgis.geosVersion(),
            python=sys.version,
            qt=QT_VERSION_STR,
            platform=platform.platform(),
            seconds=time.perf_counter() - start,
            input_sha256=sha(GP),
            protocol_sha256=sha(OUT / "01_protocol/protocol_v1.json"),
            files=[dict(path=p.name, sha256=sha(p)) for p in sorted(out.glob("*.csv"))],
            independent_implementation=True,
            independent_person=False,
        ),
    )
    write(
        OUT / "02_reference/latest_reference.json",
        dict(path=str(out), version="1.0.5", seal_sha256=sha(out / "reference_seal.json")),
    )
    print("REFERENCE COMPLETE", totals, flush=True)
except Exception:
    write(
        out / ("failure_" + str(time.time_ns()) + ".json"),
        dict(at=now(), traceback=traceback.format_exc(), events=events),
    )
    raise
