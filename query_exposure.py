"""Module A deterministic read-only query adapter. Python 3.10+, standard library only."""

from pathlib import Path
import argparse
import csv
import hashlib
import json
import math
import re
import sys
import threading

VERSION = "moduleA-query-v1.0.0"
DATA_VERSION = "moduleA-2026-11-11-step1-v1"
AREA_ID = "WOL_MURRAYFIELD_NGD_2025_V1"
SCENARIOS = ("SEPA_RIVER_M_V3_0", "SEPA_RIVER_M_CC_V3_0")
DEFAULT_ROOT = Path(__file__).resolve().parent
DEFAULT_SOURCE = DEFAULT_ROOT / "source"
ASSUMPTIONS = [
    "Murrayfield upstream urban subregion; not the entire Water of Leith basin.",
    "Strict positive intersection area defines exposure; boundary-only contact is excluded.",
    "Exposure ratio denominator is building footprint area within the same scope.",
    "Community object counts are not additive; selected aggregate counts deduplicate OSIDs.",
    "Depth is categorical (1:<0.3m, 2:0.3-1m, 3:>1m); 999 is missing, never zero.",
    "Scenarios are independent; no cross-scenario filling; no continuous-depth conversion.",
    "Existing data creation, processing and prior analyses are the user’s personal contribution.",
    "Team agreement and independent GIS validation are not claimed.",
]


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class SourceError(Exception):
    pass


def convert(key, value):
    if value == "":
        return None
    if value in ("True", "False"):
        return value == "True"
    if (
        key.endswith("_m2")
        or key.endswith("_ratio")
        or key.startswith("fraction_of_")
        or key == "study_fraction_of_original"
    ):
        n = float(value)
        if not math.isfinite(n):
            raise SourceError("nonfinite source metric")
        return n
    if key.endswith("_count") or key in (
        "sum_community_exposed_counts",
        "community_count",
        "simd_rank",
        "simd_decile",
        "recommended_five",
        "gridcode",
        "source_fid",
    ):
        return int(value)
    if key == "source_fids_json":
        return json.loads(value)
    return value


class ExposureStore:
    """One immutable in-memory snapshot; rehash pinned inputs on every valid request."""

    def __init__(self, source_dir=None, manifest_path=None):
        self.source = Path(source_dir or DEFAULT_SOURCE)
        self.manifest_path = Path(manifest_path or DEFAULT_ROOT / "query_source_manifest.json")
        self.tables = None
        self.lock = threading.RLock()

    def _verify(self):
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if (
            manifest["data_version"] != DATA_VERSION
            or manifest["processing_version"] != "moduleA-step2-v1.0.0"
        ):
            raise SourceError("manifest version mismatch")
        for item in manifest["files"]:
            p = self.source / item["path"]
            if not p.is_file() or p.stat().st_size != item["bytes"] or digest(p) != item["sha256"]:
                raise SourceError("source missing or checksum mismatch: " + item["path"])
        if self.tables is not None and manifest != self.manifest:
            raise SourceError("manifest changed after snapshot load")
        return manifest

    def _load(self):
        manifest = self._verify()
        if self.tables is not None:
            return
        cfg = json.loads(
            (self.source / "01_输入与配置/step2_config.json").read_text(encoding="utf-8")
        )
        if (
            cfg["version"] != "moduleA-step2-v1.0.0"
            or cfg["baseline_data_version"] != DATA_VERSION
            or cfg["area_id"] != AREA_ID
            or cfg["baseline"]["scenario_ids"] != list(SCENARIOS)
            or cfg["baseline"]["building_source_id"] != "OS_NGD_BUILDING_6136032_MAY2025"
            or cfg["loss_ready"] is not False
        ):
            raise SourceError("source configuration version/rules mismatch")
        tables = {}
        for item in manifest["files"]:
            p = Path(item["path"])
            if p.parent.name == "02_结果表":
                with (self.source / p).open(encoding="utf-8-sig", newline="") as f:
                    tables[p.stem] = [
                        {k: convert(k, v) for k, v in row.items()} for row in csv.DictReader(f)
                    ]
        # Verify again after parsing to avoid accepting a changing source snapshot.
        if manifest != self._verify():
            raise SourceError("source changed while loading")
        self.manifest, self.tables, self.config = manifest, tables, cfg
        self.base = {r["object_id"]: r for r in tables["building_base"]}
        self.objects = {(r["object_id"], r["scenario_id"]): r for r in tables["building_exposure"]}
        self.communities = {
            (r["data_zone_id"], r["scenario_id"]): r for r in tables["community_summary"]
        }
        if len(self.base) != 20288 or len(self.objects) != 40576 or len(self.communities) != 268:
            self.tables = None
            raise SourceError("snapshot cardinality mismatch")

    def query_exposure(self, request):
        response = dict(
            status="invalid_input",
            error=None,
            data=None,
            source_ids=[],
            assumptions=list(ASSUMPTIONS),
            warnings=[],
            task_id=None,
            area_id=None,
            scenario_id=None,
            data_version=None,
            parameter_version=None,
            preference=None,
            processing_version=VERSION,
            source_processing_version="moduleA-step2-v1.0.0",
            loss_ready=False,
            units={"area": "m2", "ratio": "dimensionless", "depth": "categorical intervals in m"},
            provenance=None,
        )

        def fail(status, code, message):
            response.update(status=status, error={"code": code, "message": message})
            return json.loads(json.dumps(response, allow_nan=False))

        if not isinstance(request, dict):
            return fail("invalid_input", "request_type", "Request must be a JSON object.")
        # Preserve only serializable, finite JSON context; never echo arbitrary Python objects.
        try:
            request = json.loads(json.dumps(request, allow_nan=False))
        except (TypeError, ValueError):
            return fail(
                "invalid_input", "non_json_input", "Request must contain finite JSON values."
            )
        for k in (
            "task_id",
            "area_id",
            "scenario_id",
            "data_version",
            "parameter_version",
            "preference",
        ):
            response[k] = request.get(k)
        allowed = {
            "task_id",
            "area_id",
            "scenario_id",
            "data_version",
            "query_type",
            "object_ids",
            "community_ids",
            "parameter_version",
            "preference",
            "depth_requirement",
        }
        if set(request) - allowed:
            return fail(
                "invalid_input",
                "unknown_fields",
                "Unsupported fields: " + ", ".join(sorted(set(request) - allowed)),
            )
        for k in ("task_id", "area_id", "scenario_id", "data_version", "query_type"):
            if k not in request or request[k] is None or request[k] == "":
                return fail("missing_input", "missing_" + k, "Required field: " + k)
            if not isinstance(request[k], str) or not request[k].strip():
                return fail("invalid_input", "field_type", k + " must be a nonempty string.")
        if request["area_id"] != AREA_ID:
            return fail(
                "out_of_scope", "area_not_supported", "Only the frozen area_id is supported."
            )
        if request["scenario_id"] not in SCENARIOS:
            return fail(
                "invalid_input",
                "scenario_not_supported",
                "Provide exactly one supported scenario_id.",
            )
        if request["data_version"] != DATA_VERSION:
            return fail(
                "invalid_input", "data_version_mismatch", "No automatic version substitution."
            )
        qt = request["query_type"]
        if qt not in ("object", "community", "communities", "study"):
            return fail(
                "invalid_input",
                "query_type_not_supported",
                "Supported: object, community, communities, study; coordinate resolution deferred.",
            )
        dep = request.get("depth_requirement", "none")
        if dep not in ("none", "categorical_complete", "continuous"):
            return fail(
                "invalid_input",
                "depth_requirement_invalid",
                "Supported: none, categorical_complete, continuous.",
            )
        if "parameter_version" in request and (
            not isinstance(request["parameter_version"], str)
            or not request["parameter_version"].strip()
        ):
            return fail(
                "invalid_input",
                "parameter_version_type",
                "parameter_version must be a nonempty string when supplied.",
            )
        target = "object_ids" if qt == "object" else "community_ids" if qt != "study" else None
        for k in ("object_ids", "community_ids"):
            if k != target and k in request:
                return fail(
                    "invalid_input", "conflicting_selectors", "Selector does not match query_type."
                )
        ids = request.get(target) if target else []
        if target and (ids is None or ids == []):
            return fail("missing_input", "missing_selector", "Provide " + target)
        if target:
            if (
                not isinstance(ids, list)
                or len(ids) > 1000
                or not all(isinstance(x, str) for x in ids)
            ):
                return fail(
                    "invalid_input", "selector_type", "IDs must be a list of 1..1000 strings."
                )
            pattern = (
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
                if qt == "object"
                else r"S[0-9]{8}"
            )
            if any(re.fullmatch(pattern, x) is None for x in ids) or len(set(ids)) != len(ids):
                return fail(
                    "invalid_input", "invalid_ids", "IDs must have canonical syntax and be unique."
                )
            if qt == "community" and len(ids) != 1:
                return fail(
                    "invalid_input", "single_community_required", "community requires one ID."
                )
        try:
            with self.lock:
                self._load()
                sid = request["scenario_id"]
                index = (
                    self.base
                    if qt == "object"
                    else {k[0]: v for k, v in self.communities.items() if k[1] == sid}
                )
                unknown = [x for x in ids if x not in index]
                if unknown:
                    return fail(
                        "out_of_scope",
                        "ids_not_in_snapshot",
                        "Not found in frozen scope (not proof of global nonexistence): "
                        + ",".join(unknown),
                    )
                if qt == "object":
                    rows = []
                    for oid in ids:
                        row = {**self.base[oid], **self.objects[oid, sid]}
                        row["community_associations"] = [
                            dict(r)
                            for r in self.tables["building_community_exposure"]
                            if r["object_id"] == oid and r["scenario_id"] == sid
                        ]
                        row["depth_bands"] = [
                            dict(r)
                            for r in self.tables["building_depth_bands"]
                            if r["object_id"] == oid and r["scenario_id"] == sid
                        ]
                        row["partial_coverage"] = row["study_fraction_of_original"] < 1
                        rows.append(row)
                    aggregate = None
                elif qt == "study":
                    rows = [
                        dict(r) for r in self.tables["study_summary"] if r["scenario_id"] == sid
                    ]
                    rows[0]["study_coverage_ratio"] = 1.0
                    aggregate = None
                else:
                    rows = [dict(self.communities[x, sid]) for x in ids]
                    for row in rows:
                        row["partial_coverage"] = row["study_coverage_ratio"] < 1
                    parts = [
                        r
                        for r in self.tables["building_community_exposure"]
                        if r["data_zone_id"] in set(ids) and r["scenario_id"] == sid
                    ]
                    total = sum(r["study_building_m2"] for r in rows)
                    exposed = sum(r["exposed_m2"] for r in rows)
                    aggregate = {
                        "study_building_m2": total,
                        "exposed_m2": exposed,
                        "exposed_ratio": exposed / total if total else None,
                        "ratio_reason": None if total else "no_buildings_in_study",
                        "building_unique_count": len({r["object_id"] for r in parts}),
                        "exposed_unique_count": len(
                            {r["object_id"] for r in parts if r["exposed_part_m2"] > 0}
                        ),
                        "community_counts_additive": False,
                        "loss_ready": False,
                    }
                for row in rows:
                    row["depth_value_m"] = None
                    row["depth_value_reason"] = (
                        "categorical_only" if row["exposed_m2"] > 0 else "no_exposure"
                    )
                    row["depth_missing"] = (
                        row["depth_explicit_missing_m2"] > 0 or row["depth_unclassified_m2"] > 0
                    )
                    row["quality_flags"] = [
                        name
                        for name, yes in (
                            ("partial_coverage", row.get("partial_coverage", False)),
                            (
                                "boundary_touch",
                                row.get("boundary_touch_only", False)
                                or row.get("boundary_touch_unique_count", 0) > 0,
                            ),
                            ("depth_missing", row["depth_missing"]),
                            ("no_buildings", row["study_building_m2"] == 0),
                            ("valid_zero", row["study_building_m2"] > 0 and row["exposed_m2"] == 0),
                        )
                        if yes
                    ]
                response.update(
                    status="success",
                    data={"query_type": qt, "records": rows, "aggregate": aggregate},
                    source_ids=[
                        r["source_id"]
                        for r in json.loads(
                            (self.source / "01_输入与配置/source_registry.json").read_text(
                                encoding="utf-8"
                            )
                        )
                    ],
                    provenance={
                        "manifest_sha256": digest(self.manifest_path),
                        "data_version": DATA_VERSION,
                        "source_processing_version": self.config["version"],
                        "scenario": self.config["baseline"]["scenarios"][sid],
                        "query_method": "read frozen precomputed tables; no spatial recomputation",
                    },
                )
                response["warnings"] = sorted(
                    {flag for row in rows for flag in row["quality_flags"]}
                    | {"loss_not_ready", "categorical_depth_only"}
                )
                if dep == "continuous" or (
                    dep == "categorical_complete" and any(r["depth_missing"] for r in rows)
                ):
                    return fail(
                        "insufficient_data",
                        "depth_requirement_unmet",
                        "Exposure retained; requested depth requirement unavailable. No exposure means depth not applicable.",
                    )
                # Detach internal nested arrays before returning to arbitrary callers.
                return json.loads(json.dumps(response, allow_nan=False))
        except (OSError, ValueError, KeyError, TypeError, csv.Error, SourceError) as exc:
            response.update(data=None, source_ids=[], provenance=None)
            return fail("execution_failure", "source_unavailable_or_invalid", str(exc))


_default_store = ExposureStore()


def query_exposure(request, *, source_dir=None, manifest_path=None):
    """Public JSON-in/JSON-out callable. Prefer a retained ExposureStore for custom sources."""
    store = (
        ExposureStore(source_dir, manifest_path) if source_dir or manifest_path else _default_store
    )
    return store.query_exposure(request)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--request", help="UTF-8 JSON file; omit or use - for stdin")
    ap.add_argument("--source-dir")
    ap.add_argument("--manifest")
    args = ap.parse_args()
    try:
        raw = (
            Path(args.request).read_text(encoding="utf-8-sig")
            if args.request and args.request != "-"
            else sys.stdin.read()
        )
        request = json.loads(
            raw, parse_constant=lambda x: (_ for _ in ()).throw(ValueError("nonfinite JSON"))
        )
        result = query_exposure(request, source_dir=args.source_dir, manifest_path=args.manifest)
    except (ValueError, OSError) as exc:
        result = query_exposure(None)
        result["error"] = {"code": "invalid_json_or_request_file", "message": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return {"success": 0, "insufficient_data": 2, "execution_failure": 3}.get(result["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
