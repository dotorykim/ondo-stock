import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
DART_KEY = os.environ.get("DART_API_KEY", "").strip().strip('"').strip("'")

# 깨진 프록시 환경변수 우회용 오프너 (실패 시 기본 urlopen 폴백)
try:
    OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
except Exception:
    OPENER = None

STOCKS = [
    ("005930", "00126380", "삼성전자"),
    ("000660", "00164779", "SK하이닉스"),
]


def http_get_text(url: str, timeout: int = 15, headers: dict | None = None) -> str:
    req_headers = {"User-Agent": "Mozilla/5.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        if OPENER is not None:
            with OPENER.open(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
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


def summarize_with_gemini(name: str, temp: int, closes: list[float], titles: list[str]) -> tuple[dict, str]:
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
    models = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    errors = []

    for model in models:
        endpoint = f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/){model}:generateContent"
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": GEMINI_KEY,
            },
            method="POST",
        )
        try:
            if OPENER is not None:
                with OPENER.open(req, timeout=25) as r:
                    res = json.loads(r.read().decode("utf-8", errors="replace"))
            else:
                with urllib.request.urlopen(req, timeout=25) as r:
                    res = json.loads(r.read().decode("utf-8", errors="replace"))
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
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")[:120]
            errors.append(f"{model}=HTTP {e.code} {err_body}")
        except Exception as e:
            errors.append(f"{model}={str(e)[:100]}")

    err_summary = " | ".join(errors)[:220]
    return (
        {
            "reason": f"AI fallback ({err_summary})",
            "temp_note": f"최근 가격대 기준 온도 {temp}도",
            "flow_note": "수급 데이터는 2차 연동 예정",
        },
        f"ERR:{err_summary}",
    )


def main():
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

        summary, ai_status = summarize_with_gemini(name, temp, closes, titles)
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
