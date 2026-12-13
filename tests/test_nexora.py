import os
import tempfile
import unittest

# Configure isolated temp DB before importing app
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["NEXORA_DB_PATH"] = _tmp_db.name
os.environ["NEXORA_SECRET_KEY"] = "test-secret-key-nexora"

from fastapi.testclient import TestClient
from app.database import init_db
from app.main import _ensure_demo_account, app


class NexoraPhase1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db(_tmp_db.name)
        _ensure_demo_account()
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        if os.path.exists(_tmp_db.name):
            os.remove(_tmp_db.name)

    def _register_org(self, email: str, org_name: str) -> str:
        res = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": "Password123!",
                "full_name": "Test Owner",
                "org_name": org_name,
                "experience_mode": "starter",
                "industry_type": "retail",
                "base_currency": "INR",
                "tax_regime": "GST",
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()["access_token"]

    def test_health_and_frontend(self) -> None:
        r = self.client.get("/api/v1/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

        idx = self.client.get("/")
        self.assertEqual(idx.status_code, 200)
        self.assertIn("NEXORA ONE", idx.text)

    def test_demo_account_login_and_data(self) -> None:
        res = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@nexoraone.ai", "password": "Nexora@2026"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        token = res.json()["access_token"]
        dash = self.client.get("/api/v1/intelligence/dashboard", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(dash.status_code, 200)
        self.assertGreater(dash.json()["kpis"]["total_invoiced"], 0)

    def test_end_to_end_business_flow_and_tenant_isolation(self) -> None:
        token_a = self._register_org("owner_a@example.com", "Alpha Retail")
        token_b = self._register_org("owner_b@example.com", "Beta Services")
        hdr_a = {"Authorization": f"Bearer {token_a}"}
        hdr_b = {"Authorization": f"Bearer {token_b}"}

        # Duplicate registration rejected cleanly
        dup = self.client.post(
            "/api/v1/auth/register",
            json={"email": "owner_a@example.com", "password": "Password123!", "full_name": "User X", "org_name": "Org Y"},
        )
        self.assertEqual(dup.status_code, 409)

        # 1. Lead -> Stage Update -> Convert to Customer in Org A
        lead_res = self.client.post(
            "/api/v1/crm/leads",
            json={"name": "Assam Mart", "company": "Assam Mart LLP", "estimated_value": 50000},
            headers=hdr_a,
        )
        self.assertEqual(lead_res.status_code, 201)
        lead_id = lead_res.json()["id"]

        stg_res = self.client.patch(f"/api/v1/crm/leads/{lead_id}/stage", json={"stage": "proposal"}, headers=hdr_a)
        self.assertEqual(stg_res.status_code, 200)
        self.assertEqual(stg_res.json()["stage"], "proposal")

        conv_res = self.client.post(f"/api/v1/crm/leads/{lead_id}/convert", headers=hdr_a)
        self.assertEqual(conv_res.status_code, 200)
        cust_id = conv_res.json()["customer"]["id"]

        # Tenant isolation check: Org B must not see Org A's customers
        b_custs = self.client.get("/api/v1/crm/customers", headers=hdr_b).json()
        self.assertEqual(len(b_custs), 0)

        # 2. Create Product & Sales Order (auto stock deduction + GST invoice)
        prod_res = self.client.post(
            "/api/v1/sales/products",
            json={
                "sku": "NX-TEST-1",
                "name": "POS Kit",
                "item_type": "product",
                "unit_price": 10000.0,
                "cost_price": 6000.0,
                "tax_rate": 18.0,
                "stock_qty": 10.0,
                "reorder_point": 3.0,
            },
            headers=hdr_a,
        )
        self.assertEqual(prod_res.status_code, 201)
        prod_id = prod_res.json()["id"]

        ord_res = self.client.post(
            "/api/v1/sales/orders",
            json={"customer_id": cust_id, "items": [{"product_id": prod_id, "quantity": 2}], "auto_create_invoice": True},
            headers=hdr_a,
        )
        self.assertEqual(ord_res.status_code, 201)
        invoice_id = ord_res.json()["invoice_id"]
        self.assertIsNotNone(invoice_id)

        # Verify stock deducted (10 - 2 = 8)
        prods_after = self.client.get("/api/v1/sales/products", headers=hdr_a).json()
        self.assertEqual(prods_after[0]["stock_qty"], 8.0)

        # 3. Record Partial Payment then Final Payment (20000 + 18% GST = 23600)
        overpay = self.client.post(
            f"/api/v1/finance/invoices/{invoice_id}/payments",
            json={"amount": 30000.0, "method": "upi"},
            headers=hdr_a,
        )
        self.assertEqual(overpay.status_code, 400)

        p1 = self.client.post(
            f"/api/v1/finance/invoices/{invoice_id}/payments",
            json={"amount": 10000.0, "method": "upi"},
            headers=hdr_a,
        )
        self.assertEqual(p1.status_code, 201)
        self.assertEqual(p1.json()["invoice"]["status"], "partial")

        p2 = self.client.post(
            f"/api/v1/finance/invoices/{invoice_id}/payments",
            json={"amount": 13600.0, "method": "bank_transfer"},
            headers=hdr_a,
        )
        self.assertEqual(p2.status_code, 201)
        self.assertEqual(p2.json()["invoice"]["status"], "paid")

        # 4. Record Expense & Delete Expense
        exp_res = self.client.post(
            "/api/v1/finance/expenses",
            json={"category": "Hosting", "vendor": "Render", "amount": 3600.0},
            headers=hdr_a,
        )
        self.assertEqual(exp_res.status_code, 201)

        # 5. Verify Dashboard KPIs
        dash = self.client.get("/api/v1/intelligence/dashboard", headers=hdr_a).json()
        kpis = dash["kpis"]
        self.assertEqual(kpis["total_invoiced"], 23600.0)
        self.assertEqual(kpis["total_collected"], 23600.0)
        self.assertEqual(kpis["total_expenses"], 3600.0)
        self.assertEqual(kpis["net_profit"], 20000.0)

        # 6. Verify NEXORA Intelligence
        ai_res = self.client.post(
            "/api/v1/intelligence/ask",
            json={"question": "What is my net profit and top product revenue?"},
            headers=hdr_a,
        )
        self.assertEqual(ai_res.status_code, 200)
        body = ai_res.json()
        self.assertIn("20,000.00", body["answer"])
        self.assertIn("get_business_kpis", body["tools_used"])

        # 7. Verify CSV Import
        sample_csv = os.path.join(os.path.dirname(os.path.dirname(__file__)), "sample_data", "customers_sample.csv")
        with open(sample_csv, "rb") as f:
            imp = self.client.post(
                "/api/v1/operations/import-csv",
                data={"entity_type": "customers"},
                files={"file": ("customers_sample.csv", f, "text/csv")},
                headers=hdr_a,
            )
        self.assertEqual(imp.status_code, 200)
        self.assertEqual(imp.json()["rows_inserted"], 3)

        # 8. Verify Onboarding Update & Audit Logs
        upd = self.client.post(
            "/api/v1/auth/onboarding",
            json={
                "org_name": "Alpha Retail Pro",
                "experience_mode": "growth",
                "industry_type": "ecommerce",
                "base_currency": "INR",
                "tax_regime": "GST",
                "gstin": "18AABCU9603R1ZM",
            },
            headers=hdr_a,
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["experience_mode"], "growth")

        logs = self.client.get("/api/v1/auth/audit-logs", headers=hdr_a)
        self.assertEqual(logs.status_code, 200)
        self.assertGreater(len(logs.json()), 0)


if __name__ == "__main__":
    unittest.main()
