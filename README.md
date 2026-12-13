# NEXORA ONE
**Business. Intelligence. Forward.**

Phase 1 Working Core MVP of the Universal AI Business Operating System.

## Included in Phase 1
- Multi-tenant authentication & organisation onboarding (Starter / Growth / Enterprise + Industry & GST/Currency config)
- CRM (Customers, Leads Pipeline, Lead-to-Customer Conversion)
- Products/Services Catalogue & Sales Orders (auto-deducts stock & generates GST-ready Invoices)
- Finance (CGST/SGST/IGST Invoices, Partial/Full Payments, Expenses)
- Tasks & Follow-ups + CSV Bulk Import + Synthetic Demo Data Loader
- Real-time Business Health Dashboard & **NEXORA Intelligence** (server-side Gemini integration + deterministic SQL/Pandas analytical tools + automatic fallback)
- Mobile-first PWA (installable on iPhone/iPad via Safari Add to Home Screen) & Render/Capacitor deployment configs

## Quick Local Run
```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## Deploy to Render (Free Tier)
1. Push this repository to GitHub.
2. In Render, create a **New Web Service** (or **Blueprint** using `render.yaml`) connected to your repo.
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. Optional: Add `GEMINI_API_KEY` in Render **Environment** to enable live Gemini narrative insights.
