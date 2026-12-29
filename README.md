# GrabPic

**Collect photos from everyone at an event. Find the ones you’re in with a selfie.**

GrabPic is a self-hosted photo album for events. Organizers invite people with a link. Members can add photos from their phones, browse the entire album, or search for their face within that event.

[Inside an event](#inside-an-event) · [How search works](#how-search-works) · [Benchmarks](#benchmarks) · [Run locally](#fresh-installation)

## Inside an event

- **Organizers** can replace or revoke invitations, remove members, delete photos and retry incomplete scans.
- **Members** can upload, download, filter by **My uploads** and search using a camera or an existing image.
- **Access is album-wide.** Everyone who joins can see all photos in the event. Face search filters the album for convenience.

## How search works

```mermaid
flowchart TD
    B[Browser] -->|Requests and selfies| A[FastAPI]
    A -->|Access and metadata| P[(PostgreSQL)]
    A -->|Store uploads| S[Local disk]
    S -->|Index photos| F[InsightFace]
    A -->|Analyze query selfie| F
    F -->|512-D vectors| Q[(Qdrant)]
    Q -->|Event matches| A
```

1. **Index once.** After upload, a background task detects and aligns faces. InsightFace runs ArcFace through ONNX Runtime to create a 512-dimensional vector for each detected face. The album tracks pending, completed and failed scans.
2. **Search within one event.** GrabPic converts a single-face selfie into a query vector and searches Qdrant by cosine similarity. The selfie stays out of the album and the vector index.
3. **Verify each result.** GrabPic checks that each candidate still belongs to a photo in the event in PostgreSQL. If several faces match one photo, only the highest score counts. Less certain matches appear separately for review.

### Engineering choices

- **Private photo access.** FastAPI checks event membership before serving a photo. Only the interface assets are publicly mounted.
- **Recoverable deletion.** PostgreSQL records cleanup work in the same transaction that removes photo records. Failed file and vector deletions can be retried.
- **Optional cloud storage on `work`.** The [Cloudflare R2 integration](https://github.com/AshfaakAalam/Grab-Pic/blob/work/R2_SETUP.md) lets browsers transfer images directly to a private bucket using short-lived signed URLs. The scanner still reads uploaded images.

## Benchmarks

A [local CPU benchmark](https://github.com/AshfaakAalam/Grab-Pic/blob/work/benchmarks/RESULTS.md) on commit `ebbc6b1` used one Uvicorn worker and a two-core CPU quota. The run used local photo storage.

| Workload | Measured result |
| --- | ---: |
| 100 warm selfie searches over 25 JPEG variants of one portrait | 1.54 s median · 2.10 s p95 |
| Upload through indexing, 24 images with the model warm | 0.596 images/s |
| Qdrant search, 10,000 synthetic vectors with 8,000 in the event | 163 ms p95 |
| Authenticated event list, 10 concurrent sessions over 15 seconds | 100.05 requests/s · 0 failures |

The portrait fixture measures latency. Measuring recognition accuracy requires a separate labelled dataset. [Reproduce the benchmarks on `work`](https://github.com/AshfaakAalam/Grab-Pic/blob/work/benchmarks/README.md).

## Fresh installation

Start with Python 3.12 and PostgreSQL. GrabPic defaults to local photo storage and embedded Qdrant, so you can run the demo with a single Uvicorn worker. From the root of this checkout on Linux or macOS, run the following commands.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp -n .env.example .env
```

Create an empty PostgreSQL database and give the application user ownership. Set `DATABASE_URL` in `.env` using the `postgresql+psycopg://` format shown in [.env.example](.env.example). Then apply the schema and start the server.

```bash
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

Open [localhost:8000](http://127.0.0.1:8000), create an account and start an event. The first scan may download the face model. Wait for the scan to finish before searching.

## Privacy and model use

Obtain permission before uploading photos or indexing faces. The server processes images and stores face embeddings. Server administrators can read the originals. Treat matches as suggestions and keep invitation links private.

Review the [InsightFace model licence](https://github.com/deepinsight/insightface#license) before use. The pretrained models supplied by InsightFace are restricted to non-commercial research. The bundled fonts include their licences in [static/ui](static/ui/).
