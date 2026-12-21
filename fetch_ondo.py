import http.client
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
DART_KEY = os.environ.get("DART_API_KEY", "").strip().strip('"').strip("'")

STOCKS = [
    ("005930", "00126380", "삼성전자"),
    ("000660", "00164779", "SK하이닉스"),
]


def http_get_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {body}") from e


def fetch_prices_naver(code: str) -> tuple[list[float], int, str]:
    url = f"https://m.stock.naver.com/api/stock/{code}/basic"
    data = json.loads(http_get_text(url))
    price_str = str(data.get("closePrice", "0")).replace(",", "")
    rate_str = str(data.get("fluctuationsRatio", "0"))
    latest_price = int(float(price_str)) if price_str else 0

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=60)
    hist_url = (
        f"https://api.finance.naver.com/siseJson.naver"
        f"?symbol={code}&requestType=1"
        f"&startTime={start_dt.strftime('%Y%m%d')}"
        f"&endTime={end_dt.strftime('%Y%m%d')}&timeframe=day"
    )
    raw = http_get_text(hist_url).replace("'", '"')
    closes = []
    try:
        rows = json.loads(raw)
        for row in rows[1:]:
            if isinstance(row, list) and len(row) > 4 and row[4] is not None:
                closes.append(float(row[4]))
    except Exception:
        pass
    if not closes and latest_price > 0:
        closes = [float(latest_price)]
    return closes, latest_price, rate_str


def fetch_dart_titles(corp_code: str) -> list[str]:
    if not DART_KEY:
        return []
    bgn_de = (datetime.now() - timedelta(days=30)).strftime("%Y%m%d")
    url = (
        f"https://opendart.fss.or.kr/api/list.json"
        f"?crtfc_key={DART_KEY}&corp_code={corp_code}&bgn_de={bgn_de}&page_count=5"
    )
    data = json.loads(http_get_text(url))
    return [row["report_nm"] for row in data.get("list", [])]


def calc_temp(closes: list[float]) -> int:
    if len(closes) < 2:
        return 50
    low, high = min(closes), max(closes)
    if high == low:
        return 50
    return max(0, min(100, round((closes[-1] - low) / (high - low) * 100)))


def extract_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def list_available_models(timeout: int = 15) -> list[str]:
    if not GEMINI_KEY:
        return []
    host = "generativelanguage.googleapis.com"
    conn = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        conn.request("GET", "/v1beta/models", headers={"x-goog-api-key": GEMINI_KEY})
        resp = conn.getresponse()
        if resp.status != 200:
            return []
        raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        found = []
        for m in data.get("models", []):
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods:
                name = str(m.get("name", "")).replace("models/", "")
                if "flash" in name and name not in found:
                    found.append(name)
        return found[:4]
    except Exception:
        return []
    finally:
        conn.close()


def post_gemini_https(model: str, payload_obj: dict, timeout: int = 25) -> tuple[int, str]:
    host = "generativelanguage.googleapis.com"
    path = f"/v1beta/models/{model}:generateContent"
    body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "x-goog-api-key": GEMINI_KEY,
        "Content-Length": str(len(body)),
    }
    conn = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, raw
    finally:
        conn.close()


def summarize_with_gemini(
    name: str,
    temp: int,
    closes: list[float],
    titles: list[str],
    discovered_models: list[str],
) -> tuple[dict, str]:
    if not GEMINI_KEY:
        return (
            {
                "reason": f"최근 공시 {len(titles)}건 확인 기준(naver)",
                "temp_note": f"최근 가격대 기준 온도 {temp}도",
                "flow_note": "수급 데이터는 2차 연동 예정",
            },
            "NO_GEMINI_KEY",
        )

    prompt = (
        "초보자도 이해할 한국 주식 요약만 JSON으로 답해. 매수/매도 권유 금지.\n"
        f"종목:{name}, 최근종가:{closes[-5:]}, 온도:{temp}, 공시:{titles}\n"
        '{"reason":"1줄","temp_note":"1줄","flow_note":"1줄"}'
    )
    payload_obj = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }

    candidates = []
    for m in discovered_models + [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash-lite",
    ]:
        if m and m not in candidates:
            candidates.append(m)

    errors = []
    for model in candidates[:6]:
        try:
            status, raw = post_gemini_https(model, payload_obj)
            if status != 200:
                errors.append(f"{model}:HTTP_{status}")
                continue
            res = json.loads(raw)
            parts = res.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
            parsed = extract_json_object(text)
            return (
                {
                    "reason": str(parsed.get("reason") or f"공시 {len(titles)}건 기준 요약"),
                    "temp_note": str(parsed.get("temp_note") or f"온도 {temp}도"),
                    "flow_note": str(parsed.get("flow_note") or "수급 데이터는 2차 연동 예정"),
                },
                f"OK:{model}",
            )
        except Exception as e:
            errors.append(f"{model}:{type(e).__name__}")

    err_summary = " | ".join(errors)[:200]
    return (
        {
            "reason": f"AI fallback ({err_summary})",
            "temp_note": f"최근 가격대 기준 온도 {temp}도",
            "flow_note": "수급 데이터는 2차 연동 예정",
        },
        f"ERR:{err_summary}",
    )


def main():
    discovered_models = list_available_models()
    print(f"[감지된 모델] {discovered_models}")

    results = []
    statuses = []
    for code, corp_code, name in STOCKS:
        try:
            closes, latest_price, flt_rt = fetch_prices_naver(code)
            temp = calc_temp(closes)
        except Exception as e:
            print(f"[시세 실패] {name}: {e}")
            closes, latest_price, flt_rt, temp = [], 0, "0", 50

        try:
            titles = fetch_dart_titles(corp_code)
        except Exception as e:
            print(f"[공시 실패] {name}: {e}")
            titles = []

        summary, ai_status = summarize_with_gemini(name, temp, closes, titles, discovered_models)
        statuses.append(f"{name}:{ai_status}")
        print(f"[AI 상태] {name}: {ai_status}")

        results.append({
            "code": code,
            "name": name,
            "price": latest_price,
            "change_pct": flt_rt,
            "temp": temp,
            "titles": titles[:3],
            "ai_status": ai_status,
            **summary,
        })

    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M KST"),
        "market_weather": "자동 업데이트 완료 — 종목별 온도와 공시를 확인하세요.",
        "ai_debug": " / ".join(statuses),
        "items": results,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
