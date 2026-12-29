import json, os, re, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
OUT = os.environ.get("OUT_PATH", "data.json")
ITEMS = [("005930", "삼성전자"), ("000660", "SK하이닉스"), ("005380", "현대차"), ("000270", "기아")]

def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))

def load_prev():
    if not os.path.exists(OUT):
        return {}
    try:
        with open(OUT, "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def clean_text(raw):
    if not raw:
        return ""
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I | re.S)
    s = re.sub(r"^format\s*:\s*json\s*", "", s, flags=re.I).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict) and isinstance(obj.get("summary"), str):
            s = obj["summary"].strip()
    except Exception:
        m = re.search(r'"summary"\s*:\s*"((?:\\.|[^"\\])*)"', s, re.S)
        if m:
            s = m.group(1).replace('\\"', '"').strip()
    if re.search(r'(```|format\s*:\s*json|^\s*\{?\s*"summary")', s, re.I):
        return ""
    return s

def make_summary(item, api_key, model):
    fb = f"{item['name']}({item['code']})는 현재 온도지수 {item['temp']}로 {item['temp_label']} 구간에 있으며 최근 공시 및 종가 흐름을 참고해야 합니다."
    if not api_key:
        return fb
    url = f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/){urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
    prompt = f'한국 주식 요약 1문장만 JSON {{"summary":"..."}}으로 반환. 현재 온도 {item["temp"]}({item["temp_label"]}) 반영. 종목:{item["name"]}({item["code"]}), 현재가:{item["price"]}, 등락률:{item["change_pct"]}'
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 400, "responseMimeType": "application/json"},
    }).encode("utf-8")
    for i in range(3):
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.loads(r.read().decode("utf-8"))
            parts = (((d.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
            txt = clean_text("".join(p.get("text", "") for p in parts if isinstance(p, dict)))
            if len(txt) >= 12 and str(item["temp"]) in txt:
                return txt
        except Exception:
            pass
        time.sleep(1.2 * (i + 1))
    return fb

def fetch_index(code):
    try:
        d = get_json(f"[https://m.stock.naver.com/api/index/](https://m.stock.naver.com/api/index/){code}/basic")
        val = str(d.get("closePrice") or "").replace(",", "").strip()
        rate = str(d.get("fluctuationsRatio") or "").strip()
        sign = str((d.get("compareToPreviousPrice") or {}).get("name") or "").upper()
        pct = f"{'-' if 'FALL' in sign or 'LOWER' in sign else '+'}{rate.lstrip('+-')}%" if rate else "0.00%"
        return {"value": f"{float(val):,.2f}" if val else "-", "change_pct": pct}
    except Exception:
        return {"value": "-", "change_pct": "0.00%"}

def fetch_stock(code):
    try:
        url = f"[https://api.finance.naver.com/siseJson.naver?symbol=](https://api.finance.naver.com/siseJson.naver?symbol=){code}&requestType=1&startTime=20250101&endTime=20261231&timeframe=day"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("euc-kr", errors="replace").strip()
        rows = json.loads(raw.replace("'", '"'))
        closes = [float(x[4]) for x in rows[1:] if isinstance(x, list) and len(x) >= 5 and x[4] is not None][-60:]
        if len(closes) >= 2:
            pct = ((closes[-1] - closes[-2]) / closes[-2]) * 100
            return int(round(closes[-1])), f"{'+' if pct > 0 else ''}{pct:.2f}%", closes
    except Exception:
        pass
    return 0, "0.00%", []

def calc_temp(closes, prev_temp):
    if len(closes) >= 20 and max(closes) > min(closes):
        t = int(round(((closes[-1] - min(closes)) / (max(closes) - min(closes))) * 100))
        t = max(0, min(100, t))
    else:
        t = prev_temp
    lbl = "낮은 편(관망·저점 부근)" if t <= 30 else ("중립 구간(추세 확인)" if t < 70 else "높은 편(단기 과열 주의)")
    return t, lbl

def main():
    prev = load_prev()
    prev_map = {str(x.get("code", "")): x for x in (prev.get("items") or []) if isinstance(x, dict)}
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    targets = [(str(x.get("code", "")), str(x.get("name", ""))) for x in (prev.get("items") or []) if x.get("code")] or ITEMS

    items = []
    for code, name in targets:
        p = prev_map.get(code) or {}
        price, pct, closes = fetch_stock(code)
        if price <= 0 and p.get("price"):
            price = int(p["price"])
        if not closes and isinstance(p.get("closes_60d"), list):
            closes = p["closes_60d"]
        temp, lbl = calc_temp(closes, int(p.get("temp", 50) or 50))
        item = {
            "code": code, "name": name, "price": price, "change_pct": pct,
            "temp": temp, "temp_label": lbl, "summary": "",
            "disclosures": p.get("disclosures") if isinstance(p.get("disclosures"), list) else [],
            "closes_60d": closes,
        }
        item["summary"] = make_summary(item, api_key, model)
        items.append(item)

    idx_prev = prev.get("indices") or {}
    kospi = fetch_index("KOSPI")
    kosdaq = fetch_index("KOSDAQ")
    if kospi["value"] == "-" and isinstance(idx_prev.get("KOSPI"), dict):
        kospi = idx_prev["KOSPI"]
    if kosdaq["value"] == "-" and isinstance(idx_prev.get("KOSDAQ"), dict):
        kosdaq = idx_prev["KOSDAQ"]

    avg_temp = int(round(sum(x["temp"] for x in items) / len(items))) if items else 50
    band = "저온 구간" if avg_temp <= 30 else ("과열 구간" if avg_temp >= 70 else "중립 구간")
    out = {
        "updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "avg_temp": avg_temp,
        "market_weather": f"자동 업데이트 완료 — 평균 온도 {avg_temp}° ({band})",
        "indices": {"KOSPI": kospi, "KOSDAQ": kosdaq},
        "items": items,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
