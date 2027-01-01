FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FACE_USE_GPU=false \
    FACE_MODEL_ROOT=/data/insightface \
    UPLOAD_DIR=/data/uploads

WORKDIR /srv/grabpic
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 grabpic \
    && install -d -o grabpic -g grabpic /data/insightface /data/uploads

# A custom CA bundle can be supplied as a build secret behind a TLS proxy.
RUN --mount=type=bind,source=requirements.txt,target=requirements.txt \
    --mount=type=secret,id=pip_ca,target=/etc/ssl/certs/ca-certificates.crt \
    python -m pip install --no-cache-dir --no-compile --cert /etc/ssl/certs/ca-certificates.crt \
    -r requirements.txt 'insightface==2.1' 'qdrant-client~=1.20.0' \
    && python -m pip check

# .dockerignore restricts this layer to source, migrations and UI files.
COPY --chmod=u=rwX,go=rX . ./

USER grabpic
EXPOSE 8000
CMD ["sh", "-ec", "python -m alembic upgrade head && exec python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"]
