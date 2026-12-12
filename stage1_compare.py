from pathlib import Path
import json, hashlib, zipfile, xml.etree.ElementTree as ET
from osgeo import ogr
from shapely import from_wkb, to_wkb, normalize
import os

main = Path(os.environ["MODULEA_STAGE1_BASELINE"])
replay = Path(os.environ["MODULEA_STAGE1_OUTPUT"])


def canonical(path):
    d = ogr.Open(str(path))
    result = {}
    for l in d:
        records = []
        for f in l:
            props = json.dumps(f.items(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            g = normalize(from_wkb(bytes(f.GetGeometryRef().ExportToWkb())))
            records.append(props + "|" + hashlib.sha256(to_wkb(g)).hexdigest())
        result[l.GetName()] = {
            "count": len(records),
            "semantic_sha256": hashlib.sha256("\n".join(sorted(records)).encode()).hexdigest(),
        }
    return result


a = canonical(main / "03_空间核验/ModuleA_数据核验.gpkg")
b = canonical(replay / "03_空间核验/ModuleA_数据核验.gpkg")
same = a == b
qgz = main / "03_空间核验/ModuleA_核验工程.qgz"
with zipfile.ZipFile(qgz) as z:
    p = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith(".qgs"))))
    refs = [n.text for n in p.findall(".//projectlayers/maplayer/datasource")]
relative = all(s.startswith("./ModuleA_数据核验.gpkg|") for s in refs)
result = {
    "rebuild_all_layer_semantics_identical": same,
    "rebuild_layer_digests": b,
    "qgis_relative_sources_verified": relative,
    "qgis_sources": refs,
    "note": "File byte hashes may differ due to generated timestamps. Geometry and feature attributes are compared per layer after canonical sorting. Same-code reproducibility is not independent correctness validation.",
}
(replay / "05_报告/重建一致性核验.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
assert same and relative, result
print(
    "All", len(a), "layers reproduce identically; QGIS", len(refs), "relative data sources verified"
)
