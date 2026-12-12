# CollabDocs API

CollabDocs is an API-only collaborative documentation backend built with Django REST Framework. It supports user registration, role-based workspaces, versioned documents, threaded comments, tags, and workspace audit logs.

## Requirements

- Python 3.9+
- PostgreSQL 12+

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
```

Set `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, and a secure `SECRET_KEY` in `.env`. Create the PostgreSQL database named in `DB_NAME` before migrating. The committed `.env.example` contains placeholders only.

The root `.env` is ignored by Git and currently contains a local-development-only password so the supplied Compose stack starts without committing credentials. Change it before using the stack beyond local development.

## Run with Docker Compose

Docker Compose starts PostgreSQL and the API. The database is published on host port `5433` by default (container port `5432`), avoiding collisions with a host PostgreSQL service. The API waits for the database health check and applies migrations on startup.

```bash
docker compose up --build
```

The API is available at `http://127.0.0.1:8000/api/`. To stop the containers while preserving database data, run `docker compose down`.

## Swagger and authentication

- Swagger UI: `http://127.0.0.1:8000/api/docs/`
- OpenAPI schema: `http://127.0.0.1:8000/api/schema/`

In Swagger UI, select **Authorize** and enter an API user's HTTP Basic username and password. This is separate from the PostgreSQL connection credential. Register an API user with:

```http
POST /api/users/
Content-Type: application/json

{
  "username": "your_username",
  "email": "you@example.com",
  "password": "choose-a-strong-password"
}
```

Then authorize with that account and use **Try it out** on the workspace and document endpoints. Workspace creation makes the requester an admin member automatically. Document saves create versions; duplicate workspace membership returns `409 Conflict`. List endpoints support query filters, including `search`, `status`, `workspace`, `tag`, `actor`, `from`, and `to` where applicable. Use ISO-8601 values for `from` and `to`.

## Migrations and server

```bash
python manage.py migrate
python manage.py runserver
```

The initial schema and custom user-manager migrations are included in `api/migrations/`. Run `python manage.py makemigrations api` only after changing models.

The API is available at `http://127.0.0.1:8000/api/`. Register at `POST /api/users/`; subsequent requests use HTTP Basic authentication with that username and password. For production, terminate TLS and configure a secure authentication scheme and deployment settings.

## Endpoint surface

| Resource | Routes |
| --- | --- |
| Users | `POST /users/`, `GET /users/{id}/` |
| Workspaces | `POST /workspaces/`, `GET /workspaces/{id}/`, `POST` and `GET /workspaces/{id}/members/`, `GET /workspaces/{id}/summary/` |
| Documents | `POST /documents/`, `PUT /documents/{id}/`, `GET /documents/`, `GET /documents/{id}/versions/`, `GET /documents/{id}/stats/`, `POST /documents/{id}/tags/` |
| Comments | `POST /comments/`, `GET /comments/?document={id}` |
| Tags | `POST /tags/` |
| Audit logs | `GET /audit-logs/?actor={id}&from={datetime}&to={datetime}` |

These are the 17 required method/path operations; the collection includes a second user registration request as setup data so it can also exercise the member invitation. The ModelViewSets expose their standard CRUD methods in addition to those required operations. Workspace members can be added using `{"user_id":"<uuid>","role":"editor"}`; duplicates return HTTP 409. Document search accepts `search`, `status`, `workspace`, `tag`, `from`, and `to` query parameters. ISO-8601 timestamps are expected for `from` and `to`.

Workspace roles are `admin`, `editor`, and `viewer`. Owners are automatically added as admins in the same transaction as workspace creation. Each document save creates a numbered content snapshot and audit record transactionally. The request logging middleware prints the method, path, status, and elapsed milliseconds.

## Tests

Run the API integration suite against the running Compose PostgreSQL database:

```bash
docker compose exec api python manage.py test
```

To run locally without a PostgreSQL service, use the test-only SQLite switch:

```bash
DJANGO_TEST_SQLITE=1 python manage.py test
```

## Postman

Import `CollabDocs.postman_collection.json` from the repository root. Set the collection variables if needed; the sample sequence registers users and captures generated IDs for subsequent requests.
