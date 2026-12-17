# DataRoom API

Backend service for sharing confidential documents with teams and external partners (similar to a lightweight DocSend / Virtual Data Room).

I built this project to practice **FastAPI**, **async SQLAlchemy 2.0**, **PostgreSQL**, **S3/MinIO**, and access-control / audit logging patterns.

## Features

- **Auth & Rooms (RBAC):** JWT login/refresh with Argon2 password hashing, separate rooms with `owner`, `editor`, and `viewer` roles, and nested folders.
- **Documents:** File upload with type/size validation, SHA-256 checksums, automatic versioning (`v1`, `v2`, ...) for duplicate filenames, and S3/MinIO or local file storage.
- **External Share Links:**
  - Tokens (`dr_...`) are shown once on creation and stored hashed (SHA-256) in PostgreSQL.
  - Optional password protection, allowed recipient emails, expiration date, max view limit (enforced with an atomic SQL `UPDATE`), and instant revocation.
  - Optional **PDF watermarking** (`pypdf` + `reportlab`) that stamps the recipient email and UTC timestamp onto each page on download.
- **Audit Log:** Records both `allowed` and `denied` actions (uploads, downloads, permission denials, share link accesses) with filtering and CSV export.

## Stack

- Python 3.12+, FastAPI, Pydantic v2
- PostgreSQL 16, SQLAlchemy 2.0 (asyncpg), Alembic
- MinIO / S3 (`boto3`)
- `argon2-cffi`, `PyJWT`, `pypdf`, `reportlab`
- Docker Compose, `pytest`, `httpx`, `ruff`

## Running Locally

### With Docker Compose (API + PostgreSQL + MinIO)

```bash
docker compose up --build
```

- Swagger UI: `http://localhost:8000/docs`
- MinIO Console: `http://localhost:9001` (`minioadmin` / `minioadmin`)

### Running Tests (`uv`)

```bash
uv sync
uv run pytest -v
uv run ruff check .
```

## Main Endpoints

- `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, `POST /api/v1/auth/refresh`
- `POST /api/v1/rooms`, `GET /api/v1/rooms`
- `POST /api/v1/rooms/{room_id}/members`, `PATCH /api/v1/rooms/{room_id}/members/{member_id}`
- `POST /api/v1/rooms/{room_id}/folders`, `GET /api/v1/rooms/{room_id}/folders`
- `POST /api/v1/rooms/{room_id}/documents`, `GET /api/v1/rooms/{room_id}/documents/{id}/download`
- `POST /api/v1/rooms/{room_id}/share-links`, `POST /api/v1/rooms/{room_id}/share-links/{id}/revoke`
- `GET /api/v1/share/{token}`, `POST /api/v1/share/{token}/download`
- `GET /api/v1/rooms/{room_id}/audit-logs`, `GET /api/v1/rooms/{room_id}/audit-logs/export`

## Ideas / Next Steps

- Presigned S3 URLs for streaming large non-watermarked files directly from MinIO
- Folder-level share links (currently links target a single document)
- Rate limiting on public `/share/{token}` password attempts
