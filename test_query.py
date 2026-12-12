"""Stand-alone contract checks on a generated fixture. No source data or GIS required."""

import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from uuid import UUID

import query_exposure as api


def build_fixture(root):
    # Preserve the release's cardinality checks. All geometry-free rows are synthetic.
    config = root / "01_输入与配置"
    tables = root / "02_结果表"
    config.mkdir()
    tables.mkdir()
    index = {
        "version": "moduleA-step2-v1.0.0",
        "area_id": api.AREA_ID,
        "baseline_data_version": api.DATA_VERSION,
        "loss_ready": False,
        "baseline": {
            "scenario_ids": list(api.SCENARIOS),
            "scenarios": {s: "synthetic" for s in api.SCENARIOS},
            "building_source_id": "OS_NGD_BUILDING_6136032_MAY2025",
        },
    }
    (config / "step2_config.json").write_text(json.dumps(index), encoding="utf-8")
    (config / "source_registry.json").write_text('[{"source_id":"synthetic"}]', encoding="utf-8")

    def write(name, columns, rows):
        with (tables / (name + ".csv")).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns.split())
            writer.writerows(rows)

    objects = [str(UUID(int=i + 1)) for i in range(20288)]
    write("building_base", "object_id", ((o,) for o in objects))
    write(
        "building_exposure",
        "object_id scenario_id",
        ((o, s) for o in objects for s in api.SCENARIOS),
    )
    # One synthetic building has positive parts in two zones. Zone 3 is dry. Zone 4 is empty.
    write(
        "building_community_exposure",
        "object_id data_zone_id scenario_id exposed_part_m2",
        ((objects[0], f"S{i:08d}", s, i) for s in api.SCENARIOS for i in (1, 2)),
    )
    measures = (
        "scenario_id study_building_m2 exposed_m2 depth_explicit_missing_m2 depth_unclassified_m2"
    )
    write("study_summary", measures, ((s, 30, 3, 1, 0) for s in api.SCENARIOS))
    write(
        "community_summary",
        "data_zone_id study_coverage_ratio " + measures,
        (
            (f"S{i:08d}", 1, s, 10 if i <= 3 else 0, i if i <= 2 else 0, 1 if i == 1 else 0, 0)
            for i in range(1, 135)
            for s in api.SCENARIOS
        ),
    )

    files = [
        {
            "path": path.relative_to(root).as_posix(),
            "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    manifest = root / "test-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "files": files,
                "data_version": api.DATA_VERSION,
                "processing_version": index["version"],
            }
        ),
        encoding="utf-8",
    )
    return api.ExposureStore(root, manifest)


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.store = build_fixture(cls.root)

    def query(self, **changes):
        request = dict(
            task_id="synthetic",
            area_id=api.AREA_ID,
            scenario_id=api.SCENARIOS[0],
            data_version=api.DATA_VERSION,
            query_type="study",
        )
        request.update(changes)
        result = self.store.query_exposure(request)
        self.assertFalse(result["loss_ready"])
        return result

    def test_missing(self):
        self.assertEqual(self.store.query_exposure({})["status"], "missing_input")

    def test_invalid_version(self):
        self.assertEqual(self.query(data_version="unknown")["status"], "invalid_input")

    def test_out_of_scope(self):
        self.assertEqual(self.query(area_id="elsewhere")["status"], "out_of_scope")

    def test_missing_depth_retains_exposure(self):
        result = self.query(depth_requirement="continuous")
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["data"]["records"][0]["exposed_m2"], 3)
        self.assertIn("depth_missing", result["warnings"])

    def test_split_building_counts_once(self):
        result = self.query(query_type="communities", community_ids=["S00000001", "S00000002"])
        self.assertEqual(result["status"], "success")
        totals = result["data"]["aggregate"]
        self.assertEqual(totals["exposed_unique_count"], 1)
        self.assertAlmostEqual(totals["exposed_ratio"], 3 / 20)

    def test_zero_and_undefined(self):
        dry = self.query(query_type="community", community_ids=["S00000003"])
        empty = self.query(query_type="community", community_ids=["S00000004"])
        self.assertEqual(dry["data"]["aggregate"]["exposed_ratio"], 0)
        self.assertIsNone(empty["data"]["aggregate"]["exposed_ratio"])

    def test_cache_stops_on_change(self):
        self.assertEqual(self.query()["status"], "success")
        path = self.root / "02_结果表/study_summary.csv"
        before = path.read_bytes()
        try:
            path.write_bytes(before + b"\n")
            result = self.query()
            self.assertEqual(result["status"], "execution_failure")
            self.assertIsNone(result["data"])
        finally:
            path.write_bytes(before)


if __name__ == "__main__":
    unittest.main()
