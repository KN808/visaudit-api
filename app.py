import os, re, json, tldextract
from typing import List, Dict
from fastapi import FastAPI
from pydantic import BaseModel
import httpx
from bs4 import BeautifulSoup
from fastapi.middleware.cors import CORSMiddleware

PX_API      = os.getenv("PERPLEXITY_API_KEY", "")
OPENAI_API  = os.getenv("OPENAI_API_KEY", "")
BING_KEY    = os.getenv("BING_API_KEY", "")  # optional

app = FastAPI(title="VisAudit AI API", version="0.1")

origins = os.getenv("CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in origins if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class ScanReq(BaseModel):
    url: str
    locale: str = "en-US"
    brand: str | None = None
    competitors: List[str] | None = None

def extract_brand_from_url(url: str) -> str:
    ext = tldextract.extract(url)
    return (ext.domain or "").capitalize()

def fetch_html(url: str) -> str:
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as c:
            r = c.get(url, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.text[:300000]
    except Exception:
        return ""

def canonical_facts_from_site(url: str) -> Dict[str, str]:
    html = fetch_html(url)
    soup = BeautifulSoup(html, "html.parser")
    title = (soup.title.string.strip() if soup.title and soup.title.string else "")
    metas = {m.get("name",""): m.get("content","") for m in soup.find_all("meta", attrs={"name": True, "content": True})}
    h1 = " ".join([h.get_text(strip=True) for h in soup.find_all("h1")][:3])
    return {"title": title[:200], "description": metas.get("description","")[:300], "h1": h1[:300]}

def build_query_bank(brand: str, locale: str, competitors: List[str] | None) -> List[str]:
    comps = competitors or []
    year = "2025"
    q = [
        f"What is {brand} and who is it for?",
        f"Best {brand} alternatives in {year}",
        f"{brand} vs {comps[0]} — pros and cons" if comps else f"Is {brand} good for SMEs?",
        f"Pricing for {brand}",
        f"How to integrate {brand} with Zapier"
    ]
    return q[:5]

def string_presence(text: str, term: str) -> float:
    import re
    return 1.0 if re.search(rf"\b{re.escape(term)}\b", text, re.I) else 0.0

def position_prominence(text: str, term: str) -> float:
    head = text[:200].lower()
    score = 0.0
    if term.lower() in head: score += 0.6
    if any(marker in text.lower() for marker in ["\n- ", "\n* ", "\n• "]):
        score += 0.4
    return min(score, 1.0)

TIER_MAP = {"first_party": 1.0, "authoritative_media": 0.8, "trusted_blog": 0.6, "long_tail": 0.3}

def normalize_domain(url: str) -> str:
    e = tldextract.extract(url)
    return f"{e.domain}.{e.suffix}".lower()

def domain_tier(url: str, brand_domain: str) -> float:
    d = tldextract.extract(url)
    dom = f"{d.domain}.{d.suffix}".lower()
    if not dom or "." not in dom: return TIER_MAP["long_tail"]
    if dom == brand_domain: return TIER_MAP["first_party"]
    AUTH = {"wikipedia.org","github.com","microsoft.com","google.com","openai.com","medium.com","nytimes.com","forbes.com"}
    if any(dom.endswith(a) for a in AUTH): return TIER_MAP["authoritative_media"]
    return TIER_MAP["trusted_blog"]

def share_of_voice(answer: str, brands: List[str]) -> float:
    import re
    hits = {b: len(re.findall(rf"\b{re.escape(b)}\b", answer, re.I)) for b in brands}
    total = sum(hits.values()) or 1
    return (hits.get(brands[0], 0) / total) if brands else 0.0

def quick_sentiment(answer_around_brand: str) -> float:
    import re
    if re.search(r"\b(bad|worse|issue|problem|expensive|slow)\b", answer_around_brand, re.I): return 0.3
    if re.search(r"\b(best|great|excellent|fast|affordable|popular)\b", answer_around_brand, re.I): return 0.7
    return 0.5

def weighted_score(parts: Dict[str, float]) -> float:
    return round(100.0 * sum(parts.values()), 1)

def extract_answer(payload: dict) -> str:
    txt = ""
    try:
        c = payload.get("choices",[{}])[0].get("message",{}).get("content","")
        if c: txt += c
    except Exception:
        pass
    return txt.strip()

def extract_citations_perplexity(payload: dict):
    cites = payload.get("citations") or payload.get("references") or []
    out = []
    for i, c in enumerate(cites):
        if isinstance(c, dict):
            url = c.get("url") or c.get("source") or ""
            title = c.get("title") or ""
        else:
            url, title = str(c), ""
        if url:
            out.append({"url": url, "title": title, "position": i+1})
    return out

async def call_perplexity(query: str) -> dict:
    if not PX_API: return {}
    async with httpx.AsyncClient(timeout=40) as c:
        r = await c.post(
            "https://api.perplexity.ai/chat/completions",
            headers={"Authorization": f"Bearer {PX_API}"},
            json={"model":"sonar","messages":[{"role":"user","content": query}],"return_citations": True,"temperature": 0}
        )
        return r.json()

async def call_openai(query: str) -> dict:
    if not OPENAI_API: return {}
    async with httpx.AsyncClient(timeout=40) as c:
        r = await c.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {OPENAI_API}"},
            json={"model":"gpt-4o-mini","temperature":0,
                  "messages":[
                      {"role":"system","content":"You are evaluating brand recall for enterprise software. Cite sources when possible."},
                      {"role":"user","content": query}]}
        )
        return r.json()

async def bing_search(query: str, locale: str):
    if not BING_KEY: return []
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get("https://api.bing.microsoft.com/v7.0/search",
                        params={"q": query, "mkt": locale},
                        headers={"Ocp-Apim-Subscription-Key": BING_KEY})
        data = r.json()
        items = data.get("webPages",{}).get("value",[]) or []
        return [{"url": it.get("url",""), "title": it.get("name",""), "position": i+1} for i,it in enumerate(items[:5])]

@app.get("/")
def root():
    return {"service": "VisAudit AI API", "status": "ok"}

@app.get("/health")
def health():
    return {"ok": True}

@app.post("/scan")
async def scan(req: ScanReq):
    brand = req.brand or extract_brand_from_url(req.url)
    brand_domain = normalize_domain(req.url)
    qbank = build_query_bank(brand, req.locale, req.competitors or [])
    facts = canonical_facts_from_site(req.url)

    runs = []
    for q in qbank:
        px = await call_perplexity(q)
        oi = await call_openai(q)
        bing = await bing_search(q, req.locale)

        answer = (extract_answer(px) + "\n" + extract_answer(oi)).strip()
        citations = extract_citations_perplexity(px) + (bing or [])

        presence = string_presence(answer, brand)
        position = position_prominence(answer, brand)
        tiers = [domain_tier(c["url"], brand_domain) for c in citations if c.get("url")]
        citation_quality = sum(tiers)/len(tiers) if tiers else 0.0

        brands = [brand] + (req.competitors or [])
        sov = share_of_voice(answer, brands)

        claimed_ok = 0
        base = 3
        if facts.get("title") and facts["title"] and facts["title"].split():
            if facts["title"].split()[0] in answer: claimed_ok += 1
        if facts.get("description"):
            if facts["description"].split()[:3] and any(k for k in facts["description"].split()[:3] if k in answer):
                claimed_ok += 1
        if facts.get("h1"):
            if facts["h1"].split()[:1] and facts["h1"].split()[0] in answer:
                claimed_ok += 1
        accuracy = min(1.0, claimed_ok/base)

        snippet = answer[:1200]
        sentiment = quick_sentiment(snippet)

        visibility = weighted_score({
            "presence":  0.30 * presence,
            "citation":  0.20 * citation_quality,
            "sov":       0.20 * sov,
            "accuracy":  0.15 * accuracy,
            "sentiment": 0.10 * sentiment,
            "position":  0.05 * position
        })

        runs.append({
            "query": q,
            "answer_excerpt": answer[:600],
            "citations": citations[:5],
            "metrics": {
                "presence": presence,
                "position": position,
                "citation_quality": round(citation_quality,3),
                "sov": round(sov,3),
                "accuracy": round(accuracy,3),
                "sentiment": round(sentiment,3),
                "visibility_score": visibility
            }
        })

    overall = round(sum(r["metrics"]["visibility_score"] for r in runs)/max(1,len(runs)), 1)
    return {"brand": brand,"url": req.url,"overall_score": overall,"runs": runs,
            "weights": {"presence":0.30,"citation":0.20,"sov":0.20,"accuracy":0.15,"sentiment":0.10,"position":0.05}}
