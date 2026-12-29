import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
OUT_PATH = os.environ.get("OUT_PATH", "data.json")

DEFAULT_ITEMS = [
    ("005930", "삼성전자"),
    ("000660", "SK하이닉스"),
    ("005380", "현대차"),
    ("000270", "기아"),
]

def http_get_json(url: str, timeout: int = 15):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))

def load_existing_data(path: str) -> dict:
    if not os.path.exists(path):
        return {"items": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {"items": []}
    except Exception:
        return {"items": []}

def extract_json_summary(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s, flags=re.I)
    s = re.sub(r"^format\s*:\s*json\s*", "", s, flags=re.I).strip()

    # 1) 전체 JSON 파싱 시도
    try:
        obj = json.loads(s)
        if isinstance(obj, dict) and isinstance(obj.get("summary"), str):
            val = obj["summary"].strip()
            if val:
                return val
    except Exception:
        pass

    # 2) 문자열 내 {"summary": "..."} 블록 추출 시도
    m = re.search(r'"summary"\s*:\s*"((?:\\.|[^"\\])*)"', s, flags=re.S)
    if m:
        try:
            return json.loads(f'"{m.group(1)}"').strip()
        except Exception:
            return m.group(1).strip()

    # 3) 코드펜스/프롬프트 찌꺼기가 섞인 텍스트면 거부
    if re.search(r"(```|format\s*:\s*json|^\s*\{?\s*\"summary\")", s, flags=re.I):
        return ""
    return s

def is_valid_summary(text: str) -> bool:
    if not text or len(text.strip()) < 15:
        return False
    t = text.strip()
    if re.search(r"(```|format\s*:\s*json|^\s*\{?\s*\"summary\"|^\s*\{?\s*$)", t, flags=re.I):
        return False
    return True

def call_gemini_summary(prompt: str, api_key: str, model: str = "gemini-2.5-flash") -> str:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 512,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {"summary": {"type": "STRING"}},
                "required": ["summary"],
            },
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    return extract_json_summary(raw)

def build_summary(item: dict, prev_item: dict | None, api_key: str, model: str) -> str:
    prev_summary = (prev_item or {}).get("summary", "")
    fallback_summary = (
        prev_summary
        if is_valid_summary(prev_summary)
        else (
            f"{item['name']}({item['code']})는 현재 온도지수 {item['temp']}로 "
            f"{item['temp_label']} 구간에 있으며 최근 공시 및 종가 흐름을 참고해야 합니다."
        )
    )
    if not api_key:
        return fallback_summary

    disclosures_str = ", ".join(item.get("disclosures") or []) or "최근 주요 공시 없음"
    prompt = (
        "한국 주식 온도지수 요약 1문장만 JSON으로 작성해.\n"
        "마크다운 코드블록이나 접두사 금지. 반드시 {\"summary\":\"...\"} 형식만 반환.\n"
        f"종목: {item['name']}({item['code']}), 현재가: {item['price']}, 등락률: {item['change_pct']}, "
        f"온도: {item['temp']}({item['temp_label']}), 공시: {disclosures_str}"
    )

    for attempt in range(3):
        try:
            candidate = call_gemini_summary(prompt, api_key=api_key, model=model)
            if is_valid_summary(candidate):
                return candidate
        except Exception:
            pass
        time.sleep(1.2 * (attempt + 1))

    return fallback_summary

def fetch_naver_index(code: str) -> dict:
    # 네이버 금융 모바일/POLL 지수 API
    url = f"https://m.stock.naver.com/api/index/{code}/basic"
    try:
        d = http_get_json(url)
        val = str(d.get("closePrice") or "").replace(",", "").strip()
        rate = str(d.get("fluctuationsRatio") or "").strip()
        sign = str((d.get("compareToPreviousPrice") or {}).get("name") or "").upper()
        pct = f"{'-' if 'FALL' in sign or 'LOWER' in sign else '+'}{rate.lstrip('+-')}%" if rate else "0.00%"
        return {"value": f"{float(val):,.2f}" if val else "-", "change_pct": pct}
    except Exception:
        return {"value": "-", "change_pct": "0.00%"}

def fetch_naver_stock(code: str) -> tuple[int, str, list[float]]:
    # 일별 시세 API (최근 60일 종가 및 전일 대비 등락률)
    url = f"https://api.finance.naver.com/siseJson.naver?symbol={code}&requestType=1&startTime=20250101&endTime=20261231&timeframe=day"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("euc-kr", errors="replace").strip()
        rows = json.loads(raw.replace("'", '"'))
        closes = []
        for r in rows[1:]:
            if isinstance(r, list) and len(r) >= 5 and r[4] is not None:
                closes.append(float(r[4]))
        closes = closes[-60:]
        if len(closes) >= 2:
            last, prev = closes[-1], closes[-2]
            pct_num = ((last - prev) / prev) * 100 if prev else 0.0
            pct = f"{'+' if pct_num > 0 else ''}{pct_num:.2f}%"
            return int(round(last)), pct, closes
    except Exception:
        pass
    return 0, "0.00%", []

def calc_temp(closes: list[float], prev_temp: int) -> tuple[int, str]:
    if len(closes) >= 20:
        mn, mx = min(closes), max(closes)
        if mx > mn:
            temp = int(round(((closes[-1] - mn) / (mx - mn)) * 100))
            temp = max(0, min(100, temp))
        else:
            temp = prev_temp
    else:
        temp = prev_temp

    if temp <= 30:
        label = "낮은 편(관망·저점 부근)"
    elif temp < 70:
        label = "중립 구간(추세 확인)"
    else:
        label = "높은 편(단기 과열 주의)"
    return temp, label

def main():
    existing = load_existing_data(OUT_PATH)
    prev_items = existing.get("items") or []
    prev_map = {str(x.get("code", "")).strip(): x for x in prev_items if isinstance(x, dict)}

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()

    targets = [
        (str(x.get("code", "")).strip(), str(x.get("name", "")).strip())
        for x in prev_items
        if isinstance(x, dict) and x.get("code")
    ] or DEFAULT_ITEMS

    items = []
    for code, name in targets:
        prev = prev_map.get(code) or {}
        price, change_pct, closes = fetch_naver_stock(code)
        if price <= 0 and prev.get("price"):
            price = int(prev["price"])
        if change_pct == "0.00%" and prev.get("change_pct") not in (None, "", "0.00%"):
            change_pct = prev["change_pct"]
        if not closes and isinstance(prev.get("closes_60d"), list):
            closes = prev["closes_60d"]

        prev_temp = int(prev.get("temp", 50) or 50)
        temp, temp_label = calc_temp(closes, prev_temp)

        item = {
            "code": code,
            "name": name,
            "price": price,
            "change_pct": change_pct,
            "temp": temp,
            "temp_label": temp_label,
            "summary": "",
            "disclosures": prev.get("disclosures") if isinstance(prev.get("disclosures"), list) else [],
            "closes_60d": closes,
        }
        item["summary"] = build_summary(item, prev, api_key=api_key, model=model)
        items.append(item)

    kospi = fetch_naver_index("KOSPI")
    kosdaq = fetch_naver_index("KOSDAQ")
    if kospi["value"] == "-" and isinstance((existing.get("indices") or {}).get("KOSPI"), dict):
        kospi = existing["indices"]["KOSPI"]
    if kosdaq["value"] == "-" and isinstance((existing.get("indices") or {}).get("KOSDAQ"), dict):
        kosdaq = existing["indices"]["KOSDAQ"]

    avg_temp = int(round(sum(x["temp"] for x in items) / len(items))) if items else 50
    band = "저온 구간" if avg_temp <= 30 else ("과열 구간" if avg_temp >= 70 else "중립 구간")
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")

    out = {
        "updated_at": now_kst,
        "avg_temp": avg_temp,
        "market_weather": f"자동 업데이트 완료 — 평균 온도 {avg_temp}° ({band})",
        "indices": {"KOSPI": kospi, "KOSDAQ": kosdaq},
        "items": items,
    }

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    main()
