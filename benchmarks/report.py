"""Build a shareable Markdown report containing aggregate metrics only."""
import json
from pathlib import Path
import sys


def render(directory):
    def read(filename):
        return json.loads((directory / filename).read_text())

    lines = ["# GrabPic benchmark results", ""]
    if (directory/"coverage.json").exists():
        summary = read("coverage.json")["totals"]
        lines += ["## Application coverage", "",
                  f"{summary['covered_lines']:,} / {summary['num_statements']:,} statements "
                  f"({summary['percent_covered']:.2f}%). Includes app/ only.", ""]
    if (directory/"vectors.json").exists():
        lines += ["## Embedded Qdrant", "",
                  "Synthetic unit vectors, 512 dimensions, 80% in the queried event. "
                  "One client, 10 warm-ups, 100 timed self-queries per size.",
                  "", "| All points | Eligible | p50 (ms) | p95 (ms) |", "|---:|---:|---:|---:|"]
        for row in read("vectors.json"):
            lines.append("| {points:,} | {eligible:,} | {p50_ms:.3f} | {p95_ms:.3f} |".format(**row))
        lines.append("")
    if (directory/"demo.json").exists():
        demo = read("demo.json")
        b = demo["bulk"]
        q = demo["search"]
        lines += ["## CPU fixture via local HTTP", "",
                  "One public portrait encoded 25 times at different JPEG quality levels. "
                  "Timing only. No recognition quality can be inferred.", "",
                  f"- First upload to first completed scan took {demo['cold_single']['seconds']:.3f} s.",
                  f"- Warm batch of {b['images']} files produced {b['embeddings']} embeddings "
                  f"in {b['seconds']:.3f} s ({b['images_per_second']} images/s). "
                  f"The upload response arrived after {b['ack_ms']} ms.",
                  f"- Owner search, {q['n']} successful sequential POSTs after five warm-ups, "
                  f"p50 {q['p50_ms']:.1f} ms and p95 {q['p95_ms']:.1f} ms. "
                  "Includes HTML generation and transfer. Excludes browser rendering and subsequent downloads.",
                  "", "| Worker phase | CPU (100% per core) | Peak sampled RSS (MiB) |",
                  "|---|---:|---:|"]
        for key in ("bulk", "search"):
            lines.append(f"| {key} | {demo[key]['worker_cpu_percent']}% | {demo[key]['worker_peak_rss_mib']} |")
        lines += ["", "## Locust · authenticated GET /my-events", "",
                  "Separate sessions of one account, one album, no think time, two warm-up seconds per level. "
                  "This endpoint does not run face recognition.",
                  "", "| Users | Seconds | Completed | Failures | Successful RPS | p95 (ms) |",
                  "|---:|---:|---:|---:|---:|---:|"]
        for row in demo["locust"]["loads"]:
            lines.append("| {users} | {seconds} | {requests} | {failures} | {successful_rps} | {p95_ms:.2f} |".format(**row))
        lines += ["", f"Python {demo['python']}, PostgreSQL {demo['postgres']}, Locust {demo['locust']['version']}.",
                  ", ".join(f"{name} {v}" for name, v in demo["packages"].items()) + ".", ""]
    if (directory/"quality.json").exists():
        result = read("quality.json")
        lines += ["## Labelled photo retrieval", "",
                  "Micro metrics over query–photo pairs. Rejected queries predict an empty result set.",
                  f"Threshold selected on validation by F1, precision and then higher cutoff ({result['selected_threshold']}).",
                  ""]
        for key in ("validation", "test"):
            lines.append(f"- {key} " + ", ".join(f"{v} {k}" for k, v in result[key].items()))
        lines += ["", "| Split | Threshold | Precision | Recall | F1 | TP | FP | FN | TN |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for name, row in ([("validation", r) for r in result["sweep"]] +
                          [("test default", result["test_at_default"]), ("test selected", result["test_at_selected"])]):
            lines.append(f"| {name} | " + "{threshold:.2f} | {precision:.3f} | {recall:.3f} | {f1:.3f} | {tp} | {fp} | {fn} | {tn} |".format(**row))
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    (folder / "report.md").write_text(render(folder))
    print("Report", folder / "report.md")
