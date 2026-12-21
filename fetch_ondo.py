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

    hist_url = f"https://api.finance.naver.com/siseJson.naver?symbol={code}&requestType=1&startTime=20261101&endTime=20261221&timeframe=day"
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


def summarize_with_gemini(name: str, temp: int, closes: list[float], titles: list[str]) -> dict:
    if not GEMINI_KEY:
        raise RuntimeError("GEMINI_API_KEY 없음")
    prompt = (
        f"초보자도 이해할 한국 주식 요약만 JSON으로 답해. 매수/매도 권유 금지.\n"
        f"종목:{name}, 최근종가:{closes[-5:]}, 온도:{temp}, 공시:{titles}\n"
        '{"reason":"1줄","temp_note":"1줄","flow_note":"1줄"}'
    )
    models = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.0-flash-lite"]
    last_err = None
    for model in models:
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
            last_err = e
    raise last_err


def main():
    results = []
    for code, corp_code, name in STOCKS:
        source = "data.go.kr"
        try:
            closes, latest_price, flt_rt = fetch_prices_data_go_kr(code)
            temp = calc_temp(closes)
        except Exception as e:
            print(f"[시세 백업 전환] {name}: {e}")
            source = "naver"
            try:
                closes, latest_price, flt_rt = fetch_prices_naver(code)
                temp = calc_temp(closes)
            except Exception as e2:
                print(f"[시세 최종 실패] {name}: {e2}")
                closes, latest_price, flt_rt, temp = [], 0, "0", 50

        try:
            titles = fetch_dart_titles(corp_code)
        except Exception as e:
            print(f"[공시 오류] {name}: {e}")
            titles = []

        try:
            summary = summarize_with_gemini(name, temp, closes, titles)
        except Exception as e:
            print(f"[AI 오류] {name}: {e}")
            summary = {
                "reason": f"최근 공시 {len(titles)}건 확인 기준({source})",
                "temp_note": f"최근 가격대 기준 온도 {temp}도",
                "flow_note": "수급 데이터는 2차 연동 예정",
            }

        results.append({
            "code": code,
            "name": name,
            "price": latest_price,
            "change_pct": flt_rt,
            "temp": temp,
            "titles": titles[:3],
            **summary,
        })

    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M KST"),
        "market_weather": "자동 업데이트 완료 — 종목별 온도와 공시를 확인하세요.",
        "items": results,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
