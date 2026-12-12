"""Compare sealed QGIS reference, run frozen 50 tasks and bounded timings."""

from step4_common import *
import sys, time, statistics, tempfile, shutil, traceback
import argparse

ap = argparse.ArgumentParser()
ap.add_argument("--result-subdir", default="evaluation_v1.0.5")
args = ap.parse_args()
RESULT = OUT / args.result_subdir
assert not RESULT.exists()
RESULT.mkdir(parents=True)
sys.path.insert(0, str(S3))
import query_exposure as q

assert Path(q.__file__).resolve() == (S3 / "query_exposure.py").resolve()
R = Path(read(OUT / "02_reference/latest_reference.json")["path"])
assert not (RESULT / "03_comparison/summary.json").exists(), "Refuse overwrite completed comparison"
for sealpath, folder in [
    (OUT / "01_protocol/freeze_seal.json", OUT / "01_protocol"),
    (R / "reference_seal.json", R),
]:
    for x in read(sealpath)["files"]:
        assert sha(folder / x["path"]) == x["sha256"]
start = now()
ro = rows(R / "reference_objects.csv")
rp = rows(R / "reference_associations.csv")
rc = rows(R / "reference_communities.csv")
oi = {(r["object_id"], r["scenario_id"]): r for r in ro}
ci = {(r["data_zone_id"], r["scenario_id"]): r for r in rc}
pi = {(r["object_id"], r["data_zone_id"], r["scenario_id"]): r for r in rp}
sample = rows(OUT / "01_protocol/samples_v1.csv")
sampleids = {r["object_id"] for r in sample}
bo = rows(S2 / "02_结果表/building_exposure.csv")
bp = rows(S2 / "02_结果表/building_community_exposure.csv")
bc = rows(S2 / "02_结果表/community_summary.csv")
checks = []


def area(label, key, field, actual, reference):
    a = float(actual)
    b = float(reference)
    err = abs(a - b)
    checks.append(
        dict(
            scope=label,
            key=key,
            field=field,
            actual=a,
            reference=b,
            absolute_error_m2=err,
            relative_error=err / abs(b) if b else None,
            tolerance_m2=tol(b),
            passed=err <= tol(b),
        )
    )
    return err <= tol(b)


def rowcheck(label, a, b, fields, key):
    return all([area(label, key, f, a[f], b[f]) for f in fields])


for r in bo:
    key = (r["object_id"], r["scenario_id"])
    rowcheck(
        "full_object",
        r,
        oi[key],
        [
            "study_building_m2",
            "exposed_m2",
            "depth_known_m2",
            "depth_explicit_missing_m2",
            "depth_unclassified_m2",
        ],
        "|".join(key),
    )
for r in bp:
    key = (r["object_id"], r["data_zone_id"], r["scenario_id"])
    rowcheck("full_association", r, pi[key], ["building_part_m2", "exposed_part_m2"], "|".join(key))
for r in bc:
    key = (r["data_zone_id"], r["scenario_id"])
    rowcheck("full_community", r, ci[key], ["study_building_m2", "exposed_m2"], "|".join(key))
setmetrics = []
for sid in SIDS:
    for scope, ids in [
        ("frozen_72", sampleids),
        ("primary_60", {r["object_id"] for r in sample[:60]}),
        ("all_20288", set(r["object_id"] for r in ro)),
    ]:
        ref = {
            r["object_id"]
            for r in ro
            if r["scenario_id"] == sid and r["object_id"] in ids and float(r["exposed_m2"]) > 0
        }
        actual = {
            r["object_id"]
            for r in bo
            if r["scenario_id"] == sid and r["object_id"] in ids and float(r["exposed_m2"]) > 0
        }
        tp = len(ref & actual)
        fp = len(actual - ref)
        fn = len(ref - actual)
        setmetrics.append(
            dict(
                scenario_id=sid,
                scope=scope,
                n=len(ids),
                tp=tp,
                fp=fp,
                fn=fn,
                precision=tp / (tp + fp) if tp + fp else None,
                recall=tp / (tp + fn) if tp + fn else None,
                F1=2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
                extra=sorted(actual - ref),
                missing=sorted(ref - actual),
            )
        )
association_set_ok = set(pi) == {(r["object_id"], r["data_zone_id"], r["scenario_id"]) for r in bp}
boundary_mismatches = [
    dict(
        object_id=r["object_id"],
        scenario_id=r["scenario_id"],
        actual=r["boundary_touch_only"],
        reference=oi[r["object_id"], r["scenario_id"]]["boundary_touch_only"],
    )
    for r in bo
    if r["boundary_touch_only"] != oi[r["object_id"], r["scenario_id"]]["boundary_touch_only"]
]
community_count_errors = [
    dict(
        data_zone_id=r["data_zone_id"],
        scenario_id=r["scenario_id"],
        field=f,
        actual=r[f],
        reference=ci[r["data_zone_id"], r["scenario_id"]][f],
    )
    for r in bc
    for f in ["building_unique_count", "exposed_unique_count"]
    if int(r[f]) != int(ci[r["data_zone_id"], r["scenario_id"]][f])
]
store = q.ExposureStore(S2, MANIFEST)


def validate_response(task, res):
    ok = (
        res["status"] == task["expected_status"]
        and (res["error"] or {}).get("code") == task["expected_code"]
    )
    details = []
    if res.get("data"):
        for r in res["data"]["records"]:
            if "object_id" in r:
                ref = oi[r["object_id"], res["scenario_id"]]
                ok = (
                    rowcheck(
                        "interface_object",
                        r,
                        ref,
                        [
                            "study_building_m2",
                            "exposed_m2",
                            "depth_known_m2",
                            "depth_explicit_missing_m2",
                        ],
                        task["id"],
                    )
                    and ok
                )
                details += [
                    sorted(x["data_zone_id"] for x in r["community_associations"])
                    == ref["community_ids"].split(";"),
                    r["boundary_touch_only"] == (ref["boundary_touch_only"] == "True"),
                    r["depth_value_m"] is None,
                    r["loss_ready"] is False,
                ]
            elif "data_zone_id" in r:
                ref = ci[r["data_zone_id"], res["scenario_id"]]
                ok = (
                    rowcheck(
                        "interface_community",
                        r,
                        ref,
                        ["study_building_m2", "exposed_m2"],
                        task["id"],
                    )
                    and ok
                )
                details += [
                    r["exposed_unique_count"] == int(ref["exposed_unique_count"]),
                    r["building_unique_count"] == int(ref["building_unique_count"]),
                    abs(r["study_coverage_ratio"] - float(ref["study_coverage_ratio"])) < 1e-9,
                    r["exposed_ratio"] is None
                    if ref["exposed_ratio"] == ""
                    else abs(r["exposed_ratio"] - float(ref["exposed_ratio"])) < 1e-9,
                ]
        details += [
            res["loss_ready"] is False,
            res["processing_version"] == "moduleA-query-v1.0.0",
            res["scenario_id"] == task["request"]["scenario_id"],
        ]
    else:
        details += [task["expected_status"] not in ["success", "insufficient_data"]]
    return ok and all(details)


tasks = read(OUT / "01_protocol/interface_tasks_v1.json")
results = []
for task in tasks:
    if task["fault"]:
        with tempfile.TemporaryDirectory(prefix="moduleA-step4-fault-") as td:
            p = Path(td)
            fault = task["fault"]
            if fault == "absent_source":
                s = q.ExposureStore(p / "not_present", MANIFEST)
            elif fault == "missing_manifest":
                s = q.ExposureStore(S2, p / "not_present.json")
            else:
                shutil.copytree(S2, p / "source")
                withfile = p / "source/02_结果表/study_summary.csv"
                with withfile.open("ab") as f:
                    f.write(b"\ncontrolled fault\n")
                s = q.ExposureStore(p / "source", MANIFEST)
            t = time.perf_counter()
            res = s.query_exposure(task["request"])
            secs = time.perf_counter() - t
    else:
        t = time.perf_counter()
        res = store.query_exposure(task["request"])
        secs = time.perf_counter() - t
    write(RESULT / "04_interface/responses" / (task["id"] + ".json"), res)
    results.append(
        dict(
            id=task["id"],
            category=task["category"],
            evidence_kind=task["evidence_kind"],
            expected_status=task["expected_status"],
            actual_status=res["status"],
            expected_code=task["expected_code"],
            actual_code=(res["error"] or {}).get("code"),
            passed=validate_response(task, res),
            seconds=secs,
        )
    )
table(RESULT / "04_interface/results.csv", results)
# Actual sample adapter queries (both scenarios), kept separately from the 50 tasks.
sample_actual = []
for sid in SIDS:
    req = dict(
        tasks[0]["request"], task_id="sample-" + sid, scenario_id=sid, object_ids=sorted(sampleids)
    )
    res = store.query_exposure(req)
    assert res["status"] == "success"
    write(RESULT / "03_comparison" / ("sample_response_" + sid + ".json"), res)
    for r in res["data"]["records"]:
        ref = oi[r["object_id"], sid]
        passed = rowcheck(
            "sample_adapter",
            r,
            ref,
            [
                "study_building_m2",
                "exposed_m2",
                "depth_known_m2",
                "depth_explicit_missing_m2",
                "depth_unclassified_m2",
            ],
            r["object_id"] + "|" + sid,
        )
        aa = sorted(x["data_zone_id"] for x in r["community_associations"])
        passed = (
            passed
            and aa == ref["community_ids"].split(";")
            and r["boundary_touch_only"] == (ref["boundary_touch_only"] == "True")
        )
        for part in r["community_associations"]:
            passed = (
                rowcheck(
                    "sample_adapter_association",
                    part,
                    pi[r["object_id"], part["data_zone_id"], sid],
                    ["building_part_m2", "exposed_part_m2"],
                    r["object_id"] + "|" + part["data_zone_id"] + "|" + sid,
                )
                and passed
            )
        for band in r["depth_bands"]:
            f = "depth_" + str(band["gridcode"]) + "_m2"
            rf = ref.get(f, ref["depth_explicit_missing_m2"])
            passed = (
                area(
                    "sample_depth",
                    r["object_id"] + "|" + sid,
                    str(band["gridcode"]),
                    band["area_m2"],
                    rf,
                )
                and passed
            )
        sample_actual.append(dict(object_id=r["object_id"], scenario_id=sid, passed=passed))
table(RESULT / "03_comparison/sample_results.csv", sample_actual)
timing_tasks = [tasks[i] for i in [0, 1, 2, 10, 11, 12, 20, 21, 35, 36]]
# These indices are frozen task IDs; selection is recorded before timing.
write(
    RESULT / "05_timing/timing_selection.json",
    dict(
        frozen_before_timing=now(),
        ids=[t["id"] for t in timing_tasks],
        repetitions=3,
        condition="first store load + validation, subsequent same-store + full validation; warm OS cache; new store per request; no process cold-start claim",
    ),
)
timings = []
timing_summary = []
for task in timing_tasks:
    s = q.ExposureStore(S2, MANIFEST)
    rr = []
    for rep in range(1, 4):
        t = time.perf_counter()
        res = s.query_exposure(task["request"])
        secs = time.perf_counter() - t
        outputhash = hashlib.sha256(
            json.dumps(res, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        rr.append(
            dict(
                id=task["id"],
                repeat=rep,
                seconds=secs,
                condition="first_store_load" if rep == 1 else "reuse_store_full_hash",
                status=res["status"],
                output_sha256=outputhash,
            )
        )
    timings += rr
    timing_summary.append(
        dict(
            id=task["id"],
            median_seconds=statistics.median(r["seconds"] for r in rr),
            min_seconds=min(r["seconds"] for r in rr),
            max_seconds=max(r["seconds"] for r in rr),
            first_store_seconds=rr[0]["seconds"],
            reuse_median_seconds=statistics.median(r["seconds"] for r in rr[1:]),
            outputs_identical=len({r["output_sha256"] for r in rr}) == 1,
        )
    )
table(RESULT / "05_timing/runs.csv", timings)
table(RESULT / "05_timing/summary.csv", timing_summary)
table(RESULT / "03_comparison/area_errors.csv", checks)
write(RESULT / "03_comparison/identification_metrics.json", setmetrics)
summary = dict(
    version="moduleA-step4-eval-v1.0.0",
    started_at=start,
    completed_at=now(),
    area_checks=len(checks),
    area_failures=sum(not r["passed"] for r in checks),
    max_absolute_error_m2=max(r["absolute_error_m2"] for r in checks),
    max_nonzero_relative_error=max(
        (r["relative_error"] for r in checks if r["relative_error"] is not None), default=0
    ),
    association_set_equal=association_set_ok,
    boundary_mismatches=boundary_mismatches,
    community_count_errors=community_count_errors,
    sample_queries=len(sample_actual),
    sample_failures=sum(not r["passed"] for r in sample_actual),
    interface_total=50,
    interface_passed=sum(r["passed"] for r in results),
    interface_categories={
        cat: dict(
            n=sum(r["category"] == cat for r in results),
            passed=sum(r["passed"] for r in results if r["category"] == cat),
        )
        for cat in sorted({r["category"] for r in results})
    },
    real_or_contract_requests=dict(
        n=47, passed=sum(r["passed"] for r in results if r["evidence_kind"] != "controlled_fault")
    ),
    controlled_faults=dict(
        n=3, passed=sum(r["passed"] for r in results if r["evidence_kind"] == "controlled_fault")
    ),
    timing_queries=10,
    timing_runs=len(timings),
    all_timing_outputs_consistent=all(r["outputs_identical"] for r in timing_summary),
    tested_code_path=q.__file__,
    tested_code_sha256=sha(q.__file__),
    reference_path=str(R),
    id_sets_equal=all(r["fp"] == r["fn"] == 0 for r in setmetrics),
)
write(RESULT / "03_comparison/summary.json", summary)
write(
    OUT / "latest_evaluation.json",
    dict(
        result_path=str(RESULT),
        reference_path=str(R),
        summary_sha256=sha(RESULT / "03_comparison/summary.json"),
    ),
)
print(json.dumps(summary, ensure_ascii=False, indent=2))
