# GrabPic sample benchmark results

![CPU sample performance](baseline/performance.svg)

## Application coverage

966 / 1,141 statements (84.66%). Includes app/ only.

## Embedded Qdrant

Synthetic unit vectors, 512 dimensions, 80% in the queried event. One client, 10 warm-ups, 100 timed self-queries per size.

| All points | Eligible | p50 (ms) | p95 (ms) |
|---:|---:|---:|---:|
| 100 | 80 | 1.389 | 2.728 |
| 1,000 | 800 | 12.447 | 21.275 |
| 10,000 | 8,000 | 115.841 | 163.061 |

## CPU fixture via local HTTP

One public portrait encoded 25 times at different JPEG quality levels. Timing only. No recognition quality can be inferred.

- First upload to first completed scan took 5.524 s.
- Warm batch of 24 files produced 24 embeddings in 40.298 s (0.596 images/s). The upload response arrived after 41.19 ms.
- Owner search, 100 successful sequential POSTs after five warm-ups, p50 1540.8 ms and p95 2100.7 ms. Includes HTML generation and transfer. Excludes browser rendering and subsequent downloads.

| Worker phase | CPU (100% per core) | Peak sampled RSS (MiB) |
|---|---:|---:|
| bulk | 187.2% | 833.6 |
| search | 195.5% | 863.0 |

## Locust · authenticated GET /my-events

Separate sessions of one account, one album, no think time, two warm-up seconds per level. This endpoint does not run face recognition.

| Users | Seconds | Completed | Failures | Successful RPS | p95 (ms) |
|---:|---:|---:|---:|---:|---:|
| 1 | 15.001 | 265 | 0 | 17.67 | 69.72 |
| 5 | 15.001 | 1022 | 0 | 68.13 | 116.08 |
| 10 | 15.003 | 1501 | 0 | 100.05 | 163.91 |

Python 3.12.14, PostgreSQL 17.12 (Debian 17.12-0+deb13u1), Locust 2.48.0.
fastapi 0.165.2, uvicorn 0.56.0, httpx 0.29.0, numpy 2.5.5, sqlalchemy 2.1.10, qdrant-client 1.20.0, insightface 2.1, onnxruntime 1.32.0, scikit-image 0.26.0, psutil 7.2.2, pytest-cov 7.1.0.

## How to read this run

The GrabPic application was at `ebbc6b1`. The application suite passed
25/25 tests. The reported coverage counts executed statements in the
application, including the legacy password utility. It does not measure
how many faces were correctly recognised.

These measurements come from one run per workload on a shared Linux
cloud machine (AMD EPYC 9V74, two CPUs worth of quota, 8 GiB memory
limit). Model weights were already cached. The real CPU model ran on
JPEG variants of the same 512 × 512 public scikit-image astronaut image.
All 25 HTTP fixture images were indexed. One Uvicorn process served
loopback requests, with the local database and clients on the same host.
OpenBLAS, OMP and MKL thread environment variables were set to 1.
The independent vector test used synthetic points. No 10,000-image album
or production network was tested.

The first 303 acknowledgement and the last completed scan are separate
milestones. The slower indexing time is what determines when all photos
are searchable. The 10-user run exercises only the authenticated event list.
Percentiles from separate tests cannot be subtracted to
estimate model inference time.

The only reported recognition-quality numbers should come from a future
labelled, consented run. Precision, recall, F1 and a tuned threshold remain
unmeasured. The app still uses its original 0.40 main cutoff.

[Method and reproduction steps](README.md) · [Raw timing data](baseline/)
