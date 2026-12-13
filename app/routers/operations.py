import io
from datetime import date, timedelta
from typing import Any, Dict, List
import pandas as pd
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from app.database import db_session
from app.security import get_current_user, log_audit, new_id, now_iso

router = APIRouter(prefix="/operations", tags=["Tasks, CSV Import & Demo Data"])


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    priority: str = "medium"
    due_date: str = ""


class TaskStatusUpdate(BaseModel):
    status: str


@router.get("/tasks")
def list_tasks(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE org_id = ? AND record_status = 'active' ORDER BY created_at DESC",
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/tasks", status_code=status.HTTP_201_CREATED)
def create_task(req: TaskCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    tid = new_id()
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO tasks (id, org_id, title, description, priority, status, due_date, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?)
            """,
            (tid, user["org_id"], req.title.strip(), req.description.strip(), req.priority, req.due_date, ts, ts),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
    return dict(row)


@router.patch("/tasks/{task_id}")
def update_task_status(
    task_id: str, req: TaskStatusUpdate, user: Dict[str, Any] = Depends(get_current_user)
) -> Dict[str, Any]:
    if req.status not in {"open", "in_progress", "done"}:
        raise HTTPException(status_code=400, detail="Status must be open, in_progress, or done")
    with db_session() as conn:
        res = conn.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (req.status, now_iso(), task_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Task not found")
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row)


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, str]:
    with db_session() as conn:
        res = conn.execute(
            "UPDATE tasks SET record_status = 'deleted', updated_at = ? WHERE id = ? AND org_id = ?",
            (now_iso(), task_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Task not found")
    return {"status": "deleted"}


@router.post("/import-csv")
async def import_csv(
    entity_type: str = Form(...),
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    if entity_type not in {"customers", "products", "expenses"}:
        raise HTTPException(status_code=400, detail="entity_type must be customers, products, or expenses")

    content = await file.read()
    try:
        df = pd.read_csv(io.BytesIO(content))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse CSV: {str(exc)}") from exc

    df.columns = [str(c).strip().lower() for c in df.columns]
    ts = now_iso()
    org_id = user["org_id"]
    inserted = 0

    with db_session() as conn:
        if entity_type == "customers":
            if "name" not in df.columns:
                raise HTTPException(status_code=400, detail="Customers CSV requires a 'name' column")
            for _, r in df.iterrows():
                name = str(r.get("name", "")).strip()
                if not name or name.lower() == "nan":
                    continue
                conn.execute(
                    """
                    INSERT INTO customers (id, org_id, name, email, phone, company, segment, data_provenance, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'csv_import', ?, ?)
                    """,
                    (
                        new_id(), org_id, name,
                        str(r.get("email", "") if pd.notna(r.get("email")) else ""),
                        str(r.get("phone", "") if pd.notna(r.get("phone")) else ""),
                        str(r.get("company", "") if pd.notna(r.get("company")) else ""),
                        str(r.get("segment", "standard") if pd.notna(r.get("segment")) else "standard"),
                        ts, ts,
                    ),
                )
                inserted += 1

        elif entity_type == "products":
            if "name" not in df.columns or "unit_price" not in df.columns:
                raise HTTPException(status_code=400, detail="Products CSV requires 'name' and 'unit_price' columns")
            for _, r in df.iterrows():
                name = str(r.get("name", "")).strip()
                if not name or name.lower() == "nan":
                    continue
                conn.execute(
                    """
                    INSERT INTO products_services (
                        id, org_id, sku, name, item_type, unit_price, cost_price, tax_rate,
                        stock_qty, reorder_point, data_provenance, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'csv_import', ?, ?)
                    """,
                    (
                        new_id(), org_id,
                        str(r.get("sku", "") if pd.notna(r.get("sku")) else ""),
                        name,
                        str(r.get("item_type", "product") if pd.notna(r.get("item_type")) else "product"),
                        float(r.get("unit_price", 0) or 0),
                        float(r.get("cost_price", 0) or 0),
                        float(r.get("tax_rate", 18) if pd.notna(r.get("tax_rate")) else 18.0),
                        float(r.get("stock_qty", 0) or 0),
                        float(r.get("reorder_point", 5) if pd.notna(r.get("reorder_point")) else 5.0),
                        ts, ts,
                    ),
                )
                inserted += 1

        elif entity_type == "expenses":
            if "category" not in df.columns or "amount" not in df.columns:
                raise HTTPException(status_code=400, detail="Expenses CSV requires 'category' and 'amount' columns")
            for _, r in df.iterrows():
                cat = str(r.get("category", "")).strip()
                if not cat or cat.lower() == "nan":
                    continue
                conn.execute(
                    """
                    INSERT INTO expenses (id, org_id, category, vendor, description, amount, incurred_at, data_provenance, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'csv_import', ?, ?)
                    """,
                    (
                        new_id(), org_id, cat,
                        str(r.get("vendor", "") if pd.notna(r.get("vendor")) else ""),
                        str(r.get("description", "") if pd.notna(r.get("description")) else ""),
                        float(r.get("amount", 0) or 0),
                        str(r.get("incurred_at", date.today().isoformat()) if pd.notna(r.get("incurred_at")) else date.today().isoformat()),
                        ts, ts,
                    ),
                )
                inserted += 1

        log_audit(conn, org_id, user["id"], "import_csv", entity_type, "", {"rows_inserted": inserted})
    return {"status": "imported", "entity_type": entity_type, "rows_inserted": inserted}


def seed_synthetic_demo_for_org(conn, org_id: str, user_id: str) -> Dict[str, Any]:
    existing = conn.execute(
        "SELECT COUNT(*) AS c FROM customers WHERE org_id = ? AND record_status = 'active'", (org_id,)
    ).fetchone()["c"]
    if existing > 0:
        return {"status": "skipped", "message": "Organisation already has active records."}

    ts = now_iso()
    today = date.today()
    c1, c2, c3 = new_id(), new_id(), new_id()
    customers = [
        (c1, "Brahmaputra Retail Mart", "accounts@brahmaputramart.in", "+91-9864011223", "Brahmaputra Retail", "enterprise"),
        (c2, "Kamrup Logistics Hub", "ops@kamruplogistics.in", "+91-9864099887", "Kamrup Logistics", "growth"),
        (c3, "Dispur Boutique Studio", "hello@dispurstudio.in", "+91-9435012345", "Dispur Studio", "starter"),
    ]
    for cid, name, email, phone, comp, seg in customers:
        conn.execute(
            """
            INSERT INTO customers (id, org_id, name, email, phone, company, segment, data_provenance, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'synthetic_demo', ?, ?)
            """,
            (cid, org_id, name, email, phone, comp, seg, ts, ts),
        )

    p1, p2, p3 = new_id(), new_id(), new_id()
    products = [
        (p1, "NX-POS-01", "Smart POS Terminal", "product", 18500.0, 12000.0, 18.0, 14.0, 5.0),
        (p2, "NX-BAR-02", "Thermal Barcode Printer", "product", 6400.0, 4100.0, 18.0, 3.0, 6.0),
        (p3, "NX-CON-01", "Annual Analytics Setup", "service", 25000.0, 6000.0, 18.0, 0.0, 0.0),
    ]
    for pid, sku, name, itype, price, cost, tax, qty, rop in products:
        conn.execute(
            """
            INSERT INTO products_services (id, org_id, sku, name, item_type, unit_price, cost_price, tax_rate, stock_qty, reorder_point, data_provenance, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'synthetic_demo', ?, ?)
            """,
            (pid, org_id, sku, name, itype, price, cost, tax, qty, rop, ts, ts),
        )

    o1, o2 = new_id(), new_id()
    conn.execute(
        """
        INSERT INTO orders (id, org_id, order_number, customer_id, status, subtotal, tax_amount, total_amount, order_date, created_at, updated_at)
        VALUES (?, ?, 'ORD-1001', ?, 'confirmed', 62000.0, 11160.0, 73160.0, ?, ?, ?)
        """,
        (o1, org_id, c1, (today - timedelta(days=20)).isoformat(), ts, ts),
    )
    conn.execute(
        "INSERT INTO order_items (id, org_id, order_id, product_id, product_name, quantity, unit_price, tax_rate, line_total) VALUES (?, ?, ?, ?, 'Smart POS Terminal', 2, 18500.0, 18.0, 37000.0)",
        (new_id(), org_id, o1, p1),
    )
    conn.execute(
        "INSERT INTO order_items (id, org_id, order_id, product_id, product_name, quantity, unit_price, tax_rate, line_total) VALUES (?, ?, ?, ?, 'Annual Analytics Setup', 1, 25000.0, 18.0, 25000.0)",
        (new_id(), org_id, o1, p3),
    )

    conn.execute(
        """
        INSERT INTO orders (id, org_id, order_number, customer_id, status, subtotal, tax_amount, total_amount, order_date, created_at, updated_at)
        VALUES (?, ?, 'ORD-1002', ?, 'confirmed', 19200.0, 3456.0, 22656.0, ?, ?, ?)
        """,
        (o2, org_id, c2, (today - timedelta(days=5)).isoformat(), ts, ts),
    )
    conn.execute(
        "INSERT INTO order_items (id, org_id, order_id, product_id, product_name, quantity, unit_price, tax_rate, line_total) VALUES (?, ?, ?, ?, 'Thermal Barcode Printer', 3, 6400.0, 18.0, 19200.0)",
        (new_id(), org_id, o2, p2),
    )

    inv1, inv2 = new_id(), new_id()
    conn.execute(
        """
        INSERT INTO invoices (id, org_id, invoice_number, customer_id, order_id, subtotal, cgst_amount, sgst_amount, igst_amount, tax_amount, total_amount, paid_amount, status, issue_date, due_date, created_at, updated_at)
        VALUES (?, ?, 'INV-2001', ?, ?, 62000.0, 5580.0, 5580.0, 0.0, 11160.0, 73160.0, 73160.0, 'paid', ?, ?, ?, ?)
        """,
        (inv1, org_id, c1, o1, (today - timedelta(days=20)).isoformat(), (today - timedelta(days=6)).isoformat(), ts, ts),
    )
    conn.execute(
        """
        INSERT INTO invoices (id, org_id, invoice_number, customer_id, order_id, subtotal, cgst_amount, sgst_amount, igst_amount, tax_amount, total_amount, paid_amount, status, issue_date, due_date, created_at, updated_at)
        VALUES (?, ?, 'INV-2002', ?, ?, 19200.0, 1728.0, 1728.0, 0.0, 3456.0, 22656.0, 0.0, 'unpaid', ?, ?, ?, ?)
        """,
        (inv2, org_id, c2, o2, (today - timedelta(days=18)).isoformat(), (today - timedelta(days=3)).isoformat(), ts, ts),
    )

    conn.execute(
        "INSERT INTO leads (id, org_id, name, company, source, stage, estimated_value, created_at, updated_at) VALUES (?, ?, 'Northeast Agro Foods', 'NE Agro', 'referral', 'proposal', 45000.0, ?, ?)",
        (new_id(), org_id, ts, ts),
    )
    conn.execute(
        "INSERT INTO expenses (id, org_id, category, vendor, description, amount, incurred_at, data_provenance, created_at, updated_at) VALUES (?, ?, 'Cloud & Hosting', 'Render Cloud', 'Production hosting', 4500.0, ?, 'synthetic_demo', ?, ?)",
        (new_id(), org_id, today.isoformat(), ts, ts),
    )
    conn.execute(
        "INSERT INTO expenses (id, org_id, category, vendor, description, amount, incurred_at, data_provenance, created_at, updated_at) VALUES (?, ?, 'Logistics', 'Assam Freight', 'Hardware delivery', 8200.0, ?, 'synthetic_demo', ?, ?)",
        (new_id(), org_id, today.isoformat(), ts, ts),
    )
    conn.execute(
        "INSERT INTO tasks (id, org_id, title, description, priority, status, due_date, created_at, updated_at) VALUES (?, ?, 'Follow up on overdue INV-2002', 'Contact Kamrup Logistics accounts team', 'high', 'open', ?, ?, ?)",
        (new_id(), org_id, today.isoformat(), ts, ts),
    )
    conn.execute(
        "INSERT INTO tasks (id, org_id, title, description, priority, status, due_date, created_at, updated_at) VALUES (?, ?, 'Reorder Thermal Barcode Printers', 'Stock below reorder point (3 left vs 6 min)', 'high', 'open', ?, ?, ?)",
        (new_id(), org_id, (today + timedelta(days=2)).isoformat(), ts, ts),
    )
    log_audit(conn, org_id, user_id, "load_demo_data", "organisation", org_id)
    return {"status": "loaded", "message": "Synthetic demonstration data loaded successfully."}


@router.post("/load-demo-data")
def load_demo_data(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Loads clearly-labelled synthetic demonstration data for the current organisation."""
    with db_session() as conn:
        return seed_synthetic_demo_for_org(conn, user["org_id"], user["id"])
