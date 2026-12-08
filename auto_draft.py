# -*- coding: utf-8 -*-
"""
한국정치경제신문 · 반자동 발간 스크립트
────────────────────────────────────────────────
매일 새벽에 혼자 돌아가며 두 가지를 한다.

  [완전자동]  마감 시세 기사 — 지수·환율 숫자만 들어가는 정형 기사.
              AI 없이 템플릿으로 쓰고 바로 발행한다.

  [반자동]    AI 초안 — 공개 뉴스(RSS)에서 오늘의 주요 뉴스를 모아
              Claude 에게 신문 톤으로 초안을 쓰게 한다.
              초안은 status="draft" 로 저장되어 사이트에 올라가지 않고,
              발행인이 에디터에서 검토·승인해야 발행된다.

실행:
    cd /d C:\\Users\\intty\\kiwoom_api\\한국정치경제신문
    py auto_draft.py              ← 초안 + 시세기사 + 발행
    py auto_draft.py --no-ai      ← 시세기사만 (API 키 없을 때)
    py auto_draft.py --no-publish ← 저장만 하고 사이트 발행은 안 함

API 키 (처음 한 번):
    내 문서 폴더 위에 .kpen_anthropic_key.txt 파일을 만들어 키를 한 줄 넣는다.
      C:\\Users\\intty\\.kpen_anthropic_key.txt
    (환경변수 ANTHROPIC_API_KEY 가 있으면 그걸 먼저 쓴다.)
    신문 폴더 안에는 절대 넣지 말 것 — GitHub 에 올라가 버린다.
"""
import os
import re
import sys
import json
import html
import time
import subprocess
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

# ============================================================
# 설정
# ============================================================
FOLDER = os.path.dirname(os.path.abspath(__file__))
ARTICLES_FILE = os.path.join(FOLDER, "articles.json")
LOG_DIR = os.path.join(FOLDER, "logs")
KEY_FILE = os.path.join(os.path.expanduser("~"), ".kpen_anthropic_key.txt")

MODEL = "claude-sonnet-5-5"        # 안 되면 "claude-haiku-5-5" (더 싸고 빠름)
DRAFTS_PER_DEPT = 2                 # 부서당 초안 개수
DRAFT_EXPIRE_DAYS = 3               # 승인 안 된 초안은 이 기간 지나면 자동 삭제
PUBLISHER_REPORTER_ID = "r001"      # 박창원 (발행인)

# 부서별 뉴스 소스 — Google 뉴스 RSS (여러 언론사 제목을 한꺼번에 모아줌)
NEWS_SOURCES = {
    "정치": "https://news.google.com/rss/headlines/section/topic/POLITICS?hl=ko&gl=KR&ceid=KR:ko",
    "경제": "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=ko&gl=KR&ceid=KR:ko",
    "사회": "https://news.google.com/rss/headlines/section/topic/NATION?hl=ko&gl=KR&ceid=KR:ko",
    "국제": "https://news.google.com/rss/headlines/section/topic/WORLD?hl=ko&gl=KR&ceid=KR:ko",
}
HEADLINES_PER_DEPT = 12             # 부서당 AI 에게 보여줄 뉴스 제목 수

# 위 주소가 막히거나 비어 있을 때 대신 쓰는 검색어 (Google 뉴스 검색, 최근 하루치)
NEWS_FALLBACK_QUERY = {
    "정치": "국회 OR 대통령실 OR 여야",
    "경제": "경제 OR 증시 OR 금리",
    "사회": "사건 OR 법원 OR 경찰",
    "국제": "국제 OR 외교 OR 정상회담",
}

# 신문 톤 — 기존 기사들 스타일 기준
STYLE_GUIDE = """당신은 '한국정치경제신문'(종합 일간지, 발행인 박창원)의 데스크입니다.
문체: 정통 종합지. 건조하고 정확하게. 과장·감탄·추측 금지. 존칭 생략, '~했다'체.
구조: 리드 문단에 핵심(누가·무엇을·왜)을 담고, 이어서 배경·맥락·전망 순으로 5~7문단.
출처: 사실은 반드시 "연합뉴스에 따르면", "○○부는 ~라고 밝혔다"처럼 출처·발화 주체를 밝힌다.
      제공된 뉴스 제목·요약에 없는 숫자·발언·인명을 지어내지 않는다. 모르면 쓰지 않는다.
      다른 언론사 문장을 그대로 베끼지 않고 재구성한다.
분량: 본문 900~1,400자. 문단 사이는 빈 줄 하나."""


# ============================================================
# 로그
# ============================================================
def log(msg):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, f"auto_{datetime.now():%Y%m%d}.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ============================================================
# articles.json 읽기 / 쓰기
# ============================================================
def load_articles():
    with open(ARTICLES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_articles(data):
    tmp = ARTICLES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ARTICLES_FILE)


def next_id(data, prefix, date_str):
    """a20261124001 식 ID. 같은 날짜의 마지막 번호 + 1."""
    base = f"{prefix}{date_str.replace('-', '')}"
    nums = [int(a["id"][len(base):]) for a in data["articles"]
            if a.get("id", "").startswith(base) and a["id"][len(base):].isdigit()]
    return f"{base}{(max(nums) + 1 if nums else 1):03d}"


def purge_old_drafts(data, today):
    """승인 안 된 오래된 초안 정리."""
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=DRAFT_EXPIRE_DAYS)).strftime("%Y-%m-%d")
    before = len(data["articles"])
    data["articles"] = [a for a in data["articles"]
                        if not (a.get("status") == "draft" and a.get("date", "") < cutoff)]
    removed = before - len(data["articles"])
    if removed:
        log(f"오래된 초안 {removed}개 정리 ({cutoff} 이전)")


# ============================================================
# [완전자동] 마감 시세 기사
# ============================================================
def market_article(data, today):
    """어제(직전 거래일) 마감 지수로 짧은 시세 기사. 숫자만 들어가므로 바로 발행."""
    try:
        from overseas_indices import fetch_yahoo
    except ImportError:
        log("[!] overseas_indices.py 없음 — 시세 기사 건너뜀")
        return None

    items = [
        ("KOSPI", "^KS11"), ("KOSDAQ", "^KQ11"), ("KOSPI200", "^KS200"),
        ("다우", "^DJI"), ("나스닥", "^IXIC"), ("S&P500", "^GSPC"),
        ("원/달러 환율", "KRW=X"),
    ]
    q = {}
    for name, sym in items:
        d = fetch_yahoo(sym)
        if d and d.get("price", 0) > 0:
            q[name] = d
        time.sleep(0.3)
    if "KOSPI" not in q:
        log("[!] 국내 지수를 못 받아 시세 기사 건너뜀")
        return None

    # 한국어 표기 + 조사
    KO = {"KOSPI": ("코스피", "는"), "KOSDAQ": ("코스닥", "은"), "KOSPI200": ("코스피200", "은"),
          "다우": ("다우지수", "는"), "나스닥": ("나스닥", "은"), "S&P500": ("S&P500", "은"),
          "원/달러 환율": ("원/달러 환율", "은")}

    def line(name, unit=""):
        d = q.get(name)
        if not d:
            return None
        ko, josa = KO[name]
        r = d["change_rate"]
        if r == 0:
            return f"{ko}{josa} {d['price']:,.2f}{unit}로 보합 마감했다"
        verb = "오른" if r > 0 else "내린"
        return f"{ko}{josa} 전 거래일보다 {abs(r):.2f}% {verb} {d['price']:,.2f}{unit}에 마감했다"

    kospi, kosdaq = q["KOSPI"], q.get("KOSDAQ")
    tone = "상승" if kospi["change_rate"] > 0 else ("하락" if kospi["change_rate"] < 0 else "보합")
    head = f"[마감시세] 코스피 {kospi['price']:,.2f} {tone}… {abs(kospi['change_rate']):.2f}%"
    if kosdaq:
        head += f", 코스닥 {kosdaq['price']:,.2f}"

    p1 = f"국내 증시가 {tone} 마감했다. " + line("KOSPI") + "."
    if kosdaq:
        p1 += " " + line("KOSDAQ") + "."
    if "KOSPI200" in q:
        p1 += " " + line("KOSPI200") + "."
    paras = [p1]

    us = [line(n) for n in ("다우", "나스닥", "S&P500") if n in q]
    if us:
        paras.append("앞서 마감한 미국 증시에서는 " + " ".join(u + "." for u in us))
    if "원/달러 환율" in q:
        paras.append("외환시장에서 " + line("원/달러 환율", "원") + ".")
    paras.append("※ 본 기사는 한국정치경제신문 시세 시스템이 Yahoo Finance 종가 데이터를 바탕으로 자동 작성했습니다.")

    # 같은 날 시세 기사가 이미 있으면 갱신
    existing = next((a for a in data["articles"] if a.get("date") == today and a.get("kind") == "market"), None)
    art = existing or {"id": next_id(data, "m", today)}
    art.update({
        "date": today, "dept": "경제", "reporterId": PUBLISHER_REPORTER_ID,
        "headline": head,
        "deck": "국내외 주요 지수 · 환율 마감 시세",
        "summary": p1,
        "body": "\n\n".join(paras),
        "photo": art.get("photo", ""), "photoCaption": art.get("photoCaption", ""),
        "video": "", "videoCaption": "", "isLead": False,
        "tags": "#마감시세 #코스피 #코스닥 #환율 #증시",
        "status": "published", "source": "auto", "kind": "market",
    })
    if not existing:
        data["articles"].append(art)
    log(f"[자동발행] 시세 기사: {head}")
    return art


# ============================================================
# [반자동] 뉴스 수집
# ============================================================
def fetch_rss(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (kpen.kr newsroom bot)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read()
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", html.unescape(item.findtext("description") or ""))
        desc = re.sub(r"\s+", " ", desc).strip()
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        # Google 뉴스 제목은 "제목 - 언론사" 형태 → 언론사 꼬리 떼기
        if " - " in title:
            t, src = title.rsplit(" - ", 1)
            if not source:
                source = src.strip()
            if src.strip() == source or len(src) <= 12:
                title = t.strip()
        if title:
            out.append({"title": title, "source": source, "link": link, "desc": desc[:300]})
        if len(out) >= limit:
            break
    return out


def search_rss_url(query):
    """Google 뉴스 검색 RSS 주소 (최근 하루치)."""
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(query + " when:1d")
            + "&hl=ko&gl=KR&ceid=KR:ko")


def collect_news():
    news = {}
    for dept, url in NEWS_SOURCES.items():
        items = []
        try:
            items = fetch_rss(url, HEADLINES_PER_DEPT)
        except Exception as e:
            log(f"[!] 뉴스 수집 실패 [{dept}]: {e}")
        if not items and dept in NEWS_FALLBACK_QUERY:
            try:
                items = fetch_rss(search_rss_url(NEWS_FALLBACK_QUERY[dept]), HEADLINES_PER_DEPT)
                if items:
                    log(f"    → [{dept}] 검색 방식으로 대신 받아옴")
            except Exception as e:
                log(f"[!] 뉴스 수집(검색 방식)도 실패 [{dept}]: {e}")
        news[dept] = items
        log(f"뉴스 수집 [{dept}] {len(items)}건")
    return news


# ============================================================
# [반자동] Claude 에게 초안 요청
# ============================================================
def get_api_key():
    k = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if k:
        return k
    if os.path.exists(KEY_FILE):
        with open(KEY_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    return ""


def call_claude(api_key, prompt, max_tokens=16000):
    body = json.dumps({
        "model": MODEL,
        "max_tokens": max_tokens,
        "system": STYLE_GUIDE,
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body, method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        })
    with urllib.request.urlopen(req, timeout=600) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    usage = res.get("usage") or {}
    log(f"    사용량: 입력 {usage.get('input_tokens', '?')} / 출력 {usage.get('output_tokens', '?')} 토큰")
    stop = res.get("stop_reason")
    if stop == "max_tokens":
        log("    [!] 답이 너무 길어 중간에 끊겼습니다.")
    elif stop == "refusal":
        log("    [!] AI 가 이 주제는 쓰지 않겠다고 했습니다 (안전 기준).")
    return "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")


def draft_prompt(dept, items, today, n):
    lines = "\n".join(
        f"{i+1}. {it['title']}" + (f" ({it['source']})" if it['source'] else "")
        + (f"\n   요약: {it['desc']}" if it['desc'] else "")
        for i, it in enumerate(items))
    return f"""오늘은 {today}입니다. 아래는 오늘 {dept} 분야 주요 뉴스 제목·요약입니다.

{lines}

이 중 독자에게 가장 중요한 사안 {n}개를 골라 한국정치경제신문 {dept}면 기사 초안을 쓰세요.
비슷한 뉴스는 하나로 묶어도 됩니다. 뉴스에 없는 사실은 쓰지 마세요.

반드시 아래 JSON 배열만 출력하세요. 설명·마크다운 없이 JSON 만.
[
  {{
    "headline": "헤드라인 (40자 내외, 핵심 사실)",
    "deck": "부제 (한 문장)",
    "summary": "1면 카드용 요약 2~3문장",
    "body": "본문. 문단 사이는 \\n\\n 으로 구분",
    "tags": "#태그1 #태그2 #태그3 #태그4 (포털 연관검색어용, 고유명사 위주)",
    "photoCaption": "이 기사에 어울릴 사진 설명 한 줄 (키워드 포함)",
    "sources": "근거로 삼은 뉴스 번호와 언론사. 예) 1(연합뉴스), 4(KBS)"
  }}
]"""


def parse_json_array(text):
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        raise ValueError("JSON 배열을 찾지 못함")
    return json.loads(m.group(0))


def make_drafts(data, news, today, api_key):
    total = 0
    for dept, items in news.items():
        if not items:
            continue
        try:
            text = call_claude(api_key, draft_prompt(dept, items, today, DRAFTS_PER_DEPT))
            drafts = parse_json_array(text)
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "replace")[:300]
            log(f"[X] Claude API 오류 [{dept}] HTTP {e.code}: {msg}")
            if e.code == 404 and "model" in msg:
                log("    → auto_draft.py 맨 위 MODEL 이름을 바꿔 보세요.")
            if e.code == 401:
                log("    → API 키가 틀렸습니다. .kpen_anthropic_key.txt 확인.")
            if e.code == 402 or "credit" in msg.lower() or "billing" in msg.lower():
                log("    → 잔액이 없습니다. Claude Console 오른쪽 위 '잔액 충전'이 필요합니다.")
            if e.code in (429, 500, 529):
                log("    → 잠시 붐비는 상태입니다. 조금 뒤에 다시 실행하면 됩니다.")
            continue
        except Exception as e:
            log(f"[X] 초안 생성 실패 [{dept}]: {e}")
            continue

        for d in drafts[:DRAFTS_PER_DEPT]:
            if not d.get("headline") or not d.get("body"):
                continue
            # 같은 헤드라인 초안이 이미 있으면 건너뜀
            if any(a.get("headline") == d["headline"] for a in data["articles"]):
                continue
            art = {
                "id": next_id(data, "a", today),
                "date": today, "dept": dept, "reporterId": PUBLISHER_REPORTER_ID,
                "headline": d["headline"].strip(),
                "deck": (d.get("deck") or "").strip(),
                "summary": (d.get("summary") or "").strip(),
                "body": (d.get("body") or "").strip(),
                "photo": "", "photoCaption": (d.get("photoCaption") or "").strip(),
                "video": "", "videoCaption": "", "isLead": False,
                "tags": (d.get("tags") or "").strip(),
                "status": "draft", "source": "auto",
                "sourceNote": (d.get("sources") or "").strip(),
            }
            data["articles"].append(art)
            total += 1
            log(f"[초안] [{dept}] {art['headline']}")
        time.sleep(1)
    return total


# ============================================================
# 발행
# ============================================================
def publish():
    log("generate_data.py 실행 (발행)")
    # 윈도우는 글자 방식이 달라(cp949) 결과의 한글이 깨져 '실패'로 잘못 읽힌다 → UTF-8 로 맞춤
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, os.path.join(FOLDER, "generate_data.py")],
                       cwd=FOLDER, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env)
    tail = (r.stdout or "")[-1500:]
    log("generate_data.py 결과 (끝부분):\n" + tail)
    if r.returncode != 0:
        log("[X] generate_data.py 가 오류로 멈췄습니다:\n" + (r.stderr or "")[-1500:])
    elif (r.stderr or "").strip():
        log("[!] generate_data.py 경고:\n" + (r.stderr or "")[-1500:])
    ok = "GitHub 업로드 완료" in (r.stdout or "")
    log("발행 " + ("완료" if ok else "실패 — 위 메시지 확인"))
    return ok


# ============================================================
# 메인
# ============================================================
def main():
    args = sys.argv[1:]
    use_ai = "--no-ai" not in args
    do_publish = "--no-publish" not in args
    today = datetime.now().strftime("%Y-%m-%d")

    print("=" * 60)
    print(f"한국정치경제신문 · 자동 발간  {today}")
    print("=" * 60)

    if not os.path.exists(ARTICLES_FILE):
        log(f"[X] articles.json 없음: {ARTICLES_FILE}")
        return
    data = load_articles()
    data.setdefault("articles", [])
    purge_old_drafts(data, today)

    # 1) 완전자동 — 시세 기사
    print("\n[1/3] 마감 시세 기사 (완전자동)")
    market_article(data, today)

    # 2) 반자동 — AI 초안
    print("\n[2/3] AI 기사 초안 (검토 후 발행)")
    n_drafts = 0
    if use_ai:
        key = get_api_key()
        if not key:
            log("[!] API 키 없음 — 초안 생성 건너뜀.")
            log(f"    키 파일: {KEY_FILE}")
        else:
            news = collect_news()
            n_drafts = make_drafts(data, news, today, key)
    else:
        log("--no-ai: 초안 생성 건너뜀")

    save_articles(data)
    log(f"articles.json 저장 — 새 초안 {n_drafts}개")

    # 3) 발행
    print("\n[3/3] 발행")
    if do_publish:
        publish()
    else:
        log("--no-publish: 발행 건너뜀")

    print("\n" + "=" * 60)
    if n_drafts:
        print(f"📝 초안 {n_drafts}개가 기다리고 있습니다. editor.html 을 열어 검토·승인하세요.")
    print("=" * 60)


if __name__ == "__main__":
    main()
