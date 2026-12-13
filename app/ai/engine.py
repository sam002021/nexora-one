import json
import sqlite3
import time
from typing import Any, Dict, List

from app.ai.provider import GeminiProvider
from app.ai.tools import (
    analyze_revenue_and_margins,
    get_business_kpis,
    get_customer_health,
    get_inventory_status,
    get_operational_workload,
    get_receivables_and_cashflow,
)
from app.security import new_id, now_iso


SYSTEM_PROMPT = """You are NEXORA INTELLIGENCE, the embedded AI Business Analyst inside NEXORA ONE.
Your job is to interpret verified business metrics retrieved from SQL and Python tools and give clear, actionable executive guidance.
STRICT RULES:
1. Use ONLY the verified numbers provided in the EVIDENCE JSON. Never invent, extrapolate, or guess unprovided numbers.
2. If data is empty or zero, state that clearly and recommend the exact next operational step (e.g., recording invoices, importing CSVs, or loading sample data).
3. Structure your answer concisely: key finding first, supporting numbers, risks/opportunities, and 2-3 concrete recommended actions.
4. Keep your tone sharp, practical, and tailored to business owners and managers."""


def _select_tools(question: str) -> List[str]:
    q = question.lower()
    selected = ["get_business_kpis"]
    if any(w in q for w in ["margin", "profit", "product", "revenue", "sales", "expense", "cost", "top"]):
        selected.append("analyze_revenue_and_margins")
    if any(w in q for w in ["cash", "invoice", "receivable", "overdue", "payment", "collect", "money"]):
        selected.append("get_receivables_and_cashflow")
    if any(w in q for w in ["customer", "client", "lead", "pipeline", "churn", "retention"]):
        selected.append("get_customer_health")
    if any(w in q for w in ["stock", "inventory", "reorder", "sku", "product"]):
        selected.append("get_inventory_status")
    if any(w in q for w in ["task", "work", "overload", "delay", "backlog", "priority", "operations"]):
        selected.append("get_operational_workload")

    # For broad executive questions, run the core suite
    if len(selected) == 1:
        selected.extend(["analyze_revenue_and_margins", "get_receivables_and_cashflow", "get_inventory_status"])
    return list(dict.fromkeys(selected))


def _build_deterministic_summary(question: str, evidence: Dict[str, Any], ai_note: str | None = None) -> str:
    kpis = evidence.get("get_business_kpis", {})
    curr = kpis.get("currency", "INR")
    lines = [
        f"**Verified Business Snapshot ({curr}):**",
        f"- **Total Invoiced:** {curr} {kpis.get('total_invoiced', 0):,.2f} | **Collected:** {curr} {kpis.get('total_collected', 0):,.2f}",
        f"- **Expenses:** {curr} {kpis.get('total_expenses', 0):,.2f} | **Net Profit:** {curr} {kpis.get('net_profit', 0):,.2f} ({kpis.get('profit_margin_pct', 0)}% margin)",
        f"- **Receivables:** {curr} {kpis.get('receivables', 0):,.2f} ({kpis.get('overdue_invoices_count', 0)} overdue, {curr} {kpis.get('overdue_amount', 0):,.2f})",
        f"- **Pipeline:** {kpis.get('open_leads_count', 0)} open leads worth {curr} {kpis.get('pipeline_value', 0):,.2f}",
        f"- **Operations:** {kpis.get('low_stock_items_count', 0)} low-stock items, {kpis.get('open_tasks_count', 0)} open tasks.",
    ]

    rev = evidence.get("analyze_revenue_and_margins", {})
    top_prods = rev.get("top_products_by_revenue", [])
    if top_prods:
        best = top_prods[0]
        lines.append(
            f"\n**Top Revenue Driver:** {best['product_name']} ({curr} {best['revenue']:,.2f}, {best['margin_pct']}% gross margin)."
        )

    inv = evidence.get("get_inventory_status", {})
    low_stock = inv.get("low_stock_alerts", [])
    if low_stock:
        names = ", ".join(f"{x['name']} ({x['stock_qty']} left)" for x in low_stock[:3])
        lines.append(f"\n**Stockout Risk:** Reorder attention needed for {names}.")

    if ai_note:
        lines.append(f"\n_Note: Showing verified SQL/Python metrics directly ({ai_note})._")
    return "\n".join(lines)


def ask_nexora_intelligence(
    conn: sqlite3.Connection,
    org_id: str,
    user_id: str,
    question: str,
) -> Dict[str, Any]:
    start = time.perf_counter()
    tools_to_run = _select_tools(question)
    tool_map = {
        "get_business_kpis": get_business_kpis,
        "analyze_revenue_and_margins": analyze_revenue_and_margins,
        "get_receivables_and_cashflow": get_receivables_and_cashflow,
        "get_customer_health": get_customer_health,
        "get_inventory_status": get_inventory_status,
        "get_operational_workload": get_operational_workload,
    }

    evidence: Dict[str, Any] = {}
    for t_name in tools_to_run:
        evidence[t_name] = tool_map[t_name](conn, org_id)

    provider = GeminiProvider()
    user_prompt = (
        f"Business Question: {question}\n\n"
        f"VERIFIED EVIDENCE JSON (calculated deterministically from database):\n"
        f"{json.dumps(evidence, indent=2)}"
    )

    ai_result = provider.generate(SYSTEM_PROMPT, user_prompt)
    if ai_result.get("text"):
        answer_text = ai_result["text"]
        used_provider = ai_result["provider"]
        used_model = ai_result["model"]
    else:
        answer_text = _build_deterministic_summary(question, evidence, ai_result.get("error"))
        used_provider = "nexora-deterministic"
        used_model = "sql-pandas-v1"

    latency_ms = int((time.perf_counter() - start) * 1000)
    conv_id = new_id()
    conn.execute(
        """
        INSERT INTO ai_conversations (
            id, org_id, user_id, question, answer, evidence_json, tools_used, provider, model, latency_ms, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            conv_id,
            org_id,
            user_id,
            question,
            answer_text,
            json.dumps(evidence),
            json.dumps(tools_to_run),
            used_provider,
            used_model,
            latency_ms,
            now_iso(),
        ),
    )

    return {
        "id": conv_id,
        "question": question,
        "answer": answer_text,
        "tools_used": tools_to_run,
        "evidence": evidence,
        "provider": used_provider,
        "model": used_model,
        "latency_ms": latency_ms,
    }
