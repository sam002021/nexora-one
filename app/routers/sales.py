from datetime import date, timedelta
from typing import Any, Dict, List
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.database import db_session
from app.security import get_current_user, log_audit, new_id, now_iso

router = APIRouter(prefix="/sales", tags=["Products & Sales Orders"])


class ProductCreate(BaseModel):
    sku: str = ""
    name: str = Field(..., min_length=1)
    item_type: str = "product"
    unit_price: float = Field(..., ge=0)
    cost_price: float = Field(default=0.0, ge=0)
    tax_rate: float = Field(default=18.0, ge=0, le=100)
    stock_qty: float = Field(default=0.0, ge=0)
    reorder_point: float = Field(default=5.0, ge=0)


class OrderLineIn(BaseModel):
    product_id: str
    quantity: float = Field(..., gt=0)


class OrderCreate(BaseModel):
    customer_id: str
    items: List[OrderLineIn] = Field(..., min_length=1)
    notes: str = ""
    auto_create_invoice: bool = True
    is_interstate_gst: bool = False


@router.get("/products")
def list_products(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM products_services WHERE org_id = ? AND record_status = 'active' ORDER BY name ASC",
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/products", status_code=status.HTTP_201_CREATED)
def create_product(req: ProductCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    pid = new_id()
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO products_services (
                id, org_id, sku, name, item_type, unit_price, cost_price, tax_rate,
                stock_qty, reorder_point, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, user["org_id"], req.sku.strip(), req.name.strip(), req.item_type,
             req.unit_price, req.cost_price, req.tax_rate, req.stock_qty, req.reorder_point, ts, ts),
        )
        row = conn.execute("SELECT * FROM products_services WHERE id = ?", (pid,)).fetchone()
    return dict(row)


@router.delete("/products/{product_id}")
def delete_product(product_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, str]:
    with db_session() as conn:
        res = conn.execute(
            "UPDATE products_services SET record_status = 'deleted', updated_at = ? WHERE id = ? AND org_id = ?",
            (now_iso(), product_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Product not found")
    return {"status": "deleted"}


@router.get("/orders")
def list_orders(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT o.*, c.name AS customer_name
            FROM orders o
            JOIN customers c ON c.id = o.customer_id
            WHERE o.org_id = ? AND o.record_status = 'active'
            ORDER BY o.created_at DESC
            """,
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/orders", status_code=status.HTTP_201_CREATED)
def create_order(req: OrderCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    org_id = user["org_id"]
    with db_session() as conn:
        cust = conn.execute(
            "SELECT id FROM customers WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (req.customer_id, org_id),
        ).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail="Customer not found")

        subtotal = 0.0
        tax_total = 0.0
        resolved_lines = []
        for line in req.items:
            prod = conn.execute(
                "SELECT * FROM products_services WHERE id = ? AND org_id = ? AND record_status = 'active'",
                (line.product_id, org_id),
            ).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail=f"Product {line.product_id} not found")
            line_sub = round(float(prod["unit_price"]) * line.quantity, 2)
            line_tax = round(line_sub * (float(prod["tax_rate"]) / 100.0), 2)
            subtotal += line_sub
            tax_total += line_tax
            resolved_lines.append((prod, line.quantity, line_sub))

            if prod["item_type"] == "product":
                new_qty = max(0.0, float(prod["stock_qty"]) - line.quantity)
                conn.execute(
                    "UPDATE products_services SET stock_qty = ?, updated_at = ? WHERE id = ?",
                    (new_qty, now_iso(), prod["id"]),
                )

        subtotal = round(subtotal, 2)
        tax_total = round(tax_total, 2)
        total_amount = round(subtotal + tax_total, 2)

        count_row = conn.execute("SELECT COUNT(*) AS c FROM orders WHERE org_id = ?", (org_id,)).fetchone()
        order_number = f"ORD-{1001 + int(count_row['c'])}"
        order_id = new_id()
        ts = now_iso()
        today_str = date.today().isoformat()

        conn.execute(
            """
            INSERT INTO orders (
                id, org_id, order_number, customer_id, status, subtotal, tax_amount,
                total_amount, notes, order_date, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, ?)
            """,
            (order_id, org_id, order_number, req.customer_id, subtotal, tax_total,
             total_amount, req.notes.strip(), today_str, ts, ts),
        )

        for prod, qty, line_sub in resolved_lines:
            conn.execute(
                """
                INSERT INTO order_items (id, org_id, order_id, product_id, product_name, quantity, unit_price, tax_rate, line_total)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (new_id(), org_id, order_id, prod["id"], prod["name"], qty, prod["unit_price"], prod["tax_rate"], line_sub),
            )

        invoice_id = None
        if req.auto_create_invoice:
            inv_count = conn.execute("SELECT COUNT(*) AS c FROM invoices WHERE org_id = ?", (org_id,)).fetchone()
            inv_num = f"INV-{2001 + int(inv_count['c'])}"
            invoice_id = new_id()
            igst = tax_total if req.is_interstate_gst else 0.0
            cgst = 0.0 if req.is_interstate_gst else round(tax_total / 2.0, 2)
            sgst = 0.0 if req.is_interstate_gst else round(tax_total - cgst, 2)
            due_str = (date.today() + timedelta(days=14)).isoformat()
            conn.execute(
                """
                INSERT INTO invoices (
                    id, org_id, invoice_number, customer_id, order_id, subtotal,
                    cgst_amount, sgst_amount, igst_amount, tax_amount, total_amount,
                    paid_amount, status, issue_date, due_date, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 'unpaid', ?, ?, ?, ?)
                """,
                (invoice_id, org_id, inv_num, req.customer_id, order_id, subtotal,
                 cgst, sgst, igst, tax_total, total_amount, today_str, due_str, ts, ts),
            )

        log_audit(conn, org_id, user["id"], "create_order", "order", order_id, {"total": total_amount})
        order_row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return {"order": dict(order_row), "invoice_id": invoice_id}
