from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.database import db_session
from app.security import (
    create_access_token,
    get_current_user,
    hash_password,
    log_audit,
    new_id,
    now_iso,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["Auth & Onboarding"])


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=6)
    full_name: str = Field(..., min_length=2)
    org_name: str = Field(..., min_length=2)
    experience_mode: str = Field(default="starter")
    industry_type: str = Field(default="retail")
    base_currency: str = Field(default="INR")
    tax_regime: str = Field(default="GST")


class LoginRequest(BaseModel):
    email: str
    password: str


class OnboardingUpdate(BaseModel):
    org_name: Optional[str] = None
    experience_mode: str
    industry_type: str
    base_currency: str = "INR"
    tax_regime: str = "GST"
    gstin: str = ""


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(req: RegisterRequest) -> Dict[str, Any]:
    email_clean = req.email.strip().lower()
    if req.experience_mode not in {"starter", "growth", "enterprise"}:
        raise HTTPException(status_code=400, detail="experience_mode must be starter, growth, or enterprise")

    with db_session() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_clean,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Email is already registered")

        org_id = new_id()
        user_id = new_id()
        ts = now_iso()

        conn.execute(
            """
            INSERT INTO organisations (
                id, name, experience_mode, industry_type, base_currency, tax_regime,
                plan_tier, onboarding_completed, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                org_id,
                req.org_name.strip(),
                req.experience_mode,
                req.industry_type,
                req.base_currency.upper(),
                req.tax_regime.upper(),
                req.experience_mode,
                ts,
                ts,
            ),
        )
        conn.execute(
            """
            INSERT INTO users (id, org_id, email, full_name, role, password_hash, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'owner', ?, ?, ?)
            """,
            (user_id, org_id, email_clean, req.full_name.strip(), hash_password(req.password), ts, ts),
        )
        log_audit(conn, org_id, user_id, "register", "organisation", org_id, {"experience_mode": req.experience_mode})

    token = create_access_token({"sub": user_id, "org_id": org_id, "role": "owner"})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user_id,
            "org_id": org_id,
            "email": email_clean,
            "full_name": req.full_name.strip(),
            "role": "owner",
            "org_name": req.org_name.strip(),
            "experience_mode": req.experience_mode,
            "industry_type": req.industry_type,
            "base_currency": req.base_currency.upper(),
            "tax_regime": req.tax_regime.upper(),
        },
    }


@router.post("/login")
def login(req: LoginRequest) -> Dict[str, Any]:
    email_clean = req.email.strip().lower()
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT u.*, o.name AS org_name, o.experience_mode, o.industry_type,
                   o.base_currency, o.tax_regime, o.gstin, o.plan_tier, o.onboarding_completed
            FROM users u
            JOIN organisations o ON o.id = u.org_id
            WHERE u.email = ? AND u.record_status = 'active'
            """,
            (email_clean,),
        ).fetchone()
        if not row or not verify_password(req.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")

        log_audit(conn, row["org_id"], row["id"], "login", "user", row["id"])

    token = create_access_token({"sub": row["id"], "org_id": row["org_id"], "role": row["role"]})
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": row["id"],
            "org_id": row["org_id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "role": row["role"],
            "org_name": row["org_name"],
            "experience_mode": row["experience_mode"],
            "industry_type": row["industry_type"],
            "base_currency": row["base_currency"],
            "tax_regime": row["tax_regime"],
            "gstin": row["gstin"],
            "plan_tier": row["plan_tier"],
        },
    }


@router.get("/me")
def me(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    return user


@router.post("/onboarding")
def update_onboarding(req: OnboardingUpdate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    if req.experience_mode not in {"starter", "growth", "enterprise"}:
        raise HTTPException(status_code=400, detail="Invalid experience_mode")
    with db_session() as conn:
        conn.execute(
            """
            UPDATE organisations
            SET name = COALESCE(?, name),
                experience_mode = ?,
                industry_type = ?,
                base_currency = ?,
                tax_regime = ?,
                gstin = ?,
                onboarding_completed = 1,
                updated_at = ?
            WHERE id = ?
            """,
            (
                req.org_name.strip() if req.org_name else None,
                req.experience_mode,
                req.industry_type,
                req.base_currency.upper(),
                req.tax_regime.upper(),
                req.gstin.strip().upper(),
                now_iso(),
                user["org_id"],
            ),
        )
        log_audit(conn, user["org_id"], user["id"], "update_onboarding", "organisation", user["org_id"])
        updated = conn.execute("SELECT * FROM organisations WHERE id = ?", (user["org_id"],)).fetchone()
    return dict(updated)


@router.get("/audit-logs")
def get_audit_logs(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT a.id, a.action, a.entity_type, a.entity_id, a.details_json, a.created_at, u.email AS user_email
            FROM audit_logs a
            LEFT JOIN users u ON u.id = a.user_id
            WHERE a.org_id = ?
            ORDER BY a.created_at DESC
            LIMIT 50
            """,
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]
