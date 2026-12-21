import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
DART_KEY = os.environ.get("DART_API_KEY", "").strip()
DATA_GO_KR_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()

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
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:250]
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


def fetch_prices_data_go_kr(srtn_cd: str) -> tuple[list[float], int, str]:
    if not DATA_GO_KR_KEY:
        raise RuntimeError("DATA_GO_KR_KEY 없음")
    base = "https://apis.data.go.kr/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo"
    raw_key = urllib.parse.unquote(DATA_GO_KR_KEY)
    encoded_key = urllib.parse.quote(raw_key, safe="")
    url = (
        f"{base}?serviceKey={encoded_key}&resultType=json&numOfRows=20&pageNo=1"
        f"&likeSrtnCd={urllib.parse.quote(srtn_cd)}"
    )
    data = json.loads(http_get_text(url))
    items = data.get("response", {}).get("body", {}).get("items", {}).get("item", [])
    if isinstance(items, dict):
        items = [items]
    rows = list(reversed(items))
    closes = [float(x["clpr"]) for x in rows if "clpr" in x]
    latest_price = int(closes[-1]) if closes else 0
    rate_str = str(rows[-1].get("fltRt", "0")) if rows else "0"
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


def list_gemini_models() -> list[str]:
    if not GEMINI_KEY:
        return []
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_KEY}"
    try:
        data = json.loads(http_get_text(url))
        models = []
        for m in data.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                name = m.get("name", "").replace("models/", "")
                if name:
                    models.append(name)
        return models
    except Exception as e:
        print(f"[모델목록 오류]: {e}")
        return []


def summarize_with_gemini(name: str, temp: int, closes: list[float], titles: list[str]) -> dict:
    if not GEMINI_KEY:
        raise RuntimeError("GEMINI_API_KEY 없음")
    prompt = (
        f"초보자도 이해할 한국 주식 요약만 JSON으로 답해. 매수/매도 권유 금지.\n"
        f"종목:{name}, 최근종가:{closes[-5:]}, 온도:{temp}, 공시:{titles}\n"
        '{"reason":"1줄","temp_note":"1줄","flow_note":"1줄"}'
    )
    discovered = list_gemini_models()
    candidates = []
    for m in ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.0-flash-lite"] + discovered:
        if m not in candidates:
            candidates.append(m)

    last_err = None
    for model in candidates[:5]:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={GEMINI_KEY}"
        )
        body = json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.loads(r.read().decode("utf-8", errors="replace"))
            text = res["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception as e:
            last_err = RuntimeError(f"{model}: {e}")
    raise last_err or Runtime
