import json
from typing import Any, Dict, List
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.ai.engine import ask_nexora_intelligence
from app.ai.provider import GeminiProvider
from app.ai.tools import (
    analyze_revenue_and_margins,
    get_business_kpis,
    get_inventory_status,
    get_receivables_and_cashflow,
)
from app.database import db_session
from app.security import get_current_user

router = APIRouter(prefix="/intelligence", tags=["Dashboard & NEXORA Intelligence"])


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2)


@router.get("/dashboard")
def get_dashboard(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    org_id = user["org_id"]
    with db_session() as conn:
        kpis = get_business_kpis(conn, org_id)
        rev = analyze_revenue_and_margins(conn, org_id)
        recv = get_receivables_and_cashflow(conn, org_id)
        inv = get_inventory_status(conn, org_id)
    return {
        "kpis": kpis,
        "revenue_analysis": rev,
        "receivables": recv,
        "inventory": inv,
        "ai_configured": GeminiProvider().is_configured(),
    }


@router.get("/suggested-questions")
def suggested_questions() -> List[str]:
    return [
        "Give me an executive health summary of my business right now.",
        "Which products generate the highest revenue and gross margins?",
        "Which invoices are overdue and how much cash is tied up in receivables?",
        "Which products are at risk of running out of stock?",
        "What are my top priorities and operational tasks today?",
    ]


@router.post("/ask")
def ask_ai(req: AskRequest, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        result = ask_nexora_intelligence(conn, user["org_id"], user["id"], req.question.strip())
    return result


@router.get("/history")
def get_history(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT id, question, answer, tools_used, provider, model, latency_ms, created_at
            FROM ai_conversations
            WHERE org_id = ?
            ORDER BY created_at DESC
            LIMIT 20
            """,
            (user["org_id"],),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["tools_used"] = json.loads(item["tools_used"])
        out.append(item)
    return out
