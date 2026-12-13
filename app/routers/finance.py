from datetime import date, timedelta
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.database import db_session
from app.security import get_current_user, log_audit, new_id, now_iso

router = APIRouter(prefix="/finance", tags=["Finance & GST Billing"])


class InvoiceCreate(BaseModel):
    customer_id: str
    subtotal: float = Field(..., gt=0)
    tax_rate: float = Field(default=18.0, ge=0, le=100)
    is_interstate_gst: bool = False
    due_days: int = Field(default=14, ge=0, le=365)


class PaymentCreate(BaseModel):
    amount: float = Field(..., gt=0)
    method: str = "bank_transfer"
    reference: str = ""
    paid_at: Optional[str] = None


class ExpenseCreate(BaseModel):
    category: str = Field(..., min_length=1)
    vendor: str = ""
    description: str = ""
    amount: float = Field(..., gt=0)
    incurred_at: Optional[str] = None


@router.get("/invoices")
def list_invoices(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT i.*, c.name AS customer_name
            FROM invoices i
            JOIN customers c ON c.id = i.customer_id
            WHERE i.org_id = ? AND i.record_status = 'active'
            ORDER BY i.created_at DESC
            """,
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/invoices", status_code=status.HTTP_201_CREATED)
def create_invoice(req: InvoiceCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    org_id = user["org_id"]
    with db_session() as conn:
        cust = conn.execute(
            "SELECT id FROM customers WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (req.customer_id, org_id),
        ).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail="Customer not found")

        tax_amount = round(req.subtotal * (req.tax_rate / 100.0), 2)
        total_amount = round(req.subtotal + tax_amount, 2)
        igst = tax_amount if req.is_interstate_gst else 0.0
        cgst = 0.0 if req.is_interstate_gst else round(tax_amount / 2.0, 2)
        sgst = 0.0 if req.is_interstate_gst else round(tax_amount - cgst, 2)

        count_row = conn.execute("SELECT COUNT(*) AS c FROM invoices WHERE org_id = ?", (org_id,)).fetchone()
        inv_num = f"INV-{2001 + int(count_row['c'])}"
        inv_id = new_id()
        ts = now_iso()
        issue_str = date.today().isoformat()
        due_str = (date.today() + timedelta(days=req.due_days)).isoformat()

        conn.execute(
            """
            INSERT INTO invoices (
                id, org_id, invoice_number, customer_id, subtotal, cgst_amount, sgst_amount,
                igst_amount, tax_amount, total_amount, paid_amount, status, issue_date, due_date,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, 'unpaid', ?, ?, ?, ?)
            """,
            (inv_id, org_id, inv_num, req.customer_id, round(req.subtotal, 2), cgst, sgst,
             igst, tax_amount, total_amount, issue_str, due_str, ts, ts),
        )
        log_audit(conn, org_id, user["id"], "create", "invoice", inv_id, {"total": total_amount})
        row = conn.execute("SELECT * FROM invoices WHERE id = ?", (inv_id,)).fetchone()
    return dict(row)


@router.post("/invoices/{invoice_id}/payments", status_code=status.HTTP_201_CREATED)
def record_payment(
    invoice_id: str, req: PaymentCreate, user: Dict[str, Any] = Depends(get_current_user)
) -> Dict[str, Any]:
    org_id = user["org_id"]
    with db_session() as conn:
        inv = conn.execute(
            "SELECT * FROM invoices WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (invoice_id, org_id),
        ).fetchone()
        if not inv:
            raise HTTPException(status_code=404, detail="Invoice not found")

        remaining = round(float(inv["total_amount"]) - float(inv["paid_amount"]), 2)
        if req.amount > remaining + 0.01:
            raise HTTPException(status_code=400, detail=f"Payment exceeds remaining balance ({remaining})")

        pay_id = new_id()
        paid_date = req.paid_at or date.today().isoformat()
        ts = now_iso()
        conn.execute(
            """
            INSERT INTO payments (id, org_id, invoice_id, amount, method, reference, paid_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pay_id, org_id, invoice_id, round(req.amount, 2), req.method, req.reference.strip(), paid_date, ts),
        )

        new_paid = round(float(inv["paid_amount"]) + req.amount, 2)
        new_status = "paid" if new_paid >= float(inv["total_amount"]) - 0.01 else "partial"
        conn.execute(
            "UPDATE invoices SET paid_amount = ?, status = ?, updated_at = ? WHERE id = ?",
            (new_paid, new_status, ts, invoice_id),
        )
        log_audit(conn, org_id, user["id"], "record_payment", "invoice", invoice_id, {"amount": req.amount})
        updated = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    return {"payment_id": pay_id, "invoice": dict(updated)}


@router.get("/expenses")
def list_expenses(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM expenses WHERE org_id = ? AND record_status = 'active' ORDER BY incurred_at DESC, created_at DESC",
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/expenses", status_code=status.HTTP_201_CREATED)
def create_expense(req: ExpenseCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    eid = new_id()
    ts = now_iso()
    incurred = req.incurred_at or date.today().isoformat()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO expenses (id, org_id, category, vendor, description, amount, incurred_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (eid, user["org_id"], req.category.strip(), req.vendor.strip(),
             req.description.strip(), round(req.amount, 2), incurred, ts, ts),
        )
        log_audit(conn, user["org_id"], user["id"], "create", "expense", eid, {"amount": req.amount})
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (eid,)).fetchone()
    return dict(row)


@router.delete("/expenses/{expense_id}")
def delete_expense(expense_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, str]:
    with db_session() as conn:
        res = conn.execute(
            "UPDATE expenses SET record_status = 'deleted', updated_at = ? WHERE id = ? AND org_id = ?",
            (now_iso(), expense_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Expense not found")
    return {"status": "deleted"}
