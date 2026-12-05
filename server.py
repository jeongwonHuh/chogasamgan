#!/usr/bin/env python3
"""초가삼간 로컬 서버.

하는 일
  1) chogasamgan.html 을 보여줌   → http://localhost:8765
  2) 앱이 "실거래가 조회"를 누르면, 비밀 키를 붙여서 국토교통부에 대신 물어봄

키 보관 위치 (위에서부터 먼저 찾은 것을 사용):
  - 환경변수 DATA_GO_KR_KEY
  - 홈 폴더의 ~/.chogasamgan.env     ← 권장 (OneDrive 같은 클라우드 폴더 밖)
  - 이 폴더의 .env
파일 안에는 한 줄:  DATA_GO_KR_KEY=발급받은키
키는 HTML이나 브라우저로 절대 나가지 않습니다.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8766  # 브라우저 저장 데이터는 주소(포트)별로 따로 저장돼요. 이 번호를 바꾸면 저장된 집 목록이 안 보이게 돼요
BASE = os.path.dirname(os.path.abspath(__file__))
PAGE = "chogasamgan.html"

# 종류별 국토교통부 API 주소 (앞에서부터 시도). 공공데이터포털 상세 페이지 '호출 주소'로 확인한 값.
# 연립다세대는 정확한 주소를 아직 확인하지 못했어요. 안 되면 포털 페이지의 호출 주소로 바꿔 주세요.
ENDPOINTS = {
    "apt": [
        "https://apis.data.go.kr/1613000/RTMSDataSvcAptTrade/getRTMSDataSvcAptTrade",
        "https://apis.data.go.kr/1613000/RTMSDataSvcAptTradeDev/getRTMSDataSvcAptTradeDev",
    ],
    "offi": [
        "https://apis.data.go.kr/1613000/RTMSDataSvcOffiTrade/getRTMSDataSvcOffiTrade",
    ],
    "rh": [
        # 포털 상세화면의 End Point 기준 (이름 끝에 '2'가 붙음)
        "https://apis.data.go.kr/1613000/RTMSDataSvcRHTrade2/getRTMSDataSvcRHTrade2",
    ],
}
ENDPOINTS_RENT = {
    "apt": ["https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent"],
    "offi": ["https://apis.data.go.kr/1613000/RTMSDataSvcOffiRent/getRTMSDataSvcOffiRent"],
    "rh": ["https://apis.data.go.kr/1613000/RTMSDataSvcRHRent/getRTMSDataSvcRHRent"],
}
KIND_LABEL = {"apt": "아파트", "offi": "오피스텔", "rh": "연립다세대"}
KIND_BY_LABEL = {v: k for k, v in KIND_LABEL.items()}

# 서울 25개 구의 법정동코드 앞 5자리. 서울 밖은 주소에 5자리 코드를 직접 적으면 돼요 (예: "41135 정자동").
GU = {"종로구": "11110", "중구": "11140", "용산구": "11170", "성동구": "11200", "광진구": "11215",
      "동대문구": "11230", "중랑구": "11260", "성북구": "11290", "강북구": "11305", "도봉구": "11320",
      "노원구": "11350", "은평구": "11380", "서대문구": "11410", "마포구": "11440", "양천구": "11470",
      "강서구": "11500", "구로구": "11530", "금천구": "11545", "영등포구": "11560", "동작구": "11590",
      "관악구": "11620", "서초구": "11650", "강남구": "11680", "송파구": "11710", "강동구": "11740"}

# 응답 태그 이름이 한글/영문 어느 쪽이든 읽도록 후보를 모두 적어 둠
FIELDS = {
    "name": ["aptNm", "offiNm", "mhouseNm", "아파트", "단지", "연립다세대", "건물명"],
    "dong": ["umdNm", "법정동"],
    "amount": ["dealAmount", "거래금액"],
    "area": ["excluUseAr", "전용면적"],
    "floor": ["floor", "층"],
    "year": ["dealYear", "년"],
    "month": ["dealMonth", "월"],
    "day": ["dealDay", "일"],
    "build": ["buildYear", "건축년도"],
    "jibun": ["jibun", "지번"],
    "deposit": ["deposit"],            # 전월세: 보증금(만원)
    "rent": ["monthlyRent"],           # 전월세: 월세(만원, 전세면 0)
    "ctype": ["contractType"],         # 전월세: 신규 / 갱신
    "cancel": ["cdealDay", "cdealType"],  # 값이 있으면 계약 해제(취소)된 거래 → 가격 계산에서 제외
}


class ApiError(Exception):
    pass


def load_key():
    """(키, 어디서 읽었는지) 반환. 없으면 ('', '')."""
    v = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if v:
        return urllib.parse.unquote(v), "환경변수"
    for path in (os.path.expanduser("~/.chogasamgan.env"), os.path.join(BASE, ".env")):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("DATA_GO_KR_KEY="):
                        v = line.split("=", 1)[1].strip().strip("'\"")
                        if v:
                            # 포털의 'Encoding 키'를 붙여넣었어도 동작하도록 한 번 풀어 둠
                            return urllib.parse.unquote(v), path
        except OSError:
            continue
    return "", ""


def pick(el, names):
    for n in names:
        t = el.findtext(n)
        if t is not None and t.strip():
            return t.strip()
    return ""


def to_int(s):
    try:
        return int(s.replace(",", "").strip())
    except (ValueError, AttributeError):
        return 0


def to_float(s):
    try:
        return float(s)
    except (ValueError, TypeError):
        return 0.0


def call_api(url, key, lawd, ymd):
    qs = urllib.parse.urlencode({
        "serviceKey": key, "LAWD_CD": lawd, "DEAL_YMD": ymd,
        "pageNo": 1, "numOfRows": 1000,
    })
    req = urllib.request.Request(url + "?" + qs, headers={"User-Agent": "chogasamgan-local/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise ApiError("인증 실패(HTTP %s): 키가 틀렸거나, 이 API의 활용신청이 아직 승인·반영되지 않았을 수 있어요. "
                           "승인 직후엔 반영까지 시간이 걸릴 수 있습니다." % e.code)
        if e.code == 404:
            raise ApiError("HTTP 404: 호출 주소가 맞지 않아요. 공공데이터포털 상세 페이지의 호출 주소를 server.py의 ENDPOINTS에 넣어 주세요.")
        raise ApiError("HTTP %s" % e.code)
    except urllib.error.URLError as e:
        raise ApiError("인터넷 연결 실패: %s" % e.reason)
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise ApiError("응답을 읽지 못했어요: " + body[:120].decode("utf-8", "replace"))
    # 포털 공통 오류 형태
    err = root.findtext(".//errMsg") or root.findtext(".//returnAuthMsg")
    if err:
        raise ApiError("%s (%s)" % (err, root.findtext(".//returnReasonCode") or "코드 없음"))
    code = (root.findtext(".//resultCode") or "").strip()
    if code and code not in ("00", "000"):
        raise ApiError("%s (코드 %s)" % (root.findtext(".//resultMsg") or "오류", code))
    return root.findall(".//item")


def fetch_trades(kind, lawd, months, rent=False):
    key, _ = load_key()
    if not key:
        raise ApiError("NO_KEY")
    today = date.today()
    out, tags, used = [], [], None
    for i in range(months):
        y, m = today.year, today.month - i
        while m <= 0:
            y, m = y - 1, m + 12
        ymd = "%04d%02d" % (y, m)
        items, last_err = None, None
        for url in ([used] if used else (ENDPOINTS_RENT if rent else ENDPOINTS)[kind]):
            try:
                items = call_api(url, key, lawd, ymd)
                used = url
                break
            except ApiError as e:
                last_err = e
        if items is None:
            if i == 0:
                raise last_err  # 첫 달부터 실패하면 설정 문제이므로 바로 알림
            continue
        for it in items:
            if not tags:
                tags = [c.tag for c in it]
            row = {f: pick(it, c) for f, c in FIELDS.items()}
            if row["cancel"]:
                continue
            out.append(row)
    rows = []
    for r in out:
        rows.append({
            "name": r["name"], "dong": r["dong"], "jibun": r["jibun"],
            "amount": to_int(r["amount"]), "area": to_float(r["area"]),
            "floor": r["floor"], "build": r["build"],
            "deposit": to_int(r["deposit"]), "monthly": to_int(r["rent"]), "ctype": r["ctype"],
            "date": "%s-%02d-%02d" % (r["year"], to_int(r["month"]), to_int(r["day"])),
        })
    rows.sort(key=lambda x: x["date"], reverse=True)
    return rows, tags


def narrow(rows, dong_t, name_t):
    """동 이름 → 건물 이름 순으로 좁힘. (좁혀진 목록, 단계) 단계: 'name' | 'dong' | 'area'"""
    level = "area"
    if dong_t:
        by_dong = [r for r in rows if any(r["dong"].startswith(t) or t.startswith(r["dong"]) for t in dong_t)]
        if by_dong:
            rows, level = by_dong, "dong"
    by_name = [r for r in rows if any(t in r["name"] for t in name_t)] if name_t else []
    if by_name:
        return by_name, "name"
    return rows, level


# ── 건축물대장 (국토교통부 건축HUB 건축물대장정보 서비스) ──
HUB_TITLE = "https://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo"
_BJDONG = None
KIND_USE = {"apt": "공동주택", "offi": "업무시설", "rh": "공동주택"}  # 건물 종류별로 대장에서 기대하는 주 용도


def bjdong_code(sigungu, dong):
    """동 이름 → 법정동코드 뒤 5자리. 표(bjdong.json)는 행정안전부 행정표준코드관리시스템 '법정동코드 전체자료'에서 만든 것."""
    global _BJDONG
    if _BJDONG is None:
        try:
            with open(os.path.join(BASE, "bjdong.json"), encoding="utf-8") as f:
                _BJDONG = json.load(f)
        except (OSError, ValueError):
            _BJDONG = {}
    return _BJDONG.get(sigungu, {}).get(dong, "")


class _Skip(Exception):
    pass


def ledger_for(lawd, row, kind=""):
    """실거래 한 건의 번지로 건축물대장 표제부를 찾음. (결과 또는 None, 안내문 또는 None)"""
    key, _ = load_key()
    bj = bjdong_code(lawd, row["dong"])
    if not bj:
        return None, "건축물대장: '%s'의 법정동코드를 표에서 찾지 못했어요." % row["dong"]
    m = re.match(r"\s*(산)?\s*(\d+)(?:-(\d+))?", row["jibun"] or "")
    if not m:
        return None, "건축물대장: 실거래 자료에 번지가 없어 찾지 못했어요."
    qs = urllib.parse.urlencode({
        "serviceKey": key, "sigunguCd": lawd, "bjdongCd": bj, "platGbCd": "1" if m.group(1) else "0",
        "bun": m.group(2).zfill(4), "ji": (m.group(3) or "0").zfill(4), "numOfRows": 100, "pageNo": 1,
    })
    req = urllib.request.Request(HUB_TITLE + "?" + qs, headers={"User-Agent": "chogasamgan-local/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            root = ET.fromstring(r.read())
    except urllib.error.HTTPError as e:
        raise ApiError("건축HUB 인증 실패(HTTP %s): 활용신청 승인 여부를 확인해 주세요." % e.code if e.code in (401, 403)
                       else "건축HUB HTTP %s" % e.code)
    except (urllib.error.URLError, ET.ParseError) as e:
        raise ApiError("건축HUB 응답을 받지 못했어요")
    code = (root.findtext(".//resultCode") or "").strip()
    if code and code not in ("00", "000"):
        raise ApiError("건축HUB: %s (코드 %s)" % (root.findtext(".//resultMsg") or "오류", code))
    items = [{c.tag: (c.text or "").strip() for c in it} for it in root.findall(".//item")]
    if not items:
        return None, "건축물대장: 이 번지(%s)의 표제부를 찾지 못했어요." % row["jibun"]
    nm = row["name"]
    to_i = lambda v: int(v) if v and v.isdigit() else None
    same = [i for i in items if nm and (nm in i.get("bldNm", "") or nm in i.get("dongNm", ""))]
    pool = same or items
    # 건물 종류에 맞는 용도의 주건축물을 우선 (예: 아파트인데 '상가' 동이 대표로 뽑히지 않게)
    pref = KIND_USE.get(kind, "")
    main = [i for i in pool if i.get("mainAtchGbCd", "0") == "0"] or pool  # 부속건물보다 주건축물 우선
    cand = ([i for i in main if pref and i.get("mainPurpsCdNm") == pref] or [i for i in pool if pref and i.get("mainPurpsCdNm") == pref] or main)
    b = max(cand, key=lambda i: (to_i(i.get("hhldCnt")) or 0, to_i(i.get("grndFlrCnt")) or 0))
    years = sorted(int(i["useAprDay"][:4]) for i in cand if len(i.get("useAprDay", "")) == 8 and i["useAprDay"].isdigit())
    note = None
    if len(cand) > 1:
        rng = ("사용승인 %d~%d년" % (years[0], years[-1])) if years and years[0] != years[-1] else ""
        note = "건축물대장: 이 번지에 같은 용도의 건물이 %d동 있어요. 세대수가 가장 많은 동을 보여줘요%s." % (
            len(cand), " (" + rng + ")" if rng else "")
        if not same:
            note += " 건물 이름이 대장과 달라 이름으로는 구분하지 못했어요."
    day = b.get("useAprDay", "")
    day_fmt = "%s-%s-%s" % (day[:4], day[4:6], day[6:]) if len(day) == 8 and day.isdigit() else ""
    return {"year": to_i(day[:4]), "useAprDay": day_fmt, "floors": to_i(b.get("grndFlrCnt")),
            "ugrnd": to_i(b.get("ugrndFlrCnt")), "use": b.get("mainPurpsCdNm", ""), "useEtc": b.get("etcPurps", ""),
            "struct": b.get("strctCdNm", ""), "hhld": to_i(b.get("hhldCnt")), "name": b.get("bldNm", ""),
            "addr": b.get("platPlc", ""), "violation": None, "source": "건축HUB",
            "count": len(cand), "yearMin": years[0] if years else None, "yearMax": years[-1] if years else None}, note


def by_area(rows, area):
    """전용면적이 입력됐으면 비슷한 크기(±max(3㎡, 12%))만 남김. (목록, 허용오차, 적용여부)"""
    if not area or area <= 0:
        return rows, 0, False
    tol = max(3.0, area * 0.12)
    hit = [r for r in rows if r["area"] and abs(r["area"] - area) <= tol]
    return (hit, tol, True) if hit else (rows, tol, False)


def short_err(e):
    return str(e).split(":")[0].split("(")[0].strip() or "알 수 없는 오류"


def public_data(addr, type_label, area=0.0):
    """앱의 '공공데이터 불러오기'가 기대하는 모양으로 답함. 매매 + 전월세(건축물대장은 아직 None).
    한쪽 API가 실패해도 다른 쪽 결과는 보여 줌."""
    kind = KIND_BY_LABEL.get(type_label)  # 원룸·단독주택 등은 None → 실거래가는 건너뛰고 건축물대장만 조회
    tokens = addr.replace(",", " ").split()
    # 번지(지번): 372, 372-10, 산12-3 모양. 5자리 숫자만 있는 것은 법정동코드로 봄
    jibun_tok = next((t for t in tokens if re.fullmatch(r"산?\d+(-\d+)?", t) and not (t.isdigit() and len(t) == 5)), "")
    dong_all = [t for t in tokens if len(t) >= 2 and t[-1] in "동가리" and not t[0].isdigit()]
    lawd = next((GU[t] for t in tokens if t in GU), "") or next((t for t in tokens if t.isdigit() and len(t) == 5), "")
    if not lawd:  # 서울 밖: 동 이름이 전국에서 하나뿐이면 그 시군구로 봄 (예: 야탑동 → 성남 분당구)
        bjdong_code("", "")  # 표 불러오기
        hits = {sg for sg, dm in (_BJDONG or {}).items() for d in dong_all if d in dm}
        if len(hits) == 1:
            lawd = hits.pop()
    if not lawd:
        raise ApiError("주소에서 지역을 정하지 못했어요. 서울은 구 이름(예: 성동구), 그 밖은 법정동코드 5자리를 주소에 함께 적어 주세요. "
                       "(같은 이름의 동이 여러 지역에 있으면 구분이 안 돼요)")
    if not kind and not jibun_tok:
        raise ApiError("실거래가는 아파트·오피스텔·빌라(연립다세대)만 조회돼요. 원룸·단독주택은 주소에 번지(예: 야탑동 372-10)를 적으면 건축물대장만 찾아 드려요.")
    used = {t for t in tokens if t in GU or t.isdigit() or t == jibun_tok or t in ("서울", "서울시", "서울특별시")}
    dong_t = [t for t in tokens if t not in used and len(t) >= 2 and t[-1] in "동가리" and not t[0].isdigit()]
    name_t = [t for t in tokens if t not in used and t not in dong_t and len(t) >= 2 and t[-1] not in "시도구"]
    notes, tags, errs = [], [], {}
    pick_row = None  # 건물 이름까지 맞은 거래 → 번지로 건축물대장 조회에 사용

    # ── 매매 ──
    sales, avg = [], None
    if not kind:
        notes.append("매매·전월세 실거래가는 아파트·오피스텔·빌라만 조회돼요. 이 집은 건축물대장만 찾았어요.")
    try:
        if not kind:
            raise _Skip()
        rows, tags = fetch_trades(kind, lawd, 6)
        rows, lv = narrow(rows, dong_t, name_t)
        if lv == "name" and rows:
            pick_row = rows[0]
        rows, tol, ok = by_area(rows, area)
        if area > 0:
            notes.append("매매: 전용 %g㎡ 기준 ±%g㎡ 크기의 거래만 반영했어요." % (area, round(tol, 1)) if ok else
                         "매매: 비슷한 크기(전용 %g㎡ ±%g㎡)의 거래가 없어 면적 구분 없이 보여줘요." % (area, round(tol, 1)))
        if lv != "name":
            notes.append("매매: 건물 이름까지 맞는 거래를 찾지 못해 같은 지역의 최근 거래를 보여줘요. 이 집의 가격이 아닐 수 있어요. "
                         "주소에 건물명(예: 성수동1가 ○○오피스텔)을 함께 적으면 더 정확해요.")
        if rows:
            sales = [{"ym": r["date"][:7], "floor": r["floor"] or "-", "area": round(r["area"]),
                      "price": r["amount"], "name": r["name"], "dong": r["dong"]} for r in rows[:3]]
            avg = int(round(sum(x["price"] for x in sales) / len(sales)))
            if len(sales) < 3:
                notes.append("매매: 조건에 맞는 거래가 %d건뿐이라 평균을 믿기 어려워요. 참고만 하세요." % len(sales))
        else:
            notes.append("매매: 최근 6개월 동안 조건에 맞는 거래가 없어요.")
    except _Skip:
        pass
    except ApiError as e:
        if str(e) == "NO_KEY":
            raise
        errs["sales"] = e
        notes.append("매매 실거래가를 가져오지 못했어요: " + short_err(e) + " (이 API의 활용신청 승인 여부를 확인해 주세요)")

    # ── 전월세 ──
    rent = None
    try:
        if not kind:
            raise _Skip()
        rrows, _ = fetch_trades(kind, lawd, 6, rent=True)
        rrows, lv = narrow(rrows, dong_t, name_t)
        if lv == "name" and rrows and not pick_row:
            pick_row = rrows[0]
        rrows, tol, ok = by_area(rrows, area)
        if area > 0:
            notes.append("전월세: 전용 %g㎡ 기준 ±%g㎡ 크기의 거래만 평균에 반영했어요." % (area, round(tol, 1)) if ok else
                         "전월세: 비슷한 크기(전용 %g㎡ ±%g㎡)의 거래가 없어 면적 구분 없이 평균을 냈어요." % (area, round(tol, 1)))
        if lv != "name":
            notes.append("전월세: 건물 이름까지 맞는 거래가 없어 같은 지역 거래의 평균이에요. 이 집과 다를 수 있어요.")
        # 갱신 계약은 예전 조건이 섞이므로 신규 계약을 우선 사용
        pool = [r for r in rrows if r["ctype"] == "신규"] or rrows
        pool = pool[:12]
        wol = [r for r in pool if r["monthly"] > 0]
        jeon = [r for r in pool if r["monthly"] == 0 and r["deposit"] > 0]
        rd = lambda v: int(round(v / 100.0) * 100)
        if wol or jeon:
            rent = {
                "deposit": rd(sum(r["deposit"] for r in wol) / len(wol)) if wol else None,
                "monthly": round(sum(r["monthly"] for r in wol) / len(wol), 1) if wol else None,
                "n": len(wol),
                "jeonse": rd(sum(r["deposit"] for r in jeon) / len(jeon)) if jeon else None,
                "jeonseN": len(jeon),
            }
            small = [n for n, c in (("월세", len(wol)), ("전세", len(jeon))) if 0 < c < 3]
            if small:
                notes.append("전월세: %s 거래가 3건 미만이라 평균을 믿기 어려워요. 참고만 하세요." % "·".join(small))
        else:
            notes.append("전월세: 최근 6개월 동안 조건에 맞는 거래가 없어요.")
    except _Skip:
        pass
    except ApiError as e:
        if str(e) == "NO_KEY":
            raise
        errs["rent"] = e
        notes.append("전월세 실거래가를 가져오지 못했어요: " + short_err(e))

    # ── 건축물대장 ──
    ledger = None
    lrow = None
    if jibun_tok and dong_t:  # 번지를 직접 적었으면 그걸 우선 사용
        lrow = {"dong": dong_t[0], "jibun": jibun_tok, "name": " ".join(name_t)}
    elif pick_row:
        lrow = pick_row
    if lrow:
        try:
            ledger, lnote = ledger_for(lawd, lrow, kind or "")
            if lnote:
                notes.append(lnote)
        except ApiError as e:
            notes.append("건축물대장을 가져오지 못했어요: " + short_err(e))
    else:
        notes.append("건축물대장: 번지를 알아야 찾을 수 있어요. 주소에 번지(예: 성수동1가 685-1)를 적거나, 건물·단지 이름까지 맞는 거래가 있어야 해요.")

    if kind and len(errs) == 2:
        raise errs["sales"]
    return {"sample": False, "sales": sales, "salesAvg": avg, "rent": rent, "ledger": ledger,
            "notes": notes, "tags": tags}


IMG_MAX = 8 * 1024 * 1024  # 사진 1장 최대 8MB


# ── 길찾기: 카카오(주소→좌표, 가까운 역·정류장) + ODsay(대중교통 소요 시간) ──
def env_value(name):
    """환경변수 또는 ~/.chogasamgan.env 에서 값 읽기 (값은 화면에 찍지 않음)"""
    v = os.environ.get(name, "").strip()
    if v:
        return v
    for path in (os.path.expanduser("~/.chogasamgan.env"), os.path.join(BASE, ".env")):
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith(name + "="):
                        v = line.split("=", 1)[1].strip().strip("'\"")
                        if v:
                            return v
        except OSError:
            continue
    return ""


def http_json(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def kakao(path, **params):
    key = env_value("KAKAO_REST_KEY")
    if not key:
        raise ApiError("NO_KAKAO_KEY")
    url = "https://dapi.kakao.com/v2/local/%s?%s" % (path, urllib.parse.urlencode(params))
    try:
        return http_json(url, {"Authorization": "KakaoAK " + key})
    except urllib.error.HTTPError as e:
        raise ApiError("카카오 응답 오류(%s) - 키 또는 '카카오맵 사용 설정'을 확인하세요" % e.code)
    except Exception as e:
        raise ApiError("카카오에 연결하지 못했어요: " + short_err(e))


def geocode(query, near=None):
    """주소·장소명 → (x, y, 이름). 못 찾으면 None. 주소로 먼저, 안 되면 장소명 검색."""
    query = (query or "").strip()
    if not query:
        return None
    d = kakao("search/address.json", query=query, size=1)
    if d.get("documents"):
        a = d["documents"][0]
        return float(a["x"]), float(a["y"]), a.get("address_name") or query
    kw = {"query": query, "size": 1}
    if near:
        kw.update(x=near[0], y=near[1], sort="accuracy")
    d = kakao("search/keyword.json", **kw)
    if d.get("documents"):
        a = d["documents"][0]
        return float(a["x"]), float(a["y"]), a.get("place_name") or query
    return None


_route_cache = {}
_odsay_calls = {"day": "", "n": 0}
ODSAY_DAILY_LIMIT = 25  # 무료(Basic)는 하루 30회라서 5회 여유를 둠


def odsay_get(path, **params):
    """ODsay 호출 공통. Referer를 localhost로 보내 'URI 플랫폼(localhost)' 인증이 되게 함"""
    key = env_value("ODSAY_KEY")
    if not key:
        raise ApiError("NO_ODSAY_KEY")
    today = date.today().isoformat()
    if _odsay_calls["day"] != today:
        _odsay_calls.update(day=today, n=0)
    if _odsay_calls["n"] >= ODSAY_DAILY_LIMIT:
        raise ApiError("오늘 ODsay 무료 호출 한도에 가까워 멈췄어요(내일 다시 시도)")
    _odsay_calls["n"] += 1
    params["apiKey"] = key
    url = "https://api.odsay.com/v1/api/%s?%s" % (path, urllib.parse.urlencode(params))
    try:
        d = http_json(url, {"Referer": "http://localhost"})
    except Exception as e:
        raise ApiError("ODsay에 연결하지 못했어요: " + short_err(e))
    if "error" in d:
        er = d["error"]
        er = er[0] if isinstance(er, list) and er else er
        msg = (er.get("msg") or er.get("message") or "") if isinstance(er, dict) else str(er)
        raise ApiError("ODsay: " + (msg or "조회 실패")[:80])
    return d


def odsay_minutes(sx, sy, ex, ey):
    ck = ("odsay", round(sx, 4), round(sy, 4), round(ex, 4), round(ey, 4))
    if ck in _route_cache:
        return _route_cache[ck]
    d = odsay_get("searchPubTransPathT", SX=sx, SY=sy, EX=ex, EY=ey)
    paths = (d.get("result") or {}).get("path") or []
    if not paths:
        raise ApiError("대중교통 경로를 찾지 못했어요")
    best = min(paths, key=lambda p: p["info"]["totalTime"])
    out = {"min": int(best["info"]["totalTime"]), "pay": best["info"].get("payment"),
           "transfer": best["info"].get("busTransitCount", 0) + best["info"].get("subwayTransitCount", 0) - 1}
    _route_cache[ck] = out
    return out


def meters(x1, y1, x2, y2):
    """두 좌표(경도,위도) 사이 직선거리(m)"""
    import math
    r = 6371000.0
    p1, p2 = math.radians(float(y1)), math.radians(float(y2))
    dp, dl = p2 - p1, math.radians(float(x2) - float(x1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def route_info(addr, name, places):
    ck = ("route", addr, name, tuple(places[:3]))
    if ck in _route_cache:
        return _route_cache[ck]
    res = _route_info(addr, name, places)
    if not res.get("busError") and not any("error" in c for c in res["commutes"]):
        _route_cache[ck] = res
    return res


def _route_info(addr, name, places):
    org = geocode(addr) or (geocode(name) if name else None)
    if not org:
        raise ApiError("집 주소를 지도에서 찾지 못했어요. 동과 번지까지 적었는지 확인해 주세요")
    x, y, found = org
    res = {"origin": found, "subway": None, "bus": None, "commutes": []}
    d = kakao("search/category.json", category_group_code="SW8", x=x, y=y, radius=2000, sort="distance", size=1)
    if d.get("documents"):
        a = d["documents"][0]
        res["subway"] = {"name": a["place_name"], "dist": int(a["distance"])}
    try:  # 카카오 지도에는 버스정류장이 없어서 ODsay의 '주변 정류장'을 씀 (호출 1회)
        d = odsay_get("pointSearch", x=x, y=y, radius=700, stationClass=1)
        st = (d.get("result") or {}).get("station") or []
        st = [t for t in st if not t.get("nonstopStation")]
        if st:
            a = min(st, key=lambda t: meters(x, y, t["x"], t["y"]))
            res["bus"] = {"name": a.get("stationName", ""), "dist": int(meters(x, y, a["x"], a["y"]))}
    except ApiError as e:
        res["busError"] = str(e)
    for p in places[:3]:
        item = {"place": p}
        try:
            dst = geocode(p, near=(x, y))
            if not dst:
                raise ApiError("장소를 지도에서 찾지 못했어요")
            item["found"] = dst[2]
            item.update(odsay_minutes(x, y, dst[0], dst[1]))
        except ApiError as e:
            item["error"] = str(e)
        res["commutes"].append(item)
    return res


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # 다른 주소로 새는 것 방지
        return None


def fetch_image(url):
    """매물 사진 주소를 서버가 대신 내려받아요(브라우저는 사이트 보안 때문에 직접 못 받는 경우가 많음).
    안전장치: https만, 공개 인터넷 주소만(내 컴퓨터·사내망 주소 차단), 이미지 파일만, 크기 제한."""
    import ipaddress
    import socket
    p = urllib.parse.urlparse(url)
    if p.scheme != "https" or not p.hostname:
        raise ValueError("https 주소만 가능해요")
    for info in socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise ValueError("공개 인터넷 주소가 아니에요")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*"})
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=15) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/") or ctype == "image/svg+xml":
            raise ValueError("이미지 파일이 아니에요")
        data = r.read(IMG_MAX + 1)
    if len(data) > IMG_MAX:
        raise ValueError("사진이 너무 커요")
    return ctype, data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # 키가 주소창에 찍히지 않도록 로그는 간단히
        sys.stderr.write("[서버] %s\n" % (fmt % args if args else fmt).split("serviceKey")[0])

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/api/status":
            key, src = load_key()
            return self.send_json({"keyReady": bool(key), "source": src,
                                   "kakaoReady": bool(env_value("KAKAO_REST_KEY")),
                                   "odsayReady": bool(env_value("ODSAY_KEY"))})
        if u.path == "/api/public-data":
            addr = (q.get("addr") or [""])[0].strip()
            type_label = (q.get("type") or [""])[0].strip()
            try:
                try:
                    area = float((q.get("area") or ["0"])[0])
                except ValueError:
                    area = 0.0
                return self.send_json(public_data(addr, type_label, area))
            except ApiError as e:
                if str(e) == "NO_KEY":
                    return self.send_json({"error": "NO_KEY"}, 400)
                return self.send_json({"error": str(e)}, 502)
        if u.path == "/api/route":
            addr = (q.get("addr") or [""])[0].strip()
            name = (q.get("name") or [""])[0].strip()
            places = [x.strip() for x in (q.get("places") or [""])[0].split("|") if x.strip()]
            try:
                return self.send_json(route_info(addr, name, places))
            except ApiError as e:
                code = str(e)
                if code == "NO_KAKAO_KEY":
                    return self.send_json({"error": "카카오 키(KAKAO_REST_KEY)가 설정되지 않았어요"}, 400)
                return self.send_json({"error": code}, 502)
        if u.path == "/api/img":
            try:
                ctype, data = fetch_image((q.get("u") or [""])[0])
            except Exception as e:
                return self.send_json({"error": "사진을 가져오지 못했어요: %s" % str(e)[:80]}, 502)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path in ("/", "/index.html", "/" + PAGE):
            try:
                with open(os.path.join(BASE, PAGE), "rb") as f:
                    data = f.read()
            except OSError:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)  # 그 외 파일(.env 등)은 절대 내주지 않음


if __name__ == "__main__":
    key, src = load_key()
    server = None
    for port in range(PORT, PORT + 20):  # 8765가 이미 쓰이면 다음 번호를 시도
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if server is None:
        sys.exit("사용 가능한 포트를 찾지 못했어요. 다른 서버를 끄고 다시 실행해 주세요.")
    print("초가삼간 서버 시작 → 브라우저에서 http://localhost:%d 를 여세요" % port)
    print("국토부 키:", ("읽음 (%s)" % src) if key else "없음 - 실거래가 조회는 키 설정 후 가능")
    print("끄려면 Ctrl+C")
    server.serve_forever()
