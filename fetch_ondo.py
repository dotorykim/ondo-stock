import http.client
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
DART_KEY = os.environ.get("DART_API_KEY", "").strip().strip('"').strip("'")
KST = timezone(timedelta(hours=9))

# 1~10번: 기존 검증 세트 / 11~20번: 인기 확장 세트 (DART corp_code는 corpCode.xml로 교차 확인 권장)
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


def fetch_index_naver(code: str) -> dict:
    endpoints = [
        f"https://m.stock.naver.com/api/index/{code}/basic",
        f"https://m.stock.naver.com/api/index/{code}/price?pageSize=1&page=1",
    ]
    last_err = None
    for url in endpoints:
        try:
            raw = http_get_text(url)
            data = json.loads(raw)
            if isinstance(data, list) and data:
                row = data[0]
                val = str(row.get("closePrice") or "").strip()
                pct_raw = str(row.get("fluctuationsRatio") or "").strip()
            elif isinstance(data, dict):
                val = str(data.get("closePrice") or "").strip()
                pct_raw = str(data.get("fluctuationsRatio") or "").strip()
            else:
                continue

            if val:
                pct = ""
                if pct_raw:
                    cleaned = pct_raw.rstrip("%").replace(",", "").strip()
                    try:
                        pct = f"{float(cleaned):+.2f}%"
                    except ValueError:
                        pct = pct_raw if pct_raw.endswith("%") else f"{pct_raw}%"
                return {"value": val, "change_pct": pct}
        except Exception as e:
            last_err = e

    print(f"[지수 실패] {code}: {last_err}")
    return {"value": "-", "change_pct": ""}


def fetch_prices_naver(code: str) -> tuple[list[float], int, str]:
    url = f"https://m.stock.naver.com/api/stock/{code}/basic"
    data = json.loads(http_get_text(url))
    price_str = str(data.get("closePrice", "0")).replace(",", "")
    rate_str = str(data.get("fluctuationsRatio", "0"))
    latest_price = int(float(price_str)) if price_str else 0

    end_dt = datetime.now(KST)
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
    bgn_de = (datetime.now(KST) - timedelta(days=30)).strftime("%Y%m%d")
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
        raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        found = []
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
