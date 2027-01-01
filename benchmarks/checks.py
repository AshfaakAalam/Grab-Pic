"""Check the measurement logic separately from GrabPic's own coverage."""
import json
from pathlib import Path

import pytest

from benchmarks.quality import metrics, read_manifest, select_threshold
from benchmarks.common import timings


def test_photo_counts_and_boundary():
    m = metrics([1, 0, 1, 0, 1], [.4, .5, .39, -1, .7], .4)
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (2, 1, 1, 1)
    assert m["f1"] == pytest.approx(2/3)


def test_rejected_selfie_counts_as_misses():
    m = metrics([1, 1, 0], [-1, -1, -1], .4)
    assert m["fn"] == 2 and m["recall"] == m["f1"] == 0


def test_validation_tiebreak():
    rows = [metrics([1, 0], [.9, .1], t) for t in (.4, .45)]
    assert select_threshold(rows) == .45


def test_percentile():
    assert timings(list(range(101)))["p95_ms"] == 95
    with pytest.raises(ValueError):
        timings([])


def example(tmp_path):
    manifest = json.loads(Path(__file__).with_name("labels.example.json").read_text())
    for album in manifest.values():
        for row in album["gallery"] + album["queries"]:
            image = tmp_path / row["file"]
            image.parent.mkdir(exist_ok=True)
            image.write_bytes(row["file"].encode())
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(manifest))
    return path, manifest


def test_disjoint_people(tmp_path):
    path, manifest = example(tmp_path)
    assert len(read_manifest(path)["test"]["gallery"]) == 3
    manifest["test"]["queries"][0]["person"] = "p01"
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="disjoint"):
        read_manifest(path)


def test_exact_duplicate_rejected(tmp_path):
    path, _ = example(tmp_path)
    (tmp_path/"validation/selfie01.jpg").write_bytes((tmp_path/"test/group.jpg").read_bytes())
    with pytest.raises(ValueError, match="Repeated"):
        read_manifest(path)
