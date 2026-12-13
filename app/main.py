import os
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import db_session, init_db
from app.routers import auth, crm, finance, intelligence, operations, sales
from app.routers.operations import seed_synthetic_demo_for_org
from app.security import hash_password, new_id, now_iso

settings = get_settings()

app = FastAPI(
    title=settings.APP_NAME,
    description=settings.APP_TAGLINE,
    version="1.0.0-phase1",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _ensure_demo_account() -> None:
    demo_email = "demo@nexoraone.ai"
    with db_session() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (demo_email,)).fetchone()
        if existing:
            return
        org_id = new_id()
        user_id = new_id()
        ts = now_iso()
        conn.execute(
            """
            INSERT INTO organisations (
                id, name, experience_mode, industry_type, base_currency, tax_regime,
                plan_tier, onboarding_completed, created_at, updated_at
            ) VALUES (?, 'NEXORA Demo Enterprise', 'growth', 'retail', 'INR', 'GST', 'growth', 1, ?, ?)
            """,
            (org_id, ts, ts),
        )
        conn.execute(
            """
            INSERT INTO users (id, org_id, email, full_name, role, password_hash, created_at, updated_at)
            VALUES (?, ?, ?, 'Demo Executive', 'owner', ?, ?, ?)
            """,
            (user_id, org_id, demo_email, hash_password("Nexora@2026"), ts, ts),
        )
        seed_synthetic_demo_for_org(conn, org_id, user_id)


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    _ensure_demo_account()


@app.get(f"{settings.API_PREFIX}/health")
def health() -> dict:
    return {"status": "ok", "app": settings.APP_NAME, "phase": "1-mvp"}


app.include_router(auth.router, prefix=settings.API_PREFIX)
app.include_router(crm.router, prefix=settings.API_PREFIX)
app.include_router(sales.router, prefix=settings.API_PREFIX)
app.include_router(finance.router, prefix=settings.API_PREFIX)
app.include_router(operations.router, prefix=settings.API_PREFIX)
app.include_router(intelligence.router, prefix=settings.API_PREFIX)

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def serve_index():
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))
