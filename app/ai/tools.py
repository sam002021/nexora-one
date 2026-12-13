import sqlite3
from datetime import date
from typing import Any, Dict, List
import pandas as pd


def get_business_kpis(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    org = conn.execute(
        "SELECT name, experience_mode, industry_type, base_currency, tax_regime FROM organisations WHERE id = ?",
        (org_id,),
    ).fetchone()
    currency = org["base_currency"] if org else "INR"

    inv_row = conn.execute(
        """
        SELECT
            COALESCE(SUM(total_amount), 0) AS total_invoiced,
            COALESCE(SUM(paid_amount), 0) AS total_collected,
            COALESCE(SUM(CASE WHEN total_amount > paid_amount THEN total_amount - paid_amount ELSE 0 END), 0) AS receivables,
            COUNT(*) AS invoice_count
        FROM invoices
        WHERE org_id = ? AND record_status = 'active'
        """,
        (org_id,),
    ).fetchone()

    today_str = date.today().isoformat()
    overdue_row = conn.execute(
        """
        SELECT COUNT(*) AS overdue_count,
               COALESCE(SUM(total_amount - paid_amount), 0) AS overdue_amount
        FROM invoices
        WHERE org_id = ? AND record_status = 'active'
          AND total_amount > paid_amount AND due_date < ?
        """,
        (org_id, today_str),
    ).fetchone()

    exp_row = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total_expenses, COUNT(*) AS expense_count FROM expenses WHERE org_id = ? AND record_status = 'active'",
        (org_id,),
    ).fetchone()

    cust_count = conn.execute(
        "SELECT COUNT(*) AS c FROM customers WHERE org_id = ? AND record_status = 'active'", (org_id,)
    ).fetchone()["c"]

    lead_row = conn.execute(
        """
        SELECT COUNT(*) AS open_leads, COALESCE(SUM(estimated_value), 0) AS pipeline_value
        FROM leads WHERE org_id = ? AND record_status = 'active' AND stage NOT IN ('won', 'lost')
        """,
        (org_id,),
    ).fetchone()

    low_stock_count = conn.execute(
        """
        SELECT COUNT(*) AS c FROM products_services
        WHERE org_id = ? AND record_status = 'active' AND item_type = 'product' AND stock_qty <= reorder_point
        """,
        (org_id,),
    ).fetchone()["c"]

    open_tasks_count = conn.execute(
        "SELECT COUNT(*) AS c FROM tasks WHERE org_id = ? AND record_status = 'active' AND status != 'done'",
        (org_id,),
    ).fetchone()["c"]

    total_invoiced = round(float(inv_row["total_invoiced"]), 2)
    total_collected = round(float(inv_row["total_collected"]), 2)
    total_expenses = round(float(exp_row["total_expenses"]), 2)
    net_profit = round(total_invoiced - total_expenses, 2)
    profit_margin_pct = round((net_profit / total_invoiced * 100.0), 2) if total_invoiced > 0 else 0.0

    return {
        "currency": currency,
        "total_invoiced": total_invoiced,
        "total_collected": total_collected,
        "receivables": round(float(inv_row["receivables"]), 2),
        "overdue_invoices_count": int(overdue_row["overdue_count"]),
        "overdue_amount": round(float(overdue_row["overdue_amount"]), 2),
        "total_expenses": total_expenses,
        "net_profit": net_profit,
        "profit_margin_pct": profit_margin_pct,
        "invoice_count": int(inv_row["invoice_count"]),
        "expense_count": int(exp_row["expense_count"]),
        "customer_count": int(cust_count),
        "open_leads_count": int(lead_row["open_leads"]),
        "pipeline_value": round(float(lead_row["pipeline_value"]), 2),
        "low_stock_items_count": int(low_stock_count),
        "open_tasks_count": int(open_tasks_count),
    }


def analyze_revenue_and_margins(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    items_rows = conn.execute(
        """
        SELECT oi.product_name, oi.quantity, oi.line_total, ps.cost_price
        FROM order_items oi
        LEFT JOIN products_services ps ON ps.id = oi.product_id
        WHERE oi.org_id = ?
        """,
        (org_id,),
    ).fetchall()

    top_products: List[Dict[str, Any]] = []
    if items_rows:
        df = pd.DataFrame([dict(r) for r in items_rows])
        df["cost_price"] = df["cost_price"].fillna(0.0)
        df["estimated_cost"] = df["quantity"] * df["cost_price"]
        df["gross_margin"] = df["line_total"] - df["estimated_cost"]
        grouped = (
            df.groupby("product_name", as_index=False)[["quantity", "line_total", "gross_margin"]]
            .sum()
            .sort_values("line_total", ascending=False)
            .head(5)
        )
        for _, row in grouped.iterrows():
            rev = float(row["line_total"])
            gm = float(row["gross_margin"])
            top_products.append(
                {
                    "product_name": row["product_name"],
                    "units_sold": round(float(row["quantity"]), 2),
                    "revenue": round(rev, 2),
                    "gross_margin": round(gm, 2),
                    "margin_pct": round((gm / rev * 100.0), 2) if rev > 0 else 0.0,
                }
            )

    exp_rows = conn.execute(
        """
        SELECT category, COALESCE(SUM(amount), 0) AS total_amount
        FROM expenses
        WHERE org_id = ? AND record_status = 'active'
        GROUP BY category
        ORDER BY total_amount DESC
        LIMIT 5
        """,
        (org_id,),
    ).fetchall()
    expense_breakdown = [
        {"category": r["category"], "amount": round(float(r["total_amount"]), 2)} for r in exp_rows
    ]

    return {
        "top_products_by_revenue": top_products,
        "top_expense_categories": expense_breakdown,
    }


def get_receivables_and_cashflow(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    today_str = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT i.invoice_number, c.name AS customer_name, i.total_amount, i.paid_amount,
               (i.total_amount - i.paid_amount) AS balance_due, i.due_date, i.status
        FROM invoices i
        JOIN customers c ON c.id = i.customer_id
        WHERE i.org_id = ? AND i.record_status = 'active' AND i.total_amount > i.paid_amount
        ORDER BY i.due_date ASC
        LIMIT 10
        """,
        (org_id,),
    ).fetchall()

    unpaid_list = []
    for r in rows:
        item = dict(r)
        item["is_overdue"] = bool(item["due_date"] < today_str)
        item["balance_due"] = round(float(item["balance_due"]), 2)
        unpaid_list.append(item)

    return {
        "unpaid_invoices_count": len(unpaid_list),
        "unpaid_invoices": unpaid_list,
    }


def get_customer_health(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    top_custs = conn.execute(
        """
        SELECT c.name, c.segment, COALESCE(SUM(i.total_amount), 0) AS lifetime_billed,
               COUNT(i.id) AS invoice_count
        FROM customers c
        LEFT JOIN invoices i ON i.customer_id = c.id AND i.record_status = 'active'
        WHERE c.org_id = ? AND c.record_status = 'active'
        GROUP BY c.id, c.name, c.segment
        ORDER BY lifetime_billed DESC
        LIMIT 5
        """,
        (org_id,),
    ).fetchall()

    lead_stages = conn.execute(
        """
        SELECT stage, COUNT(*) AS count, COALESCE(SUM(estimated_value), 0) AS value
        FROM leads WHERE org_id = ? AND record_status = 'active'
        GROUP BY stage
        """,
        (org_id,),
    ).fetchall()

    return {
        "top_customers": [
            {
                "name": r["name"],
                "segment": r["segment"],
                "lifetime_billed": round(float(r["lifetime_billed"]), 2),
                "invoice_count": int(r["invoice_count"]),
            }
            for r in top_custs
        ],
        "lead_pipeline_by_stage": [
            {"stage": r["stage"], "count": int(r["count"]), "value": round(float(r["value"]), 2)}
            for r in lead_stages
        ],
    }


def get_inventory_status(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    low_stock = conn.execute(
        """
        SELECT sku, name, stock_qty, reorder_point, unit_price, cost_price
        FROM products_services
        WHERE org_id = ? AND record_status = 'active' AND item_type = 'product' AND stock_qty <= reorder_point
        ORDER BY stock_qty ASC
        LIMIT 10
        """,
        (org_id,),
    ).fetchall()

    val_row = conn.execute(
        """
        SELECT COUNT(*) AS sku_count,
               COALESCE(SUM(stock_qty * cost_price), 0) AS inventory_cost_value,
               COALESCE(SUM(stock_qty * unit_price), 0) AS inventory_retail_value
        FROM products_services
        WHERE org_id = ? AND record_status = 'active' AND item_type = 'product'
        """,
        (org_id,),
    ).fetchone()

    return {
        "total_product_skus": int(val_row["sku_count"]),
        "inventory_cost_value": round(float(val_row["inventory_cost_value"]), 2),
        "inventory_retail_value": round(float(val_row["inventory_retail_value"]), 2),
        "low_stock_alerts": [dict(r) for r in low_stock],
    }


def get_operational_workload(conn: sqlite3.Connection, org_id: str) -> Dict[str, Any]:
    today_str = date.today().isoformat()
    tasks = conn.execute(
        """
        SELECT title, priority, status, due_date
        FROM tasks
        WHERE org_id = ? AND record_status = 'active' AND status != 'done'
        ORDER BY CASE priority WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, due_date ASC
        LIMIT 10
        """,
        (org_id,),
    ).fetchall()
    overdue_tasks = sum(1 for t in tasks if t["due_date"] and t["due_date"] < today_str)
    return {
        "open_tasks_count": len(tasks),
        "overdue_tasks_count": overdue_tasks,
        "priority_tasks": [dict(t) for t in tasks],
    }
