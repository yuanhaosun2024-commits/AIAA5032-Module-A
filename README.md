# AIAA5032 · Module A

**Spatial query and data verification for the Water of Leith flood-risk agent**

Module A intersects in-scope building footprints with modelled river flood extents upstream of Murrayfield, Edinburgh. It returns exposed area, distinct building counts, coverage, provenance and quality flags for one scenario at a time. The planner, verifier, loss model and community ranking tool consume these records.

## Run the public tests

From this directory, use Python 3.10 or newer. The tests use only the standard library.

```sh
python -B -m unittest -v test_query
```

The seven tests construct an artificial snapshot in a temporary directory. They check the six response statuses, distinguish a valid zero from a missing denominator, count a split building once and check that a cached answer is withheld after a source file changes. The test inputs do not represent real buildings. The study evaluation uses a separate, restricted set of cases.

## Source guide

| Task | Start here | What it does |
| --- | --- | --- |
| 1. Verify the data | `run_processing.py`, `prepare_stage1.py`, `stage1_spatial.py`, `stage1_verify.py`, `stage1_compare.py` | Check SHA-256 hashes and SIMD ranks, derive the common boundary, validate geometry and compare the rebuilt layers with the frozen baseline. |
| 2. Compute exposure | `module_a_step2.py`, `module_a_step2_delivery.py` | Clip and intersect footprints, split areas across Data Zones, check conservation and compare exported tables and geometry digests. |
| 3. Serve queries | `query_exposure.py` and the input and output JSON schemas | Verify the pinned snapshot, check selectors and return a structured response. |
| 4. Check results | `run_evaluation.py`, `step4_common.py`, `module_a_step4_reference_v1_0_5.py`, `module_a_step4_evaluate.py`, `module_a_step4_control.py` | Build a separate QGIS overlay, compare IDs and areas, run the frozen interface tasks and test the cache guard separately. |
| Team integration | `spatial_reference.py` | Resolve an explicit location and reconcile the depth-band areas for the study and five candidate Data Zones. |

## Reading the response

The study uses British National Grid coordinates (EPSG:27700). An intersection must have positive area to count as exposed. A boundary touch has zero area. Areas add across zones, while a building crossing two zones can appear in both counts. The tool deduplicates building IDs in the requested scope.

| Status | Consumer action |
| --- | --- |
| `success` | Use the result with its warnings and coverage. |
| `missing_input` | Ask for the required field. |
| `invalid_input` | Correct the request or the version. |
| `out_of_scope` | Stop or request a supported location. |
| `insufficient_data` | Keep supported exposure metrics and withhold the unsupported estimate. |
| `execution_failure` | Stop and check the source files and their manifest. |

Depth is categorical. The value 999 marks explicitly missing depth. A known band does not establish continuous depth or an asset value. The response keeps `loss_ready=false` for both scenarios.

## Run with authorised local inputs

This repository contains code, schema definitions and documentation. It omits licensed data, generated tables, source manifests, maps, team records, signatures and reports. Access to the original inputs is required to reproduce the Edinburgh figures.

**Query a verified handoff.** Set the paths in this example to your extracted November team handoff. Use a trusted release and its original manifest. The request examples and the pinned source folder are supplied separately to authorised users.

```sh
python query_exposure.py --source-dir "/path/to/handoff/source" --manifest "/path/to/handoff/interface/query_source_manifest.json" --request "/path/to/handoff/examples/present.request.json"
```

The CLI also accepts JSON on standard input. Exit codes are 0 for success, 1 for request or scope errors, 2 for insufficient data and 3 for execution failure.

**Rebuild the study.** The original processing environment used QGIS 3.40.13 with Python 3.12, QGIS Processing, GDAL/OGR, NumPy and Shapely 2. Run the following from a QGIS Python environment with assertions enabled. Both output paths must be new directories outside this checkout.

```sh
python run_processing.py --data-root "/path/to/archive" --output "/path/to/new-processing-run"
python run_evaluation.py --data-root "/path/to/archive" --output "/path/to/new-evaluation-run"
```

The processing runner reads the original NGD Building extract, SEPA River Flood Maps v3.0, Scottish Government 2011 Data Zones, SIMD 2020v2 checks and UKCEH NRFA catchment 19006. It expects the original local archive hierarchy, including `Green Space Data`, `WEBMAP源数据`, `ModuleA_01_数据核验` and `ModuleA_02_暴露计算`. It validates the frozen input inventory and rebuilds Step 1 in a fresh directory before running Step 2. The acceptance check compares the new result with the authorised baseline.

For evaluation, also supply `ModuleA_03_查询工具/query_source_manifest.json` and `ModuleA_04_独立验证/01_protocol`. The evaluation reads the frozen reference inputs, generates a separate QGIS reference and writes `evaluation_v1.0.5/03_comparison/summary.json` under the new evaluation directory. The three cache controls run on temporary copies. The 50 interface tasks and the seven public tests are separate experiments.

**Resolve a location.** Point the locator to the authorised Step 2 GeoPackage. Explicit coordinates require a CRS. Use easting then northing for EPSG:27700 or longitude then latitude for EPSG:4326.

```sh
python spatial_reference.py --gpkg "/path/to/step2.gpkg" locate --name "Gorgie West - 02"
python spatial_reference.py --gpkg "/path/to/step2.gpkg" references
```

## Scope of this release

The public scripts use configurable paths, offline inputs and fresh output directories. They retain the study-specific checks and aggregation rules. The two GIS implementations share source data and the GEOS geometry engine. Agreement tests consistency under those rules. Establishing actual flood conditions at a particular property would require other evidence.
