from typing import Any, Dict, List
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.database import db_session
from app.security import get_current_user, log_audit, new_id, now_iso

router = APIRouter(prefix="/crm", tags=["CRM & Leads"])


class CustomerCreate(BaseModel):
    name: str = Field(..., min_length=1)
    email: str = ""
    phone: str = ""
    company: str = ""
    segment: str = "standard"
    gstin: str = ""
    notes: str = ""


class LeadCreate(BaseModel):
    name: str = Field(..., min_length=1)
    email: str = ""
    phone: str = ""
    company: str = ""
    source: str = "direct"
    stage: str = "new"
    estimated_value: float = 0.0


class LeadStageUpdate(BaseModel):
    stage: str


@router.get("/customers")
def list_customers(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT c.*, COALESCE(SUM(i.total_amount), 0) AS lifetime_value
            FROM customers c
            LEFT JOIN invoices i ON i.customer_id = c.id AND i.record_status = 'active'
            WHERE c.org_id = ? AND c.record_status = 'active'
            GROUP BY c.id
            ORDER BY c.created_at DESC
            """,
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/customers", status_code=status.HTTP_201_CREATED)
def create_customer(req: CustomerCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    cid = new_id()
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO customers (id, org_id, name, email, phone, company, segment, gstin, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (cid, user["org_id"], req.name.strip(), req.email.strip(), req.phone.strip(),
             req.company.strip(), req.segment, req.gstin.strip().upper(), req.notes.strip(), ts, ts),
        )
        log_audit(conn, user["org_id"], user["id"], "create", "customer", cid)
        row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    return dict(row)


@router.delete("/customers/{customer_id}")
def delete_customer(customer_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, str]:
    with db_session() as conn:
        res = conn.execute(
            "UPDATE customers SET record_status = 'deleted', updated_at = ? WHERE id = ? AND org_id = ?",
            (now_iso(), customer_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Customer not found")
        log_audit(conn, user["org_id"], user["id"], "delete", "customer", customer_id)
    return {"status": "deleted"}


@router.get("/leads")
def list_leads(user: Dict[str, Any] = Depends(get_current_user)) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM leads WHERE org_id = ? AND record_status = 'active' ORDER BY created_at DESC",
            (user["org_id"],),
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/leads", status_code=status.HTTP_201_CREATED)
def create_lead(req: LeadCreate, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    lid = new_id()
    ts = now_iso()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO leads (id, org_id, name, email, phone, company, source, stage, estimated_value, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lid, user["org_id"], req.name.strip(), req.email.strip(), req.phone.strip(),
             req.company.strip(), req.source, req.stage, req.estimated_value, ts, ts),
        )
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone()
    return dict(row)


@router.patch("/leads/{lead_id}/stage")
def update_lead_stage(
    lead_id: str, req: LeadStageUpdate, user: Dict[str, Any] = Depends(get_current_user)
) -> Dict[str, Any]:
    allowed = {"new", "qualified", "proposal", "won", "lost"}
    if req.stage not in allowed:
        raise HTTPException(status_code=400, detail=f"Stage must be one of {sorted(allowed)}")
    with db_session() as conn:
        res = conn.execute(
            "UPDATE leads SET stage = ?, updated_at = ? WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (req.stage, now_iso(), lead_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return dict(row)


@router.post("/leads/{lead_id}/convert")
def convert_lead(lead_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    with db_session() as conn:
        lead = conn.execute(
            "SELECT * FROM leads WHERE id = ? AND org_id = ? AND record_status = 'active'",
            (lead_id, user["org_id"]),
        ).fetchone()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if lead["converted_customer_id"]:
            cust = conn.execute("SELECT * FROM customers WHERE id = ?", (lead["converted_customer_id"],)).fetchone()
            return {"customer": dict(cust), "already_converted": True}

        cid = new_id()
        ts = now_iso()
        conn.execute(
            """
            INSERT INTO customers (id, org_id, name, email, phone, company, segment, notes, data_provenance, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'standard', ?, 'lead_conversion', ?, ?)
            """,
            (cid, user["org_id"], lead["name"], lead["email"], lead["phone"], lead["company"],
             f"Converted from lead ({lead['source']})", ts, ts),
        )
        conn.execute(
            "UPDATE leads SET stage = 'won', converted_customer_id = ?, updated_at = ? WHERE id = ?",
            (cid, ts, lead_id),
        )
        log_audit(conn, user["org_id"], user["id"], "convert_lead", "lead", lead_id, {"customer_id": cid})
        cust = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
    return {"customer": dict(cust), "already_converted": False}


@router.delete("/leads/{lead_id}")
def delete_lead(lead_id: str, user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, str]:
    with db_session() as conn:
        res = conn.execute(
            "UPDATE leads SET record_status = 'deleted', updated_at = ? WHERE id = ? AND org_id = ?",
            (now_iso(), lead_id, user["org_id"]),
        )
        if res.rowcount == 0:
            raise HTTPException(status_code=404, detail="Lead not found")
    return {"status": "deleted"}
