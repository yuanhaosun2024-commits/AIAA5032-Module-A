"""Supplementary bounded validation ablation; not included in frozen 50 tasks."""

from step4_common import *
import tempfile, shutil, sys, time

sys.path.insert(0, str(S3))
import query_exposure as q

p = OUT / "01_protocol/control_addendum_v1.json"
assert not p.exists()
write(
    p,
    dict(
        frozen_at=now(),
        version="supplementary-control-v1",
        n=3,
        faults=[
            "missing_manifest_after_load",
            "table_tamper_after_load",
            "config_missing_after_load",
        ],
        method="Two already-loaded stores with identical valid data. Guard retained vs _verify bypassed on cached snapshot; controlled temporary source. No changes to deployed code.",
        expected_guarded="execution_failure with data null",
        expected_bypassed="success with stale cached exposure and no source fault flag",
        limitation="Narrow checksum/cache validation ablation only, not general agent quality or field accuracy. Added after main evaluation; not part of original frozen 50.",
    ),
)
req = read(OUT / "01_protocol/interface_tasks_v1.json")[0]["request"]
results = []
with tempfile.TemporaryDirectory(prefix="moduleA-step4-ablation-") as td:
    root = Path(td)
    for fault in read(p)["faults"]:
        src = root / fault / "source"
        shutil.copytree(S2, src)
        manifest = src.parent / "manifest.json"
        shutil.copy2(MANIFEST, manifest)
        guarded = q.ExposureStore(src, manifest)
        bypass = q.ExposureStore(src, manifest)
        assert (
            guarded.query_exposure(req)["status"]
            == bypass.query_exposure(req)["status"]
            == "success"
        )
        if fault == "missing_manifest_after_load":
            manifest.unlink()
        elif fault == "config_missing_after_load":
            (src / "01_输入与配置/step2_config.json").unlink()
        else:
            with (src / "02_结果表/building_exposure.csv").open("ab") as f:
                f.write(b"\ncontrolled tamper\n")
        bypass._verify = lambda: bypass.manifest
        a = guarded.query_exposure(req)
        b = bypass.query_exposure(req)
        write(OUT / "04_interface/control" / (fault + ".json"), dict(guarded=a, bypassed=b))
        results.append(
            dict(
                fault=fault,
                guarded_status=a["status"],
                bypassed_status=b["status"],
                guarded_labels_source_fault=a["status"] == "execution_failure"
                and a["data"] is None,
                bypassed_unlabelled_stale_result=b["status"] == "success" and b["data"] is not None,
            )
        )
table(OUT / "04_interface/control/results.csv", results)
write(
    OUT / "04_interface/control/summary.json",
    dict(
        n=3,
        guarded_faults_labelled=sum(r["guarded_labels_source_fault"] for r in results),
        bypassed_unlabelled_stale=sum(r["bypassed_unlabelled_stale_result"] for r in results),
        protocol_sha256=sha(p),
        completed_at=now(),
    ),
)
print(results)
