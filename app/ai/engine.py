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
2. Answer the exact question asked first—do not dump unrelated metrics.
3. Keep formatting clean and executive: concise headline, bulleted findings with exact numbers, and 2 concrete next actions."""


def _select_tools(question: str) -> List[str]:
    q = question.lower()
    selected = ["get_business_kpis"]
    if any(w in q for w in ["margin", "profit", "product", "revenue", "sales", "expense", "cost", "top"]):
        selected.append("analyze_revenue_and_margins")
    if any(w in q for w in ["cash", "invoice", "receivable", "overdue", "payment", "collect", "money"]):
        selected.append("get_receivables_and_cashflow")
    if any(w in q for w in ["customer", "client", "lead", "pipeline", "churn", "retention"]):
        selected.append("get_customer_health")
    if any(w in q for w in ["stock", "inventory", "reorder", "sku"]):
        selected.append("get_inventory_status")
    if any(w in q for w in ["task", "work", "overload", "delay", "backlog", "priority", "operations", "today"]):
        selected.append("get_operational_workload")

    if len(selected) == 1:
        selected.extend(["analyze_revenue_and_margins", "get_receivables_and_cashflow", "get_inventory_status", "get_operational_workload"])
    return list(dict.fromkeys(selected))


def _build_deterministic_summary(question: str, evidence: Dict[str, Any]) -> str:
    q = question.lower()
    kpis = evidence.get("get_business_kpis", {})
    curr = kpis.get("currency", "INR")
    lines: List[str] = []

    is_stock = any(w in q for w in ["stock", "inventory", "reorder", "sku"])
    is_tasks = any(w in q for w in ["task", "priorit", "operational", "workload", "today", "backlog"])
    is_cash = any(w in q for w in ["cash", "invoice", "receivable", "overdue", "payment", "collect"])
    is_margin = any(w in q for w in ["margin", "profit", "product", "revenue", "expense", "cost"])
    is_cust = any(w in q for w in ["customer", "client", "lead", "pipeline", "churn"])

    # 1. Stock / Inventory specific answer
    if is_stock and "get_inventory_status" in evidence:
        inv = evidence["get_inventory_status"]
        low = inv.get("low_stock_alerts", [])
        lines.append("### Inventory & Stockout Risk")
        lines.append(
            f"- **Active Product SKUs:** {inv.get('total_product_skus', 0)} | "
            f"**Stock Cost Value:** {curr} {inv.get('inventory_cost_value', 0):,.2f} | "
            f"**Retail Value:** {curr} {inv.get('inventory_retail_value', 0):,.2f}"
        )
        if low:
            lines.append("- **Items Requiring Immediate Reorder:**")
            for item in low:
                gap = max(1, int(item["reorder_point"] * 2 - item["stock_qty"]))
                lines.append(
                    f"  - **{item['name']}** (`{item['sku'] or 'No SKU'}`): **{item['stock_qty']}** left "
                    f"(reorder point: {item['reorder_point']}) — suggest ordering **+{gap} units**."
                )
        else:
            lines.append("- All tracked products are currently above their reorder points.")
        return "\n".join(lines)

    # 2. Operational Tasks & Priorities specific answer
    if is_tasks and "get_operational_workload" in evidence:
        ops = evidence["get_operational_workload"]
        tasks = ops.get("priority_tasks", [])
        lines.append("### Top Operational Priorities Today")
        lines.append(
            f"- **Open Tasks:** {ops.get('open_tasks_count', 0)} | "
            f"**Overdue Tasks:** {ops.get('overdue_tasks_count', 0)} | "
            f"**Low-Stock Alerts:** {kpis.get('low_stock_items_count', 0)}"
        )
        if tasks:
            for t in tasks[:5]:
                due = t["due_date"] or "No due date"
                lines.append(f"- **[{t['priority'].upper()}]** {t['title']} *(Due: {due})*")
        else:
            lines.append("- No open tasks in queue.")
        if kpis.get("overdue_invoices_count", 0) > 0:
            lines.append(
                f"- **Finance Follow-Up:** {kpis['overdue_invoices_count']} overdue invoice(s) totaling "
                f"**{curr} {kpis['overdue_amount']:,.2f}**."
            )
        return "\n".join(lines)

    # 3. Receivables & Cashflow specific answer
    if is_cash and "get_receivables_and_cashflow" in evidence:
        recv = evidence["get_receivables_and_cashflow"]
        unpaid = recv.get("unpaid_invoices", [])
        lines.append("### Cash Flow & Receivables Status")
        lines.append(
            f"- **Cash Collected:** {curr} {kpis.get('total_collected', 0):,.2f} of {curr} {kpis.get('total_invoiced', 0):,.2f} invoiced"
        )
        lines.append(
            f"- **Outstanding Receivables:** {curr} {kpis.get('receivables', 0):,.2f} "
            f"({kpis.get('overdue_invoices_count', 0)} overdue)"
        )
        if unpaid:
            for inv in unpaid[:5]:
                tag = "OVERDUE" if inv["is_overdue"] else "Due"
                lines.append(
                    f"- **{inv['invoice_number']}** ({inv['customer_name']}): **{curr} {inv['balance_due']:,.2f}** ({tag}: {inv['due_date']})"
                )
        else:
            lines.append("- All issued invoices are fully settled.")
        return "\n".join(lines)

    # 4. Revenue, Products & Margins specific answer
    if is_margin and "analyze_revenue_and_margins" in evidence:
        rev = evidence["analyze_revenue_and_margins"]
        prods = rev.get("top_products_by_revenue", [])
        exps = rev.get("top_expense_categories", [])
        lines.append("### Revenue, Margin & Cost Breakdown")
        lines.append(
            f"- **Invoiced Revenue:** {curr} {kpis.get('total_invoiced', 0):,.2f} | "
            f"**Expenses:** {curr} {kpis.get('total_expenses', 0):,.2f} | "
            f"**Net Profit:** {curr} {kpis.get('net_profit', 0):,.2f} (**{kpis.get('profit_margin_pct', 0)}%**)"
        )
        if prods:
            lines.append("- **Top Products / Services:**")
            for p in prods:
                lines.append(
                    f"  - **{p['product_name']}**: {curr} {p['revenue']:,.2f} revenue "
                    f"({p['units_sold']} units, **{p['margin_pct']}%** gross margin)"
                )
        if exps:
            lines.append("- **Top Expense Categories:**")
            for e in exps:
                lines.append(f"  - **{e['category']}**: {curr} {e['amount']:,.2f}")
        return "\n".join(lines)

    # 5. Customer & Pipeline specific answer
    if is_cust and "get_customer_health" in evidence:
        ch = evidence["get_customer_health"]
        lines.append("### Customer & Pipeline Intelligence")
        lines.append(
            f"- **Active Customers:** {kpis.get('customer_count', 0)} | "
            f"**Open Leads:** {kpis.get('open_leads_count', 0)} (**{curr} {kpis.get('pipeline_value', 0):,.2f}**)"
        )
        for c in ch.get("top_customers", [])[:5]:
            lines.append(f"- **{c['name']}** ({c['segment']}): {curr} {c['lifetime_billed']:,.2f} across {c['invoice_count']} invoice(s)")
        return "\n".join(lines)

    # 6. Executive Summary (default for broad questions)
    lines.append(f"### Executive Health Summary ({curr})")
    lines.append(
        f"- **Revenue & Cash:** {curr} {kpis.get('total_invoiced', 0):,.2f} invoiced | "
        f"{curr} {kpis.get('total_collected', 0):,.2f} collected | {curr} {kpis.get('receivables', 0):,.2f} receivable"
    )
    lines.append(
        f"- **Profitability:** {curr} {kpis.get('net_profit', 0):,.2f} net profit (**{kpis.get('profit_margin_pct', 0)}%** margin) after {curr} {kpis.get('total_expenses', 0):,.2f} expenses"
    )
    lines.append(
        f"- **Growth & Ops:** {kpis.get('open_leads_count', 0)} open leads ({curr} {kpis.get('pipeline_value', 0):,.2f}) | "
        f"{kpis.get('open_tasks_count', 0)} open tasks | {kpis.get('low_stock_items_count', 0)} low-stock alerts"
    )

    rev = evidence.get("analyze_revenue_and_margins", {})
    top_prods = rev.get("top_products_by_revenue", [])
    if top_prods:
        best = top_prods[0]
        lines.append(f"- **Top Driver:** {best['product_name']} ({curr} {best['revenue']:,.2f}, {best['margin_pct']}% gross margin)")

    inv = evidence.get("get_inventory_status", {})
    low_stock = inv.get("low_stock_alerts", [])
    if low_stock:
        names = ", ".join(f"{x['name']} ({x['stock_qty']} left)" for x in low_stock[:3])
        lines.append(f"- **Immediate Action:** Reorder {names}")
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
        answer_text = _build_deterministic_summary(question, evidence)
        used_provider = "nexora-analytics"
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
