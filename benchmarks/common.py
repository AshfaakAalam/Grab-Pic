"""Aggregate timing without persisting photos, embeddings or identifiers."""
import json
import os
from pathlib import Path

import numpy as np


def timings(samples):
    if not samples:
        raise ValueError("No successful samples")
    return dict(n=len(samples), p50_ms=round(float(np.percentile(samples, 50)), 3),
                p95_ms=round(float(np.percentile(samples, 95)), 3),
                samples_ms=[round(x, 4) for x in samples])


def save(name, report):
    dest = Path(os.environ["BENCH_OUT"]) / name
    dest.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print("Saved", dest, flush=True)
