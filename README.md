# VisAudit API (Render starter)

## Deploy on Render
1) New → Web Service → connect repo or upload zip.
2) Environment: Python
3) Build command: `pip install -r requirements.txt`
4) Start command: `uvicorn app:app --host 0.0.0.0 --port $PORT`
5) Add env vars:
   - PERPLEXITY_API_KEY (required)
   - OPENAI_API_KEY (required)
   - BING_API_KEY (optional)
   - CORS_ORIGINS (e.g., https://visauditai.base44.app, http://localhost:3000)

## Test
```
curl -X POST "$RENDER_URL/scan" -H "Content-Type: application/json"   -d '{"url":"https://openai.com","locale":"en-US"}'
```

## Frontend
POST to `/scan` with `{ url, locale, competitors? }` and render `overall_score` and `runs`.
# visaudit-api
