import http.client
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
DART_KEY = os.environ.get("DART_API_KEY", "").strip().strip('"').strip("'")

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
) -> dict:
    band = temp_band_label(temp)
    default_flow = (
        f"실시간 수급 미연동; 최근 공시 {len(titles)}건 기준 확인 필요"
        if titles
        else "실시간 수급 미연동; 최근 30일 주요 공시 없음"
    )
    fallback_reason = (
        f"최근 공시 {len(titles)}건 기준 요약(AI 일시 지연)"
        if titles
        else "최근 종가 추이 기준 요약(AI 일시 지연)"
    )

    if not GEMINI_KEY:
        return {
            "reason": fallback_reason,
            "temp_note": f"온도 {temp}도는 {band}입니다.",
            "flow_note": default_flow,
        }

    prompt = (
        "너는 한국 주식 데이터를 초보자용 JSON으로만 정리한다. 매수/매도 추천 금지.\n"
        "규칙:\n"
        "1) reason: 최근 종가 추이와 공시 제목을 합친 1문장 요약.\n"
        f"2) temp_note: 반드시 온도 {temp}도({band})와 모순되지 않게 1문장 작성. '과열'은 70 초과일 때만 사용.\n"
        "3) flow_note: 외국인/기관 수급 수치가 없으므로 '수급 미연동'을 전제로 공시 성격만 1문장 작성.\n"
        f"입력 -> 종목:{name}, 최근종가:{closes[-5:]}, 온도:{temp}, 공시:{titles[:3]}\n"
        '출력 형식: {"reason":"...","temp_note":"...","flow_note":"..."}'
    )
    payload_obj = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }

    candidates = []
    for m in discovered_models + [
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
    ]:
        if m and is_text_flash_model(m) and m not in candidates:
            candidates.append(m)

    errors = []
    for model in candidates[:5]:
        for attempt in range(2):
            try:
                status, raw = post_gemini_https(model, payload_obj)
                if status in (429, 503) and attempt == 0:
                    time.sleep(2.5 if status == 429 else 1.5)
                    continue
                if status != 200:
                    errors.append(f"{model}:HTTP_{status}")
                    break
                res = json.loads(raw)
                parts = res.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                parsed = extract_json_object(text)

                reason = str(parsed.get("reason") or fallback_reason).strip()
                temp_note = str(parsed.get("temp_note") or "").strip()
                flow_note = str(parsed.get("flow_note") or "").strip()

                if temp <= 70 and ("과열" in temp_note or "뜨겁" in temp_note):
                    temp_note = f"온도 {temp}도는 {band}입니다."
                if not temp_note:
                    temp_note = f"온도 {temp}도는 {band}입니다."

                if "수급" not in flow_note and "공시" not in flow_note:
                    flow_note = default_flow

                print(f"[AI 성공] {name}: {model}")
                return {"reason": reason, "temp_note": temp_note, "flow_note": flow_note}
            except Exception as e:
                errors.append(f"{model}:{type(e).__name__}")
                break

    print(f"[AI fallback] {name}: {' | '.join(errors)[:200]}")
    return {
        "reason": fallback_reason,
        "temp_note": f"온도 {temp}도는 {band}입니다.",
        "flow_note": default_flow,
    }


def main():
    discovered_models = list_available_models()
    print(f"[감지된 모델] {discovered_models}")

    results = []
    for idx, (code, corp_code, name) in enumerate(STOCKS):
        if idx > 0:
            time.sleep(2.0)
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

        summary = summarize_with_gemini(name, temp, closes, titles, discovered_models)

        results.append({
            "code": code,
            "name": name,
            "price": latest_price,
            "change_pct": flt_rt,
            "temp": temp,
            "titles": titles[:3],
            **summary,
        })
kst_now = datetime.now(timezone(timedelta(hours=9)))
    payload = {
        "updated_at": kst_now.strftime("%Y-%m-%d %H:%M KST"),
        "market_weather": "자동 업데이트 완료 — 종목별 온도와 공시를 확인하세요.",
        "items": results,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
