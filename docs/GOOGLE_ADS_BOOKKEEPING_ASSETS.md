# Google Ads Monthly Bookkeeping — Campaign Setup & Ad Assets (EN / ES)

> **Target Landing Pages:**
> - **English:** `https://vrtservices12.com/bookkeeping`
> - **Spanish:** `https://vrtservices12.com/es/bookkeeping`
>
> **Tracking Environment Variables (`.env` / Server Config):**
> ```env
> # Optional: Google Tag Manager Container ID
> GTM_CONTAINER_ID=GTM-XXXXXXX
>
> # Optional: Direct Google Ads Global Site Tag + Conversion Label
> GOOGLE_ADS_ID=AW-XXXXXXXXXX
> GOOGLE_ADS_CONVERSION_LABEL=XXXXXXXXXXXXXXXXXXXX
> ```
> Once set, `/bookkeeping` and `/es/bookkeeping` automatically load Google tracking and fire conversion events on every successful lead submission, while saving `utm_source`, `utm_medium`, `utm_campaign`, `utm_term`, `gclid`, and `lead_language` directly into your VRT Lead Pipeline.

---

## 1. Tracking Template (Paste in Google Ads → Campaign Settings → Campaign URL Options)

```text
{lpurl}?utm_source=google&utm_medium=cpc&utm_campaign={_campaign}&utm_term={keyword}
```
*(Enable **Auto-tagging** in Google Ads Account Settings so `gclid` is appended automatically to every click.)*

---

## 2. Campaign Settings Checklist (Apply to Both EN & ES Campaigns)

* **Campaign Type:** Search (Uncheck *Search Partners* and *Display Network* at launch).
* **Goal:** Leads (Conversion action: `bookkeeping_lead_submitted` / Form Submission).
* **Locations:**
  * **Phase 1 (Weeks 1–4):** Florida (Statewide).
  * **Phase 2 (Month 2+):** United States (All 50 States or top B2B states: FL, TX, NY, NJ, CA, GA, NC).
  * **Location Options:** Select **"Presence: People in or regularly in your targeted locations"**.
* **Ad Schedule:** Monday – Friday, **8:00 AM – 7:00 PM Eastern Time** (`America/New_York`).
* **Bidding Strategy:** Start with **Maximize Clicks** (with Max CPC cap of `$8.50` EN / `$4.50` ES) for the first 15–20 conversions, then switch to **Maximize Conversions**.
* **Negative Keywords:** Import `docs/google_ads_negative_keywords.csv` into a shared Negative Keyword List and attach it to both campaigns.

---

## 3. Campaign 1: English — Monthly Bookkeeping (Remote FL / US)

* **Final URL:** `https://vrtservices12.com/bookkeeping`
* **Budget Split:** 60% of monthly budget (e.g., `$25/day` on a `$750/mo` starter test)

### Ad Group 1A: Ongoing Monthly Bookkeeping
**Keywords (Phrase & Exact Match):**
```text
"monthly bookkeeping service"
[monthly bookkeeping service]
"small business bookkeeping services"
"remote bookkeeping for small business"
"outsourced bookkeeping service"
"virtual bookkeeping services"
"small business bookkeeper"
"monthly bookkeeper for llc"
```

### Ad Group 1B: QuickBooks & Catch-Up Cleanup (Gateway to Retainer)
**Keywords (Phrase & Exact Match):**
```text
"quickbooks cleanup service"
[quickbooks cleanup service]
"catch up bookkeeping services"
"behind on bookkeeping"
"quickbooks monthly bookkeeping"
"fix my quickbooks"
```

### Responsive Search Ad (RSA) — English
**Headlines (max 30 chars):**
1. `Monthly Bookkeeping Services`
2. `Small Business Bookkeeping`
3. `Remote Bookkeeping — FL & US`
4. `Plans Starting at $300/Mo`
5. `Clean Books, Every Single Month`
6. `QuickBooks Cleanup & Catch-Up`
7. `Free 15-Min Bookkeeping Review`
8. `Monthly P&L & Balance Sheets`
9. `Tax-Ready Books Year-Round`
10. `Bilingual EN/ES Bookkeepers`

**Descriptions (max 90 chars):**
1. `Dedicated monthly bookkeeping for US LLCs & S-Corps. Bank reconciliations & monthly P&L.`
2. `Behind on your books? Fast QuickBooks cleanup + flat monthly retainers starting at $300.`
3. `100% remote across Florida & all 50 states. Secure My Books portal & tax-ready reports.`
4. `Book a free 15-minute bookkeeping review and get a transparent flat monthly quote today.`

**Sitelinks (EN):**
* `Free 15-Min Review` → `https://vrtservices12.com/bookkeeping#bookkeepingFormCard`
* `QuickBooks Cleanup` → `https://vrtservices12.com/bookkeeping?utm_content=cleanup`
* `Plans From $300/Mo` → `https://vrtservices12.com/bookkeeping?utm_content=pricing`
* `Hablamos Español` → `https://vrtservices12.com/es/bookkeeping`

**Callouts (EN):**
`Flat Monthly Pricing` • `No Long-Term Contracts` • `All 50 US States` • `QuickBooks Specialists` • `Bilingual Support`

---

## 4. Campaign 2: Spanish — Contabilidad Mensual (Remote FL / US)

* **Final URL:** `https://vrtservices12.com/es/bookkeeping`
* **Language Setting:** Spanish
* **Budget Split:** 40% of monthly budget (e.g., `$15–$20/day` on a `$750/mo` starter test)

### Ad Group 2A: Contabilidad Mensual para Negocios
**Keywords (Phrase & Exact Match):**
```text
"contabilidad mensual para negocios"
[contabilidad mensual para negocios]
"servicio de bookkeeping en español"
"bookkeeping para pequeñas empresas"
"contabilidad para llc en estados unidos"
"contador mensual para negocios"
"servicio de contabilidad mensual"
```

### Ad Group 2B: Limpieza y Puesta al Día de QuickBooks
**Keywords (Phrase & Exact Match):**
```text
"arreglar quickbooks"
"limpieza de contabilidad"
"poner al dia contabilidad negocio"
"servicio de quickbooks en español"
"contabilidad atrasada negocio"
```

### Responsive Search Ad (RSA) — Spanish
**Headlines (max 30 chars):**
1. `Contabilidad Mensual Negocios`
2. `Bookkeeping en Español — EE.UU.`
3. `Planes Mensuales Desde $300`
4. `Libros al Día Cada Mes`
5. `Limpieza de QuickBooks Rápida`
6. `Revisión Gratis de 15 Minutos`
7. `Reportes P&L y Balance Mensual`
8. `Atención Remota en los 50 Edos`
9. `Contabilidad para LLC y S-Corp`
10. `Sin Contratos Forzosos`

**Descriptions (max 90 chars):**
1. `Contabilidad mensual remota para LLCs y empresas en Florida y todo EE. UU. En español.`
2. `¿Atrasado con QuickBooks? Limpiamos sus libros y entregamos reportes listos para el IRS.`
3. `Conciliación bancaria mensual, P&L y acceso 24/7 a su portal My Books. Desde $300/mes.`
4. `Solicite hoy su revisión gratuita de 15 min y reciba una cotización mensual transparente.`

**Callouts (ES):**
`Tarifa Mensual Fija` • `Sin Contratos` • `100% en Español` • `Especialistas QuickBooks` • `Florida y Todo EE. UU.`

