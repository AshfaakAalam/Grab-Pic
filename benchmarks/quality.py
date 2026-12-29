"""Photo retrieval quality. Use only consented, manually labelled local material."""
import hashlib
import json
from io import BytesIO

import numpy as np
from sklearn.metrics import precision_recall_fscore_support

from benchmarks.common import save

THRESHOLDS = (0.30, 0.34, 0.36, 0.38, 0.40, 0.42, 0.45, 0.50, 0.55, 0.60)


def read_manifest(path):
    root = path.resolve().parent
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or set(data) != {"validation", "test"}:
        raise ValueError("Expected validation and test")
    known = set()
    previous = set()
    for split in ("validation", "test"):
        album = data[split]
        identities = set()
        for kind in ("gallery", "queries"):
            if not isinstance(album.get(kind), list) or not album[kind]:
                raise ValueError(f"{split}: provide {kind}")
            for row in album[kind]:
                ids = row["people"] if kind == "gallery" else [row["person"]]
                if not isinstance(ids, list) or any(not isinstance(i, str) or not i.strip() for i in ids):
                    raise ValueError("Use nonempty pseudonyms or an empty gallery label list")
                identities.update(ids)
                image = (root / row["file"]).resolve()
                if not image.is_relative_to(root) or not image.is_file():
                    raise ValueError("Image missing or outside dataset directory")
                fingerprint = hashlib.sha256(image.read_bytes()).digest()
                if fingerprint in known:
                    raise ValueError("Repeated image bytes: keep queries and gallery separate")
                known.add(fingerprint)
                row["file"] = image
        if previous & identities:
            raise ValueError("Validation and test identities must be disjoint")
        previous.update(identities)
        labels = [q["person"] in p["people"] for q in album["queries"] for p in album["gallery"]]
        if not any(labels) or all(labels):
            raise ValueError("Each split needs positive and negative query-photo pairs")
    return data


def metrics(labels, scores, threshold):
    truth = np.asarray(labels, dtype=bool)
    predicted = np.asarray(scores) >= threshold
    p, r, f, _ = precision_recall_fscore_support(truth, predicted, average="binary", zero_division=0)
    return dict(threshold=threshold, precision=float(p), recall=float(r), f1=float(f),
                tp=int((truth & predicted).sum()), fp=int((~truth & predicted).sum()),
                fn=int((truth & ~predicted).sum()), tn=int((~truth & ~predicted).sum()))


def select_threshold(rows):
    return max(rows, key=lambda row: (row["f1"], row["precision"], row["threshold"]))["threshold"]


def image_bytes(path, settings):
    from mimetypes import guess_type
    from starlette.datastructures import Headers, UploadFile
    from app.services.uploads import validate_image

    data = path.read_bytes()
    file = UploadFile(BytesIO(data), filename=path.name,
                      headers=Headers({"content-type": guess_type(str(path))[0] or ""}))
    meta = validate_image(file, settings.max_upload_size_bytes)
    return data, meta


def measure(album, name):
    from app.db.database import SessionLocal
    from app.db.models import Event, Photo, User
    from app.core.config import get_settings
    from app.dependencies import get_face_analyzer, get_vector_store, get_storage
    from app.services.face_pipeline import find_matching_photos, index_photos

    config = get_settings()
    analyzer, store, storage = get_face_analyzer(), get_vector_store(), get_storage(config)
    with SessionLocal() as db:
        owner = User(email=f"{name}@example.org")
        event = Event(user=owner, name=name)
        db.add(event)
        db.flush()
        photos = []
        for i, row in enumerate(album["gallery"]):
            data, meta = image_bytes(row["file"], config)
            key = f"{name}/{i}{meta.extension}"
            storage.save(key, BytesIO(data))
            photo = Photo(event_id=event.id, storage_key=key, original_filename=f"{i}{meta.extension}",
                          content_type=meta.content_type, file_size=meta.size, uploaded_by_id=owner.id)
            db.add(photo)
            photos.append(photo)
        db.commit()
        ids = [p.id for p in photos]
        index_photos(ids, SessionLocal, storage, analyzer, store)
        db.expire_all()
        if any(p.face_status != "done" for p in photos):
            raise RuntimeError("Failed scan, fix infrastructure before measuring quality")
        truth, scores, rejected = [], [], 0
        for query in album["queries"]:
            data, _ = image_bytes(query["file"], config)
            faces = analyzer.analyze(data)
            hits = {}
            if len(faces) == 1:
                matches = find_matching_photos(db, event, faces[0].embedding, store, config,
                                                threshold=min(THRESHOLDS))
                hits = {p.id: score for p, score in matches}
            else:
                rejected += 1
            for pid, label in zip(ids, album["gallery"]):
                truth.append(query["person"] in label["people"])
                scores.append(hits.get(pid, -1.0))
        return truth, scores, dict(gallery=len(ids), queries=len(album["queries"]),
                                   rejected_queries=rejected, embeddings=store.count_faces(event.id))


def evaluate(path):
    albums = read_manifest(path)
    y, scores, info = measure(albums["validation"], "validation")
    sweep = [metrics(y, scores, t) for t in THRESHOLDS]
    if not any(row["tp"] for row in sweep):
        raise ValueError("No validation true positives. Check the labels and scan quality before selecting a threshold.")
    chosen = select_threshold(sweep)
    y, scores, test_info = measure(albums["test"], "test")
    result = dict(validation=info, sweep=sweep, selected_threshold=chosen, test=test_info,
                  test_at_selected=metrics(y, scores, chosen), test_at_default=metrics(y, scores, .40))
    save("quality.json", result)
    print("Held-out test", result["test_at_selected"])
