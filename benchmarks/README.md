# GrabPic benchmarks

[Measured sample run](RESULTS.md) · [Label template](labels.example.json)

The sample answers performance questions with controlled inputs. The optional
quality run evaluates manually labelled, consented data that you keep locally.
No new application routes, schema changes, existing accounts or tunnel needed.

## Linux quick start

From the repository root, use a separate virtual environment for benchmarking.
Install PostgreSQL server tools including `initdb`, `pg_ctl` and `pg_config`
(17 was used here). Run as your regular Linux user. Use a Python version
supported by your project's native dependencies. The sample used Python 3.12.

```bash
python3 -m venv .venv-bench
source .venv-bench/bin/activate
python -m pip install -r requirements.txt -r requirements-test.txt -r benchmarks/requirements.txt
python -m pytest benchmarks/checks.py -q
bash benchmarks/run.sh sample
```

If your existing GrabPic venv is already working, you can instead activate it
and install the test and benchmark requirements. If PostgreSQL binaries aren't
on PATH, prefix it with your installation's bin folder. For example on Ubuntu
use `export PATH="/usr/lib/postgresql/17/bin:$PATH"`. Use a writable
filesystem for the venv. On a mounted drive without symlink support use
`python3 -m venv --copies ~/.venvs/grabpic-bench` and activate that path.

The runner uses CPU and the buffalo_l pack. It looks under
`$HOME/.insightface/models/buffalo_l`. Set `FACE_MODEL_ROOT` to your existing
model root in the shell if needed. InsightFace may fetch missing model files
on first use. Review the applicable model licence before use. Pre-cache
weights and run a short smoke check before recording performance.

| Command after `bash benchmarks/run.sh` | Scope |
| --- | --- |
| `sample` | Vectors, app tests, indexing, search and authenticated load |
| `vectors` | Embedded Qdrant only, no PostgreSQL or ML weights |
| `coverage` | Existing tests against a fresh migrated PostgreSQL database |
| `demo --samples 5 --seconds 3` | Short functional check, too few samples for a stable p95 |
| `demo` | 100 timed searches and 15 seconds per load level |
| `quality --dataset "$HOME/grabpic-eval/labels.json" --consent-confirmed` | Private labelled evaluation |

Each invocation creates a new ignored folder under `benchmarks/runs/`.
Open `report.md` there. JSON files include numeric measurements. Run the same
command at least three times on an otherwise idle host and report variance
before making capacity claims. Record the CPU quota, RAM, GPU/provider,
package versions, repo commit, photo sizes and counts for comparisons.
Run `python -m pip freeze` in your test environment if you need an exact
environment snapshot. Review it for personal paths and private URLs before sharing.

## Safety and isolation

The runner starts a new PostgreSQL cluster on a private temporary Unix socket
and migrates it. It overrides app database, mail, storage, Qdrant and face
settings for child processes. It stops the cluster and cleans up the temporary
files on normal exit. A forced process kill or power failure can leave private
temporary files behind. Keep the dataset on a protected local filesystem.
Do not expose the benchmark server through a tunnel. The HTTP test binds to
an ephemeral loopback port. Locust targets only this local fixture.
The quality run uses application services directly and never starts a web server.

Do not commit participant photos, personal IDs, raw vectors or label manifests.
Keep your data outside Git. The names `benchmarks/data/`, `benchmarks/private/`
and `benchmarks/runs/` are also ignored. The committed sample contains only
aggregate measurements and numeric timings.

## What each metric means

- **Coverage** runs the existing `tests/` suite with pytest-cov against all of
  `app/`. It measures Python statement execution. Branch coverage, model
  quality and browser JavaScript coverage are separate questions.
- **Vector query** uses the application's VectorStore with fresh disk-backed
  embedded Qdrant collections. Seed 42 generates 512-dimensional normalised
  synthetic points. 80% belong to the event. An indexed vector is queried
  with the real event filter, limit 500 and cutoff 0.34. Every response must
  include the correct nearest point first and exclude the other event.
  Ten warm-ups precede 100 samples. Self-queries against random vectors tend
  to return one hit. The run excludes insertion, inference, HTTP and SQL.
- **Bulk processing** uses the public scikit-image astronaut fixture. The
  first file warms the model, then one multipart request sends 24 JPEG
  variants at quality 71–94. Time starts before POST and ends when every new
  SQL row is done, polled every 20 ms plus DB time. A failed/missing image or
  unexpected face count invalidates the run. The 303 alone is too early.
- **Search latency** uses one signed-in owner, 25 same-portrait photos,
  a quality-96 JPEG query, one Uvicorn worker and a persistent loopback HTTP
  connection. A successful request returns HTTP 200 and 25 main results.
  Five warm-ups precede 100 sequential POSTs. Timing uses perf_counter through
  the complete HTML body. This includes inference, Qdrant, SQL and rendering.
  It excludes Cloudflare, client-side rendering and subsequent image requests.
  NumPy computes linear p50 and p95 percentiles.
- **Worker resources** use psutil with 100 ms RSS sampling and process CPU
  time divided by wall time. 100% is one logical CPU. Separate PostgreSQL
  and load generator processes are excluded. Embedded Qdrant shares worker memory.
- **Concurrent API load** uses Locust, separate active sessions for one
  account, one album, no think time and increasing 1/5/10 user levels.
  The two-second warm-up per level is excluded. Completed responses in the
  measurement window count toward successful RPS only if status and album
  text match. p95 uses nearest rank over successful responses. Login, image
  downloads and face searches are outside this workload. A short loopback run
  on a shared client/server host cannot establish production capacity.

## Labelled quality evaluation

1. Ask every participant for permission for local face processing, explain
   the purpose, where files live and when you will delete them. Use a fresh
   folder outside the repository and give people pseudonyms such as p01.
2. Copy `benchmarks/labels.example.json` into the folder as `labels.json`.
   Replace the example paths and labels. Paths are relative to that file.
   Include a mix of close-ups, crowded groups, side profiles, low light,
   clear single-face selfies and images without the queried person.
3. Each split is a separate event. Label **everyone visible** in each gallery
   image manually, including people the detector might miss. Use an empty
   list for a scene with no people. A query is one separate selfie and one
   subject ID. Include negatives and positives in both splits.
4. Keep people, events and images separate between validation and test. Use
   new photos for selfies. Avoid crops, re-encodings and near duplicates of
   gallery photos. The loader rejects exact duplicate bytes, overlapping IDs,
   missing files, paths escaping the dataset folder and single-class splits.
   It cannot check consent or detect all near duplicates.
5. Run the command below after confirming consent. Results stay in the ignored
   runs folder. Do not repeatedly tune against the held-out test results.

```bash
bash benchmarks/run.sh quality \
  --dataset "$HOME/grabpic-eval/labels.json" --consent-confirmed
```

Gallery files pass through GrabPic validation, storage and indexing. Each
query uses the same analyzer and SQL-verified, event-filtered, best-per-photo
retrieval as the app. For the sweep it fetches once down to 0.30 with the
normal 500-face limit. Each candidate cutoff is then applied to the scores.
The default 0.40 measures the main match group only. A query with zero or
multiple detected faces is reported as rejected and predicts an empty set,
so any relevant photos count as misses. Scan infrastructure failures stop
the run. Invalid image files must be corrected before running.

The scoring unit is a **query–photo pair**. Each photo counts once per
query, even if several faces matched. Pool pairs for micro precision
TP/(TP+FP), recall TP/(TP+FN) and F1 2TP/(2TP+FP+FN). Undefined values
are set to zero. Repeated queries contribute repeated pairs. Report the
number of people, gallery images, queries and rejected selfies alongside
quality metrics. The validation set determines the cutoff by highest F1,
then precision, then highest cutoff. The untouched test set compares only
the selected cutoff and the default. No app setting is changed.

## How to interpret the results

- **p95 latency** is the time within which about 95% of measured requests finished.
- **Precision** is the fraction of returned photos that actually contain the
  person. **Recall** is the fraction of all labelled photos of that person
  that the search found.
- **Requests per second (RPS)** depends on the endpoint. Report the event
  list and selfie search separately.
- **10,000 synthetic vectors** describes the size of the test index. It
  tells you nothing about the number of distinct people or photos.

## Chart

For a completed `sample` folder, optionally install Matplotlib in the same
environment and run the command below. Substitute the result folder printed
at the start of your run. It writes a local `performance.svg` chart.

```bash
python -m pip install 'matplotlib>=3.7'
python -m benchmarks.plot benchmarks/runs/sample-XXXXXXXX
```
