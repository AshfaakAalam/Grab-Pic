# GrabPic

**Collect photos from everyone at an event. Find the ones you’re in with a selfie.**

GrabPic is a self-hosted photo album for events. Organizers invite people with a link. Members can add photos from their phones, browse the entire album, or search for their face within that event.

[See the app](#inside-an-event) · [How search works](#how-search-works) · [Run locally](#fresh-installation)

![GrabPic home page with the Create an event button and a collage of event photos](docs/images/home.jpg)

## Inside an event

| Shared album | Find my photos |
| :---: | :---: |
| <img src="docs/images/album.png" alt="Space Club album with two photos and controls for uploading, inviting members and searching" height="455"> | <img src="docs/images/face-search.png" alt="The search page shows camera and gallery options, two completed scans and one possible match" height="455"> |

In this demo, the album contains a portrait and a rocket launch. Using the same portrait as the query returns one possible match. The images come from the [scikit-image sample collection](https://scikit-image.org/docs/stable/api/skimage.data.html) courtesy of NASA and SpaceX.

- **Organizers** can replace or revoke invitations, remove members, delete photos and retry incomplete scans.
- **Members** can upload, download, filter by **My uploads** and search using a camera or an existing image.
- **Access is album-wide.** Everyone who joins can see all photos in the event. Face search filters the album for convenience.

## How search works

```mermaid
flowchart TD
    B[Browser] -->|Requests and selfies| A[FastAPI]
    A -->|Access and metadata| P[(PostgreSQL)]
    A -.->|Optional rate limits| R[(Redis)]
    A -->|Store or authorize| S[Local disk or private R2]
    B -.->|Signed R2 transfers| S
    S -->|Index photos| F[InsightFace]
    A -->|Analyze query selfie| F
    F -->|512-D vectors| Q[(Qdrant)]
    Q -->|Event matches| A
```

1. **Index once.** After upload, a background task detects and aligns faces. InsightFace runs ArcFace through ONNX Runtime to create a 512-dimensional vector for each detected face. The album tracks pending, completed and failed scans.
2. **Search within one event.** GrabPic converts a single-face selfie into a query vector and searches Qdrant by cosine similarity. The selfie stays out of the album and the vector index.
3. **Verify each result.** GrabPic checks that each candidate still belongs to a photo in the event in PostgreSQL. If several faces match one photo, only the highest score counts. Less certain matches appear separately for review.

### Engineering choices

- **Direct transfers.** In [R2 mode](R2_SETUP.md), the browser sends files directly to private storage. FastAPI checks membership and issues short-lived signed URLs. The scanner still reads each uploaded image.
- **Gallery previews.** The album and face search results use private WebP thumbnails so visitors can browse without downloading every original.
- **Recoverable deletion.** PostgreSQL records cleanup work in the same transaction that removes photo records. Failed file and vector deletions can be retried.
- **Traffic controls.** With `REDIS_URL` configured, Redis token buckets limit requests by IP, account or event. Lua makes each bucket update atomic. A separate per-process limit bounds concurrent face searches.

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

Obtain permission before uploading photos or indexing faces. The server processes images and stores face embeddings. Administrators with storage credentials can read originals. Treat matches as suggestions, and keep invitations and signed links private.

Review the [InsightFace model licence](https://github.com/deepinsight/insightface#license) before use. The pretrained models supplied by InsightFace are restricted to non-commercial research. The bundled fonts include their licences in [static/ui](static/ui/).
