"""Optional performance visualisation. Usage: python -m benchmarks.plot RUN_DIR"""
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def plot(folder):
    def load(filename):
        return json.loads((folder / filename).read_text())

    demo, vectors = load("demo.json"), load("vectors.json")
    loads = demo["locust"]["loads"]
    plt.rcParams.update({"font.size": 10, "svg.fonttype": "none", "svg.hashsalt": "grabpic"})
    fig, axs = plt.subplots(1, 3, figsize=(14, 4.5))
    fig.subplots_adjust(left=.06, right=.975, top=.74, bottom=.24, wspace=.35)
    fig.text(.05, .91, "GrabPic  /  Local CPU benchmark", weight="bold", fontsize=18, color="#153544")
    fig.text(.05, .84, "One worker   •   PostgreSQL   •   Embedded Qdrant   •   No external network", color="#4d6670")
    fig.text(.05, .045, "The photo fixture uses JPEG variants of one portrait. The vector test uses synthetic points. The Locust test reads the events page.", color="#4d6670")
    for ax in axs:
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#dce4e5")
        ax.tick_params(length=0, pad=7)
    ax = axs[0]
    times = np.sort(demo["search"]["samples_ms"]) / 1000
    ax.plot(np.linspace(0, 100, len(times)), times, color="#075f70", lw=2.5)
    p95 = demo["search"]["p95_ms"] / 1000
    ax.scatter([95], [p95], color="#b44c1a", zorder=5)
    ax.text(.04, .89, f"p95  {p95:.3f} s", transform=ax.transAxes, color="#9a4215", weight="bold")
    ax.set_ylim(0, max(times)*1.22)
    ax.set_title("Selfie search  ·  seconds", loc="left", weight="bold")
    ax.set_xlabel("Request percentile")
    for ax, title, xlabel, labels, vals, colour in [
        (axs[1], "Vector query  ·  p95 ms", "Total points", [f"{v['points']:,}" for v in vectors],
         [v["p95_ms"] for v in vectors], "#126979"),
        (axs[2], "My Events  ·  successful RPS", "Concurrent users", [str(v["users"]) for v in loads],
         [v["successful_rps"] for v in loads], "#405789")]:
        bars = ax.bar(labels, vals, width=.58, color=colour)
        ax.bar_label(bars, fmt="%.2f", padding=4)
        ax.set_ylim(0, max(vals)*1.22)
        ax.set_xlabel(xlabel)
        ax.set_title(title, loc="left", weight="bold")
    fig.savefig(folder/"performance.svg", metadata={"Date": None})
    plt.close(fig)


if __name__ == "__main__":
    plot(Path(sys.argv[1]))
