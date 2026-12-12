"""Read-only Module A location lookup and depth-band checks using QGIS Python."""

import argparse
import json
import math
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from osgeo import ogr
from shapely import from_wkb
from shapely.strtree import STRtree

from qgis.core import (
    QgsApplication,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsCsException,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsVectorLayer,
)

AREA = "WOL_MURRAYFIELD_NGD_2025_V1"
TARGET = "S01008493"
FIVE = ("S01008448", "S01008481", "S01008485", "S01008493", "S01008877")
CODES = (1, 2, 3, 999)
DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−", "-"))


def normalize(name):
    name = unicodedata.normalize("NFKC", name).translate(DASHES).casefold().strip()
    return re.sub(r"\s+", " ", re.sub(r"\s*-\s*", "-", name))


def layer(gpkg, name):
    result = QgsVectorLayer(f"{gpkg}|layername={name}", name, "ogr")
    if not result.isValid() or result.crs().authid() != "EPSG:27700":
        raise ValueError(f"Layer {name} is unavailable or has an unexpected CRS")
    return result


class Locator:
    def __init__(self, path):
        self.community = layer(path, "pd_community_summary")
        boundary_layer = layer(path, "study_boundary")
        (self.scope,) = list(boundary_layer.getFeatures())
        if self.scope["area_id"] != AREA:
            raise ValueError("Unexpected study area")
        self.boundary = self.scope.geometry()
        self.features = {}
        self.names = defaultdict(set)
        for feature in self.community.getFeatures():
            zone = feature["data_zone_id"]
            if zone in self.features or feature.geometry().isEmpty():
                raise ValueError(f"Duplicate or empty Data Zone: {zone}")
            self.features[zone] = feature
            self.names[normalize(feature["data_zone_name"])].add(zone)
            self.names[normalize(zone)].add(zone)

    def result(self, status, zones=(), **extra):
        return {
            "status": status,
            "area_id": AREA,
            "community_ids": sorted(zones),
            **extra,
        }

    def by_name(self, value):
        key = normalize(value)
        ids = self.names.get(key, set())
        if len(ids) == 1:
            return self.result("success", ids, match_type="exact_name_or_id")
        if re.fullmatch(r"s[0-9]{8}", key):
            return self.result("out_of_scope", reason="id_not_in_study_snapshot")
        return self.result("needs_clarification", ids, reason="name_missing_or_ambiguous")

    def transform(self, x, y, source, target):
        return QgsCoordinateTransform(
            QgsCoordinateReferenceSystem(source),
            QgsCoordinateReferenceSystem(target),
            QgsProject.instance(),
        ).transform(QgsPointXY(x, y))

    def by_point(self, x, y, crs):
        if not math.isfinite(x) or not math.isfinite(y):
            return self.result("invalid_input", reason="non_finite_coordinate")
        if crs == "EPSG:4326":
            if not (-180 <= x <= 180 and -90 <= y <= 90):
                return self.result("invalid_input", reason="invalid_longitude_or_latitude")
            try:
                point = self.transform(x, y, crs, "EPSG:27700")
            except QgsCsException:
                return self.result("invalid_input", reason="coordinate_transform_failed")
        elif crs == "EPSG:27700":
            point = QgsPointXY(x, y)
        else:
            return self.result("invalid_input", reason="unsupported_crs")
        if not math.isfinite(point.x()) or not math.isfinite(point.y()):
            return self.result("invalid_input", reason="invalid_transformed_coordinate")
        geometry = QgsGeometry.fromPointXY(point)
        if not self.boundary.intersects(geometry):
            return self.result("out_of_scope", reason="point_outside_study")
        if not self.boundary.contains(geometry):
            return self.result("needs_clarification", reason="point_on_study_boundary")
        matches = [
            zone for zone, feat in self.features.items() if feat.geometry().intersects(geometry)
        ]
        if len(matches) != 1 or not self.features[matches[0]].geometry().contains(geometry):
            return self.result(
                "needs_clarification", matches, reason="point_on_zone_boundary_or_unassigned"
            )
        return self.result("success", matches, match_type="point_containment")


def ogr_geometry(feature):
    return from_wkb(bytes(feature.GetGeometryRef().ExportToWkb()))


def polygon_parts(geometry):
    if geometry.is_empty:
        return
    if geometry.geom_type == "Polygon":
        yield geometry
    elif geometry.geom_type in ("MultiPolygon", "GeometryCollection"):
        for part in geometry.geoms:
            yield from polygon_parts(part)


def depth_band_areas(gpkg):
    ogr.UseExceptions()
    source = ogr.Open(str(gpkg), 0)
    if source is None:
        raise ValueError("Cannot open the frozen GeoPackage")
    output = []
    for short in ("pd", "cc"):
        band_layer = source.GetLayerByName(f"{short}_depth_bands")
        bands = {int(feature["gridcode"]): ogr_geometry(feature) for feature in band_layer}
        if set(bands) - set(CODES):
            raise ValueError(f"Unexpected depth codes: {set(bands)}")
        band_parts = {code: list(polygon_parts(geometry)) for code, geometry in bands.items()}
        band_indexes = {code: STRtree(parts) for code, parts in band_parts.items()}
        selected = set(FIVE)
        for scope, layer_name, source_area, geometry_id in [
            ("study", f"{short}_exposed_buildings", "exposed_m2", None),
            ("community", f"{short}_exposed_community_parts", "exposed_part_m2", "data_zone_id"),
        ]:
            scope_ids = ("STUDY",) if scope == "study" else FIVE
            area_fields = (
                "exposed_m2",
                "depth_known_m2",
                "depth_explicit_missing_m2",
                "depth_unclassified_m2",
            )
            totals = {key: defaultdict(float) for key in scope_ids}
            geometry_layer = source.GetLayerByName(layer_name)
            for feature in geometry_layer:
                key = feature[geometry_id] if geometry_id else "STUDY"
                if geometry_id and key not in selected:
                    continue
                geometry = ogr_geometry(feature)
                stats = totals[key]
                stats["exposed_m2"] += float(feature[source_area])
                for field in area_fields[1:]:
                    stats[field] += float(feature[field])
                for code, index in band_indexes.items():
                    parts = band_parts[code]
                    stats[f"band_{code}_m2"] += sum(
                        geometry.intersection(parts[part]).area
                        for part in index.query(geometry, predicate="intersects")
                    )
            for key in scope_ids:
                stats = totals[key]
                known = sum(stats[f"band_{code}_m2"] for code in (1, 2, 3))
                errors = [
                    abs(known - stats["depth_known_m2"]),
                    abs(stats["band_999_m2"] - stats["depth_explicit_missing_m2"]),
                    abs(
                        known
                        + stats["band_999_m2"]
                        + stats["depth_unclassified_m2"]
                        - stats["exposed_m2"]
                    ),
                ]
                if max(errors) > max(0.01, 1e-9 * stats["exposed_m2"]):
                    raise ValueError(
                        f"Depth-band areas failed reconciliation at {short}/{key}: {errors}"
                    )
                output.append(
                    {
                        "scenario_short": short,
                        "scope": scope,
                        "scope_id": key,
                        **{field: stats[field] for field in area_fields},
                        **{f"band_{code}_m2": stats[f"band_{code}_m2"] for code in CODES},
                        "max_reconciliation_delta_m2": max(errors),
                    }
                )
    return output


def location_cases(locator):
    zone = locator.features[TARGET].geometry()
    interior = zone.intersection(locator.boundary).pointOnSurface().asPoint()
    long_lat = locator.transform(interior.x(), interior.y(), "EPSG:27700", "EPSG:4326")
    edge = next(locator.boundary.vertices())
    bounds = locator.boundary.boundingBox()
    outside = (bounds.xMaximum() + 100, bounds.yMaximum() + 100)
    examples = [
        ("LOC-01", {"name": "Gorgie West - 02"}, "success", [TARGET]),
        ("LOC-02", {"name": "Gorgie West"}, "needs_clarification", []),
        (
            "LOC-03",
            {"x": round(interior.x(), 3), "y": round(interior.y(), 3), "crs": "EPSG:27700"},
            "success",
            [TARGET],
        ),
        (
            "LOC-04",
            {"x": round(long_lat.x(), 8), "y": round(long_lat.y(), 8), "crs": "EPSG:4326"},
            "success",
            [TARGET],
        ),
        ("LOC-05", {"x": edge.x(), "y": edge.y(), "crs": "EPSG:27700"}, "needs_clarification", []),
        ("LOC-06", {"x": outside[0], "y": outside[1], "crs": "EPSG:27700"}, "out_of_scope", []),
        ("LOC-07", {"name": "S01999999"}, "out_of_scope", []),
        ("LOC-08", {"x": 200, "y": 55, "crs": "EPSG:4326"}, "invalid_input", []),
    ]
    output = []
    for case_id, inp, status, zones in examples:
        observed = locator.by_name(inp["name"]) if "name" in inp else locator.by_point(**inp)
        if (observed["status"], observed["community_ids"]) != (status, zones):
            raise ValueError(f"Location fixture did not match {case_id}: {observed}")
        output.append({"case_id": case_id, "locator_input": inp, "expected": observed})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gpkg", required=True, type=Path)
    command = parser.add_subparsers(dest="action", required=True)
    locate = command.add_parser(
        "locate", help="Resolve one name, canonical ID, or explicit coordinate"
    )
    target = locate.add_mutually_exclusive_group(required=True)
    target.add_argument("--name")
    target.add_argument("--xy", nargs=2, type=float, metavar=("X", "Y"))
    locate.add_argument("--crs", choices=["EPSG:27700", "EPSG:4326"])
    command.add_parser(
        "references", help="Return verified location fixtures and depth areas as JSON"
    )
    args = parser.parse_args()
    if args.action == "locate" and args.xy is not None and args.crs is None:
        parser.error("--xy requires --crs and is ordered easting/northing or longitude/latitude")
    application = QgsApplication([], False)
    application.initQgis()
    locator = Locator(args.gpkg.resolve())
    if args.action == "references":
        result = {
            "location_cases": location_cases(locator),
            "depth_areas": depth_band_areas(args.gpkg.resolve()),
        }
    elif args.xy is not None:
        result = locator.by_point(*args.xy, args.crs)
    else:
        result = locator.by_name(args.name)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
