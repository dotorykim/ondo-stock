import http.client
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
DART_KEY = os.environ.get("DART_API_KEY", "").strip().strip('"').strip("'")
KST = timezone(timedelta(hours=9))
OUTPUT_PATH = Path("data.json")

STOCKS = [
    ("005930", "00126380", "삼성전자"),
    ("000660", "00164779", "SK하이닉스"),
    ("005380", "00164742", "현대차"),
    ("000270", "00164788", "기아"),
    ("035420", "00266961", "NAVER"),
    ("035720", "00258801", "카카오"),
    ("207940", "00877059", "삼성바이오로직스"),
    ("068270", "00420943", "셀트리온"),
    ("105560", "00688996", "KB금융"),
    ("373220", "01515323", "LG에너지솔루션"),
    ("006400", "00126362", "삼성SDI"),
    ("247540", "00877253", "에코프로비엠"),
    ("086520", "00356361", "에코프로"),
    ("055550", "00382199", "신한지주"),
    ("329180", "01488720", "HD현대중공업"),
    ("012450", "00164520", "한화에어로스페이스"),
    ("042700", "00120182", "한미반도체"),
    ("196170", "00860327", "알테오젠"),
    ("034020", "00164797", "두산에너빌리티"),
    ("000810", "00164733", "삼성화재"),
]

EXCLUDED_MODEL_KEYWORDS = ("tts", "image", "audio", "embedding", "veo", "imagen", "live")


def http_get_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:200]
        raise RuntimeError(f"HTTP {e.code}: {body}") from e


def format_rate(rate_raw: str) -> str:
    cleaned = str(rate_raw or "").rstrip("%").replace(",", "").strip()
    if not cleaned:
        return ""
    try:
        return f"{float(cleaned):+.2f}%"
    except ValueError:
        return cleaned if cleaned.endswith("%") else f"{cleaned}%"


def fetch_index_naver(code: str) -> dict:
    endpoints = [
        f"https://m.stock.naver.com/api/index/{code}/basic",
        f"https://m.stock.naver.com/api/index/{code}/price?pageSize=1&page=1",
    ]
    last_err = None
    for url in endpoints:
        try:
            data = json.loads(http_get_text(url))
            row = data[0] if isinstance(data, list) and data else data
            if not isinstance(row, dict):
                continue
            val = str(row.get("closePrice") or "").strip()
            pct = format_rate(str(row.get("fluctuationsRatio") or ""))
            if val:
                return {"value": val, "change_pct": pct}
        except Exception as e:
            last_err = e

    print(f"[지수 실패] {code}: {last_err}")
    return {"value": "-", "change_pct": ""}


def fetch_prices_naver(code: str) -> tuple[list[float], int, str]:
    url = f"https://m.stock.naver.com/api/stock/{code}/basic"
    data = json.loads(http_get_text(url))
    price_str = str(data.get("closePrice", "0")).replace(",", "").strip()
    rate_str = format_rate(str(data.get("fluctuationsRatio", "0")))
    latest_price = int(float(price_str)) if price_str else 0

    end_dt = datetime.now(KST)
    start_dt = end_dt - timedelta(days=60)
    hist_url = (
        f"https://api.finance.naver.com/siseJson.naver"
        f"?symbol={code}&requestType=1"
        f"&startTime={start_dt.strftime('%Y%m%d')}"
        f"&endTime={end_dt.strftime('%Y%m%d')}&timeframe=day"
    )
    closes: list[float] = []
    try:
        raw = http_get_text(hist_url).replace("'", '"')
        rows = json.loads(raw)
        for row in rows[1:]:
            if isinstance(row, list) and len(row) > 4 and row[4] is not None:
                closes.append(float(row[4]))
    except Exception as e:
        print(f"[일봉 실패] {code}: {e}")

    if not closes and latest_price > 0:
        closes = [float(latest_price)]
    return closes, latest_price, rate_str


def fetch_dart_titles(corp_code: str) -> list[str]:
    if not DART_KEY:
        return []
    bgn_de = (datetime.now(KST) - timedelta(days=30)).strftime("%Y%m%d")
    url = (
        f"https://opendart.fss.or.kr/api/list.json"
        f"?crtfc_key={DART_KEY}&corp_code={corp_code}&bgn_de={bgn_de}&page_count=5"
    )
    try:
        data = json.loads(http_get_text(url))
        return [row.get("report_nm", "") for row in data.get("list", []) if row.get("report_nm")]
    except Exception as e:
        print(f"[DART 실패] {corp_code}: {e}")
        return []


def calc_temp(closes: list[float]) -> int:
    if len(closes) < 2:
        return 50
    low, high = min(closes), max(closes)
    if high == low:
        return 50
    return max(0, min(100, round((closes[-1] - low) / (high - low) * 100)))


def temp_band_label(temp: int) -> str:
    if temp < 30:
        return "낮은 편(관망·저점 부근)"
    if temp <= 70:
        return "중립 구간"
    return "높은 편(단기 과열 주의)"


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


def is_text_flash_model(name: str) -> bool:
    low = name.lower()
    return "flash" in low and not any(k in low for k in EXCLUDED_MODEL_KEYWORDS)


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
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
        found: list[str] = []
        for m in data.get("models", []):
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods:
                name = str(m.get("name", "")).replace("models/", "")
                if is_text_flash_model(name) and name not in found:
                    found.append(name)
        return found[:4]
    except Exception:
        return []
    finally:
        conn.close()


def post_gemini_https(model: str, payload_obj: dict, timeout: int = 25) -> tuple[int, str]:
    host = "generativelanguage.googleapis.com"
    conn = http.client.HTTPSConnection(host, timeout=timeout)
    try:
        body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "x-goog-api-key": GEMINI_KEY,
        }
        conn.request("POST", f"/v1beta/models/{model}:generateContent", body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, raw
    finally:
        conn.close()


def summarize_with_gemini(models: list[str], name: str, code: str, temp: int, disclosures: list[str]) -> str:
    fallback = (
        f"최근 공시 {len(disclosures)}건 기준 {temp_band_label(temp)} 흐름입니다."
        if disclosures
        else f"최근 60일 가격 위치 기준 {temp_band_label(temp)}입니다."
    )
    if not GEMINI_KEY or not models:
        return fallback

    prompt = (
        f"종목: {name} ({code}), 온도지수: {temp}/100 ({temp_band_label(temp)}), "
        f"최근 30일 공시: {', '.join(disclosures[:3]) or '없음'}. "
        "한국어로 1~2문장 핵심 요약만 JSON {\"summary\":\"...\"} 형태로 답하세요."
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 180},
    }
    for model in models:
        try:
            status, raw = post_gemini_https(model, payload)
            if status == 200:
                parsed = json.loads(raw)
                parts = (
                    parsed.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [])
                )
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                if text:
                    try:
                        obj = extract_json_object(text)
                        if isinstance(obj.get("summary"), str) and obj["summary"].strip():
                            return obj["summary"].strip()
                    except Exception:
                        return text[:200]
        except Exception as e:
            print(f"[Gemini 실패] {code} ({model}): {e}")
    return fallback


def main() -> None:
    now_kst = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    print(f"[시작] updated_at={now_kst}")

    models = list_available_models()
    print(f"[감지된 모델] {models or ['fallback']}")

    kospi = fetch_index_naver("KOSPI")
    kosdaq = fetch_index_naver("KOSDAQ")
    print(f"[지수] KOSPI={kospi} / KOSDAQ={kosdaq}")

    items = []
    for code, corp_code, name in STOCKS:
        try:
            closes, price, change_pct = fetch_prices_naver(code)
            temp = calc_temp(closes)
            disclosures = fetch_dart_titles(corp_code)
            summary = summarize_with_gemini(models, name, code, temp, disclosures)
        except Exception as e:
            print(f"[종목 실패] {name} ({code}): {e}")
            closes, price, change_pct, temp, disclosures = [], 0, "", 50, []
            summary = "시세 또는 공시 조회가 일시적으로 지연되었습니다."

        items.append(
            {
                "code": code,
                "name": name,
                "price": price,
                "change_pct": change_pct,
                "temp": temp,
                "temp_label": temp_band_label(temp),
                "summary": summary,
                "disclosures": disclosures[:3],
                "closes_60d": closes[-60:],
            }
        )
        time.sleep(0.15)

    avg_temp = round(sum(i["temp"] for i in items) / len(items)) if items else 50
    payload = {
        "updated_at": now_kst,
        "market_weather": f"자동 업데이트 완료 — 평균 온도 {avg_temp}° ({temp_band_label(avg_temp)})",
        "avg_temp": avg_temp,
        "indices": {
            "KOSPI": kospi,
            "KOSDAQ": kosdaq,
        },
        "items": items,
    }

    tmp_path = OUTPUT_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(OUTPUT_PATH)
    print(f"[저장 완료] {OUTPUT_PATH} ({len(items)}개 종목, {now_kst})")


if __name__ == "__main__":
    main()
