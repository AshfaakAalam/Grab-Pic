"""Local Qdrant query scaling, single client, deterministic synthetic inputs."""
from contextlib import closing
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID

import numpy as np
from qdrant_client import QdrantClient

from app.services.vector_store import VectorStore
from benchmarks.common import save, timings


def run():
    rng = np.random.default_rng(42)
    reports = []
    for size in (100, 1000, 10000):
        vectors = rng.normal(size=(size, 512)).astype(np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        with TemporaryDirectory() as folder, closing(QdrantClient(path=folder)) as client:
            store = VectorStore(lambda: client, "grabpic_faces", 512, False)
            for start in range(0, size, 250):
                points = []
                for i in range(start, min(size, start + 250)):
                    key = str(UUID(int=i + 1))
                    points.append((key, vectors[i], dict(event_id=1 if i % 5 else 2,
                                                         photo_id=i + 1, face_id=key)))
                store.insert_embeddings(points)
            if store.count_faces() != size or store.count_faces(1) != size * 4 // 5:
                raise RuntimeError("Unexpected index size")
            samples = []
            for step, i in enumerate(rng.choice(np.flatnonzero(np.arange(size) % 5), 110)):
                t = perf_counter()
                hits = store.search_embeddings(1, vectors[i], 500, 0.34)
                elapsed = (perf_counter() - t) * 1000
                if not hits or hits[0].photo_id != i + 1 or any((h.photo_id - 1) % 5 == 0 for h in hits):
                    raise RuntimeError("Wrong nearest point or wrong event")
                if step >= 10:
                    samples.append(elapsed)
            reports.append(dict(points=size, eligible=size * 4 // 5, **timings(samples)))
            print(size, "points p95 ms", reports[-1]["p95_ms"], flush=True)
    save("vectors.json", reports)


if __name__ == "__main__":
    run()
