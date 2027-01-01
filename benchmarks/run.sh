#!/usr/bin/env bash
# Run from the repository root with a project virtualenv active.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
mode=${1:-sample}
case "$mode" in
  sample|quality|coverage|vectors|demo) ;;
  *) echo "Usage: bash benchmarks/run.sh [sample|vectors|coverage|demo|quality]" >&2; exit 2 ;;
esac
shift || true
export OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1
mkdir -p benchmarks/runs
out=$(mktemp -d "benchmarks/runs/${mode}-XXXXXXXX")
export BENCH_OUT="$PWD/$out"
echo "Results: $out"
if [[ "$mode" == vectors || "$mode" == sample ]]; then
  python -m benchmarks.vectors
  if [[ "$mode" == vectors ]]; then python -m benchmarks.report "$out"; exit 0; fi
fi
if ! command -v initdb >/dev/null && command -v pg_config >/dev/null; then
  export PATH="$(pg_config --bindir):$PATH"
fi
command -v initdb >/dev/null || { echo "PostgreSQL server tools (initdb, pg_ctl) required" >&2; exit 1; }
work=$(mktemp -d /tmp/grabpic-bench-XXXXXXXX)
cleanup() {
  if [[ -f "$work/db/postmaster.pid" ]]; then
    pg_ctl -D "$work/db" -m fast -w stop >/dev/null || return
  fi
  python -c 'import shutil,sys; shutil.rmtree(sys.argv[1])' "$work"
}
trap cleanup EXIT
export GRABPIC_BENCH_TEMP="$work" PGPORT=5432
unset PGUSER PGHOST PGDATABASE PGSERVICE PGSERVICEFILE
initdb -D "$work/db" --auth-local=peer --auth-host=scram-sha-256 --encoding=UTF8 --no-locale >/dev/null
pg_ctl -D "$work/db" -o "-c listen_addresses='' -c unix_socket_directories=$work" -l "$work/postgres.log" -w start >/dev/null
export DATABASE_URL="postgresql+psycopg:///postgres?host=$work"
export STORAGE_BACKEND=local REDIS_URL=""  # Isolate performance runs from live counters.
export UPLOAD_DIR="$work/uploads" QDRANT_PATH="$work/qdrant" QDRANT_URL='' QDRANT_API_KEY='' QDRANT_COLLECTION=grabpic_faces
export APP_BASE_URL=http://127.0.0.1:8000 SESSION_COOKIE_SECURE=false MAX_UPLOAD_SIZE_MB=10 SQL_ECHO=false
export SMTP_HOST='' SMTP_FROM='' SMTP_PASSWORD='' SMTP_USERNAME='' SMTP_PORT=587
export FACE_MODEL_ROOT="${FACE_MODEL_ROOT:-$HOME/.insightface}" FACE_MODEL_NAME=buffalo_l FACE_USE_GPU=false
export FACE_MATCH_THRESHOLD=0.40 FACE_REVIEW_THRESHOLD=0.34 FACE_SEARCH_LIMIT=500
export FACE_DET_SIZE=960 FACE_MIN_DET_SCORE=0.6 FACE_MIN_SIZE_PX=40 SHOW_MATCH_SCORES=true
python -m alembic upgrade head
if [[ "$mode" == coverage || "$mode" == sample ]]; then
  export COVERAGE_FILE="$work/.coverage"
  python -m pytest tests -q --cov=app --cov-report=term-missing --cov-report="json:$out/coverage.json" | tee "$out/tests.txt"
  if [[ "$mode" == coverage ]]; then python -m benchmarks.report "$out"; exit 0; fi
fi
python -m benchmarks.run "$mode" "$@"
python -m benchmarks.report "$out"
