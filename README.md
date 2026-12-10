# PaySplit API

FastAPI project starter for PaySplit.

## Setup

```bash
cd paysplit-api
source .venv/bin/activate
cp .env.example .env
```

## Run Development Server

```bash
uvicorn app.main:app --reload
```

API docs will be available at:
- Swagger UI: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`

## Run Tests

```bash
pytest
```
