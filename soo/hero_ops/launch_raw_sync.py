"""발매 예정 리스트(콘텐츠·리테일 상품운영 발매 관리 시트)의 RAW 탭 두 개를 작업의뢰에서 자동으로 채운다.

배경(사용자·양도원님 확인 2026-12-03): '[발매 요청]' 탭은 품번만 넣으면 입고 예정일·제품명·담당자 등을 RAW 탭에서
XLOOKUP 으로 끌어온다. RAW 탭은 운영이 처음 한 번 값으로 붙여넣고, 이후 일정이 바뀔 때마다 **콘텐츠가 손으로 한 칸씩**
고쳐 왔다 → 11/27·12/2 발매일 변경이 빠진 채 멈춰 있었고 27SS 는 25줄뿐이었다.

  '작업용_26f/w ver.'    ← 26FW·27SS 작업의뢰 '발매1'  (품번 1줄로 접음 — 27SS 발매1 은 12/10부터 컬러 줄 · 발매일·촬샘·입고 일정)
  '작업용_26f/w ver.(2)' ← 26FW·27SS 작업의뢰 '기획시트' (품번×컬러 1줄 · DS/MD/SC 담당)

★열은 라벨로 맞춘다([[CLAUDE 1-1]]) — 두 시즌 발매1 의 열 배치가 다르다(26FW '요청'·'bizest재고', 27SS '실 입고일' 2번).
  같은 라벨이 여러 번이면 **나온 순서끼리** 짝짓는다(예정일 1번째=촬샘, 2번째=상품).
★원천에 없는 행은 지우지 않는다(보충 [[CLAUDE 1-5-1]]) — 콘텐츠가 탭 아래에 손으로 붙인 홈&프로덕트·제주 컬래버 등
  46품번을 [발매 요청] 이 32개 참조 중. 기존 탭에서 원천에 없는 키의 행은 그대로 뒤에 붙인다.
★헤더(1~7행 / (2)는 1~5행)·합계행·라벨 없는 오른쪽 열은 건드리지 않는다. 라벨 있는 열 범위만 다시 쓴다.
★기본 드라이런. --apply 때만 쓰고, 쓰기 전 현재 값을 JSON 으로 백업한다([[CLAUDE 1-7]]).
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
import re
from pathlib import Path

from soo.auth import build_services, get_credentials
from soo.hero_ops import launch_sources, work_req

HERO = Path(__file__).resolve().parents[2]
SHEET_ID = "1HLvSXgB-wqjl8QIyZf9tDEp__q9HIQTlEtO6fHj7LSI"      # 발매 예정 리스트(원본, 리테일 상품운영)
COPY_ID = "1rRBEXqD26VXeNciGL0Hz-5c3Y9ImEyFn-GiF1Lg8veI"       # 콘텐츠팀 이관본(12/11 사본) — 탭 ID 는 사본도 같다
# ★12/15 원본 쓰기 중단(사용자 지시 "그 시트 자체에 자동화를 끊자, 나중에 재개") — 리테일(정유나님) 문의:
#   '작업용_26f/w ver.' 예약여부가 계속 지워진다. 매시 동기화가 라벨 열 전체를 발매1 로 덮어 손입력이 사라지는 구조.
#   재개하려면 원본을 다시 넣되, 손입력 열(예약여부 등)은 덮지 않게 고친 뒤에.
TARGETS = ((COPY_ID, "이관본"),)
PLAN_TAB = (1485253575, "[자동] 발매1_품번별")      # (sheetId, 이름) — ID 로 찾는다. 12/16 이관본 개명(구 '작업용_26f/w ver.')
SKU_TAB = (1995254022, "[자동] 기획시트_컬러별")   # 구 '작업용_26f/w ver.(2)'
DETAIL_TAB = (507381627, "[자동] 발매1_컬러별")   # 이관본에만 있는 탭(구 '컬러 상세') — ID 로 찾는다(12/16 탭 개명). 원본엔 없어 건너뜀
# 세부 라벨 6행(묶음 5행) · 7행부터 데이터. (12/11 까지 8행으로 잡아 7행 MMFCTAD50 낡은 줄이 남아 [발매 요청] 첫 매치가 됐다)
PLAN_HDR, PLAN_DATA = 6, 7
SKU_HDR, SKU_DATA = 5, 6
# 대상 라벨 → 원천에서 같은 뜻의 라벨(공백 제거 비교). 순서 짝짓기는 '대표 라벨' 기준으로 센다.
SYN = {"상품명": ("상품명", "스타일명"), "입고예정일": "예정일", "예약여부": "예발여부", "실입고→발매": ("실입고→발매", "상품입고→발매"),
       "테마": ("테마", "히어로"), "히어로": ("히어로", "히어로핵심상품")}   # 26FW 발매1 은 테마 자리에 히어로(MAIN/SUB)
VALUE_FIX = {"예약여부": {"예발": "예약"}}   # 기존 탭 표기(예약 109칸) 유지 — [발매 요청] 수식은 둘 다 받는다
STYLE_RE = re.compile(r"[A-Z0-9]{9}")
MIN_ROWS = {"발매1": 1, "기획": 1}      # 새 시즌은 몇 줄부터 시작한다 — 반쯤 읽힘은 직전 줄 수의 절반 미만으로 잡는다(launch_sources)
BACKUP_DIR = HERO / "backups"


def _n(x) -> str:
    return re.sub(r"\s+", "", str(x or ""))


def _tab_name(sheets, sid_name: tuple[int, str], sheet_id: str = SHEET_ID) -> str:
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(sheetId,title)").execute()
    for s in meta["sheets"]:
        if s["properties"]["sheetId"] == sid_name[0]:
            return s["properties"]["title"]
    raise RuntimeError(f"탭 {sid_name} 없음 — 이름·ID 둘 다 못 찾음")


def _keys(labels: list[str]) -> list[tuple[str, int]]:
    """라벨 목록 → (정규화 라벨, 같은 라벨 중 몇 번째) — 빈 라벨은 ('', -1)."""
    seen = collections.Counter()
    out = []
    for lb in labels:
        k = _n(lb)
        if not k:
            out.append(("", -1))
            continue
        out.append((k, seen[k]))
        seen[k] += 1
    return out


def col_map(target: list[str], source: list[str]) -> dict[int, int]:
    """대상 열 j → 원천 열 i. 대상 라벨을 원천 라벨(동의어 포함)과 '같은 라벨 n번째'끼리 짝짓는다."""
    src = collections.defaultdict(list)
    for i, lb in enumerate(source):
        if _n(lb):
            src[_n(lb)].append(i)
    occ = collections.Counter()
    out = {}
    for j, lb in enumerate(target):
        k = _n(lb)
        if not k:
            continue
        cands = SYN.get(k, k)
        cands = (cands,) if isinstance(cands, str) else cands
        # 대상 쪽 순번은 '원천에서 찾을 이름' 기준으로 센다(예정일·입고 예정일 → 둘 다 '예정일' 0번·1번)
        base = _n(cands[0])
        n = occ[base]
        occ[base] += 1
        for c in cands:
            if len(src.get(_n(c), [])) > n:
                out[j] = src[_n(c)][n]
                break
    return out


def _hdr_row(grid, must: tuple[str, ...], within: int = 15) -> int:
    for i, r in enumerate(grid[:within]):
        cells = {_n(x) for x in r}
        if all(_n(m) in cells for m in must):
            return i
    raise ValueError(f"헤더({must}) 못 찾음")


def build_plan_rows(grids: dict, target_hdr: list[str]) -> tuple[list[list[str]], dict]:
    rows, info = [], {}
    for season in launch_sources.seasons_of(grids):
        g = grids[(season, "발매1")]
        hi = _hdr_row(g, ("발매일", "스타일넘버"))
        m = col_map(target_hdr, g[hi])
        key_j = next(j for j, lb in enumerate(target_hdr) if _n(lb) == "스타일넘버")
        n = 0
        for r in g[hi + 1:]:
            sty = str(r[m[key_j]]).strip() if m[key_j] < len(r) else ""
            if not STYLE_RE.fullmatch(sty):
                continue                                   # 합계행('필터용')·빈 행·오타('ㄹ')
            row = [(str(r[m[j]]).strip() if j in m and m[j] < len(r) else "") for j in range(len(target_hdr))]
            for j, lb in enumerate(target_hdr):
                row[j] = VALUE_FIX.get(_n(lb), {}).get(row[j], row[j])
            rows.append(row + [season])                    # 시즌 꼬리 — collapse_style 이 떼어 낸다
            n += 1
        if n < MIN_ROWS["발매1"]:
            raise RuntimeError(f"[{season}] 발매1 {n}행 < {MIN_ROWS['발매1']} — 반쯤 읽은 것으로 보고 쓰지 않는다")
        info[season] = {"rows": n, "map": {target_hdr[j]: g[hi][i] for j, i in sorted(m.items())},
                        "unmapped": [target_hdr[j] for j in range(len(target_hdr)) if _n(target_hdr[j]) and j not in m]}
    info["_season_of"] = {}                               # 품번 → RAW 가 고른 시즌(컬러 상세 조회키용, 출력 전 뗀다)
    rows, info["collapse"] = collapse_style(rows, target_hdr, seasons_out=info["_season_of"])
    gj = next((j for j, lb in enumerate(target_hdr) if _n(lb) == "성별"), None)
    if gj is not None:                                     # 이관본만 — 콘텐츠 실무 요청 '성별 필터'(12/11 양도원님)
        gm = gender_map(grids)
        for r in rows:
            r[gj] = gender_of(r[key_j], gm)
        info["성별"] = dict(collections.Counter(r[gj] or "(빈칸)" for r in rows))
    return rows, info


GENDER_OK = ("남성", "여성", "키즈", "공용")
GENDER_PREFIX = {"MM": "남성", "MW": "여성", "MK": "키즈"}


def gender_map(grids: dict) -> dict[str, str]:
    """품번 → 기획시트 '판매 성별'(컬러 줄 다수결). 발매1 '성별구분'은 구분='제품'일 때만 이 열을 끌어온다 — 원천은 기획시트."""
    cnt: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    home: set[str] = set()
    for season in launch_sources.seasons_of(grids):
        g = grids[(season, "기획")]
        hi = _hdr_row(g, ("신품번 + SKU", "DS", "MD", "SC"))
        sk = next(i for i, x in enumerate(g[hi]) if _n(x) == "신품번+SKU")
        gj = next((i for i, x in enumerate(g[hi]) if _n(x) == "판매성별"), None)
        if gj is None:
            print(f"[raw] {season} 기획시트에 '판매 성별' 라벨 없음 — 품번 앞자리로만 채운다")
            continue
        tj = next((i for i, x in enumerate(g[hi]) if _n(x) == "팀구분"), None)
        for r in g[hi + 1:]:
            sty = str(r[sk - 1]).strip() if sk - 1 < len(r) else ""
            v = str(r[gj]).strip() if gj < len(r) else ""
            if STYLE_RE.fullmatch(sty) and v in GENDER_OK:
                cnt[sty][v] += 1
            if STYLE_RE.fullmatch(sty) and tj is not None and tj < len(r) and str(r[tj]).strip() == "홈":
                home.add(sty)
    out = {k: c.most_common(1)[0][0] for k, c in cnt.items()}
    for sty in home - set(out):            # 홈(타월·침구 등)은 판매 성별이 비어 있다 — '공용'(12/11 사용자 확인 전 기본값)
        out[sty] = "공용"
    return out


def gender_of(sty: str, gm: dict[str, str]) -> str:
    """기획시트 판매 성별 → 없으면 품번 앞자리(MM 남성·MW 여성·MK 키즈 — (2)탭 실측 12/11 빈칸 1,143줄이 전부 MM/MW). ME(제품·신발)는 기획시트에만."""
    return gm.get(sty) or GENDER_PREFIX.get(sty[:2], "")


# 이관본 '컬러 상세' 탭 열: (표시 라벨, 발매1 라벨, 같은 라벨 중 몇 번째) — 시즌·성별은 계산
DETAIL_COLS = (("시즌", None, 0), ("발매일", "발매일", 0), ("요일", "요일", 0), ("품번", "스타일넘버", 0), ("컬러", "컬러코드", 0),
               ("품번-컬러", "품번-컬러", 0), ("구분", "구분", 0), ("성별", None, 0), ("아이템", "아이템", 0), ("상품명", "스타일명", 0),
               ("스타일 SKU", "스타일SKU", 0), ("기획수량", "기획수량", 0), ("촬샘 입고예정일", "예정일", 0), ("촬샘 업체수령일", "업체수령일", 0),
               ("촬샘 입고완료", "실입고일", 0), ("상품 입고예정일", "예정일", 1), ("상품 실입고일", "실입고일", 1),
               ("예약여부", "예발여부", 0), ("가안 담당", "가안담당", 0), ("발매 이슈", "발매이슈", 0),
               ("컬러추가", "컬러추가", 0), ("조회키", None, 0), ("촬샘 상태", None, 0))
# 조회키 = 품번-컬러, 단 RAW 가 그 품번에 고른 시즌의 줄만 — [발매 요청] 이 K(품번&컬러)로 먼저 찾을 때 캐리오버(26FW·27SS 동시) 시즌이 섞이지 않게


def shoot_state(plan: str, recv: str, done: str, today: _dt.date) -> str:
    """촬영샘플 한 줄 상태 — 입고 완료(콘텐츠 DK) > 업체 수령(소싱 DI) > 예정일 지남(지연 D+n) > 예정. 일정 없으면 빈칸."""
    md = lambda x: f"{x.month}/{x.day}"
    d = work_req.norm_date
    if str(done).strip():
        return "입고 완료"
    if str(recv).strip():
        return f"업체 수령 {md(d(recv))} (입고 대기)" if d(recv) else "업체 수령 (입고 대기)"
    p = d(plan)
    if not p:
        return ""
    return f"지연 D+{(today - p).days} (예정 {md(p)})" if p < today else f"예정 {md(p)}"


def shoot_map(grids: dict, season: str) -> dict[str, tuple[str, str, str]]:
    """품번-컬러 → (촬샘 예정일, 업체 수령일, 콘텐츠 입고 완료) — 기획시트 원본.
    ★발매1 의 같은 칸은 기획시트를 끌어오는 수식이라 어긋난 줄이 있다(2026-12-29 11/26 에 들어온 리커버리 3SKU 가 '지연 D+32').
      launch_plan.parse_shoot 도 같은 이유로 11/30 부터 기획시트를 읽는다. 열을 못 찾으면 빈 dict → 발매1 값 유지."""
    g = grids[(season, "기획")]
    hi = _hdr_row(g, ("신품번 + SKU", "DS", "MD", "SC"))
    h = [_n(x) for x in g[hi]]
    key, plan, recv = (next((j for j, x in enumerate(h) if x == _n(lb)), None)
                       for lb in ("신품번 + SKU", "촬영샘플 입고 예정일", "촬영샘플 업체 수령일"))
    done = next((j for j in range(recv + 1, min(recv + 5, len(h))) if h[j] == _n("입고 완료")), None) if recv is not None else None
    if None in (key, plan, recv, done):
        print(f"::warning::[raw] {season} 기획시트 촬샘 열을 못 찾아 발매1 값을 쓴다 — 키 {key} 예정 {plan} 수령 {recv} 완료 {done}")
        return {}
    c = lambda r, j: str(r[j]).strip() if j < len(r) else ""
    return {c(r, key): (c(r, plan), c(r, recv), c(r, done)) for r in g[hi + 1:] if c(r, key)}


def build_detail_rows(grids: dict, season_of: dict | None = None) -> tuple[list[list[str]], dict]:
    """발매1 을 접지 않고 품번×컬러 줄 그대로(27SS) — 26FW 는 원래 품번 줄이라 컬러 칸이 빈다. 발매일·품번·컬러 순 정렬."""
    gm = gender_map(grids)
    today = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=9)).date()
    rows, info = [], {}
    for season in launch_sources.seasons_of(grids):
        g = grids[(season, "발매1")]
        hi = _hdr_row(g, ("발매일", "스타일넘버"))
        pos = collections.defaultdict(list)
        for i, x in enumerate(g[hi]):
            if _n(x):
                pos[_n(x)].append(i)
        src = [(pos[_n(lb)][nth] if lb and len(pos.get(_n(lb), [])) > nth else None) for _, lb, nth in DETAIL_COLS]
        info[season] = [DETAIL_COLS[k][0] for k, i in enumerate(src) if i is None and DETAIL_COLS[k][1]]
        sj = src[[c[0] for c in DETAIL_COLS].index("품번")]
        shoot = shoot_map(grids, season)
        for r in g[hi + 1:]:
            sty = str(r[sj]).strip() if sj < len(r) else ""
            if not STYLE_RE.fullmatch(sty):
                continue
            row = [(str(r[i]).strip() if i is not None and i < len(r) else "") for i in src]
            row[0], row[7] = season, gender_of(sty, gm)
            dd = work_req.norm_date(row[1])                # 발매1 요일 칸은 내보내기에서 '미정'으로 온다 — 발매일로 계산
            row[2] = "월화수목금토일"[dd.weekday()] if dd else ""
            row[21] = row[5] if row[5] and (season_of or {}).get(sty, season) == season else ""
            if row[5] in shoot:                            # 예정일·수령일은 기획시트가 비면 발매1, 완료는 기획시트만
                p_, r_, d_ = shoot[row[5]]
                row[12], row[13], row[14] = p_ or row[12], r_ or row[13], d_
            row[22] = shoot_state(row[12], row[13], row[14], today)
            row[17] = VALUE_FIX["예약여부"].get(row[17], row[17])
            rows.append(row)
    d = work_req.norm_date
    rows.sort(key=lambda r: (d(r[1]) or _dt.date.max, r[3], r[4]))
    return rows, info


def sync_detail(sheets, sheet_id: str, rows: list[list[str]], apply: bool) -> dict:
    """컬러별 탭(구 '컬러 상세') 전체 재작성(사람이 쓰지 않는 계산 탭) — 덮어쓴 뒤 꼬리만 지운다. 바뀐 게 없으면 쓰지 않는다."""
    tab = _tab_name(sheets, DETAIL_TAB, sheet_id)
    hdr = [c[0] for c in DETAIL_COLS]
    width = _col(len(hdr))
    cur = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A1:{width}").execute().get("values", [])
    body = [hdr] + rows
    norm = lambda t: [[_n(x) for x in (r + [""] * len(hdr))[:len(hdr)]] for r in t]
    same = len(cur) == len(body) and all(all(_same(a, b) for a, b in zip(x, y)) for x, y in zip(norm(cur), norm(body)))
    st = {"tab": tab, "기존 행": max(len(cur) - 1, 0), "새 행": len(rows), "변화": not same}
    if not apply or same:
        return st
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    p = next(x["properties"] for x in meta["sheets"] if x["properties"]["sheetId"] == DETAIL_TAB[0])
    gp = p["gridProperties"]
    if gp["rowCount"] < len(body) + 200 or gp.get("columnCount", 0) < len(hdr):     # 열이 늘면(컬러추가·조회키) 격자도 넓힌다
        sheets.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": p["sheetId"], "gridProperties": {"rowCount": max(gp["rowCount"], len(body) + 200),
                                                                       "columnCount": max(gp.get("columnCount", 0), len(hdr))}},
            "fields": "gridProperties(rowCount,columnCount)"}}]}).execute()
    sheets.spreadsheets().values().update(spreadsheetId=sheet_id, range=f"'{tab}'!A1", valueInputOption="USER_ENTERED",
                                          body={"values": body}).execute()
    if len(cur) > len(body):
        sheets.spreadsheets().values().clear(spreadsheetId=sheet_id, range=f"'{tab}'!A{len(body) + 1}:{width}{len(cur) + 5}", body={}).execute()
    return st


def collapse_style(rows: list[list[str]], hdr: list[str], today: _dt.date | None = None, seasons_out: dict | None = None) -> tuple[list[list[str]], dict]:
    """품번 1줄로 접는다 — [발매 요청] 탭은 품번(I)으로 XLOOKUP 해 **첫 줄**만 집는다(보호 범위라 수식은 리테일 소관).

    2026-12-10 27SS 발매1 이 품번×컬러 줄로 바뀌었다(기획MD 관리, E 품번·F 컬러·G 품번-컬러). 그대로 쓰면 같은 품번이
    여러 줄 → 26FW 캐리오버 줄이나 첫 컬러 값을 집고, SKU 칸이 1 이라 순번이 '2/1'(12/11 19행).
      · 시즌: 다가오는 발매(오늘-14일 이후)가 있는 시즌 중 가장 이른 발매 시즌, 없으면 뒤 시즌(27SS)
      · 같은 시즌 여러 줄: SKU = 줄 수(컬러 단위 줄일 때) · 예정일 = 가장 늦은 날 · 실 입고일 = **전 컬러 다 들어왔을 때만** 가장 늦은 날
        · 예약여부 = 한 컬러라도 예약 · 나머지 = 첫 줄
    rows 의 마지막 원소는 시즌(build 가 붙임) — 여기서 떼어 낸다."""
    today = today or (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=9)).date()
    lab = [_n(x) for x in hdr]
    J = lambda name, nth=0: [j for j, x in enumerate(lab) if x == name][nth]
    sty_j, plan_j, sku_j = J("스타일넘버"), J("발매일"), J("SKU")
    due_js = [j for j, x in enumerate(lab) if x in ("예정일", "입고예정일")]
    done_js = [j for j, x in enumerate(lab) if x == "실입고일"]
    pre_j = next((j for j, x in enumerate(lab) if x == "예약여부"), None)
    by: dict[str, dict[str, list]] = collections.defaultdict(lambda: collections.defaultdict(list))
    order: list[str] = []
    for r in rows:
        season, r = r[-1], r[:-1]
        if r[sty_j] not in by:
            order.append(r[sty_j])
        by[r[sty_j]][season].append(r)
    d = lambda s: work_req.norm_date(s)
    st = collections.Counter()
    out = []
    chosen: dict[str, list] = {}
    for sty in order:
        seasons = by[sty]
        if len(seasons) > 1:
            st["시즌 겹침(캐리오버)"] += 1
            up = [(min(x for x in (d(r[plan_j]) for r in rs) if x and x >= today - _dt.timedelta(days=14)), s)
                  for s, rs in seasons.items() if any((x := d(r[plan_j])) and x >= today - _dt.timedelta(days=14) for r in rs)]
            season = min(up)[1] if up else max(seasons, key=launch_sources.season_key)
        else:
            season = next(iter(seasons))
        if seasons_out is not None:
            seasons_out[sty] = season
        rs = chosen[sty] = seasons[season]
        if len(rs) == 1:
            out.append(rs[0])
            continue
        st[f"{season} 여러 줄 접음"] += 1
        row = list(rs[0])
        if all(str(r[sku_j]).strip() in ("1", "") for r in rs):      # 컬러 단위 줄(27SS) — 줄 수가 SKU 수
            row[sku_j] = str(len(rs))
        for j in due_js:
            ds = [(d(r[j]), r[j]) for r in rs if d(r[j])]
            if ds:
                row[j] = max(ds)[1]
        for j in done_js:
            ds = [(d(r[j]), r[j]) for r in rs if str(r[j]).strip()]
            row[j] = max(ds, key=lambda x: x[0] or _dt.date.min)[1] if len(ds) == len(rs) else ""
            if len(ds) != len(rs) and ds:
                st["일부 컬러만 입고 → 빈칸"] += 1
        if pre_j is not None and any("예약" in str(r[pre_j]) or "예발" in str(r[pre_j]) for r in rs):
            row[pre_j] = next(r[pre_j] for r in rs if "예약" in str(r[pre_j]) or "예발" in str(r[pre_j]))
        if len({d(r[plan_j]) for r in rs}) > 1:
            st["컬러별 발매일 다름(첫 줄 유지)"] += 1
        out.append(row)
    # 이관본 상태 열(원본엔 라벨이 없어 건너뜀) — 품번 1줄을 유지하면서 컬러 차이를 글자로 싣는다
    in_j, diff_j = next((j for j, x in enumerate(lab) if x == "입고컬러"), None), next((j for j, x in enumerate(lab) if x == "컬러별발매일"), None)
    if in_j is not None or diff_j is not None:
        for row in out:
            rs = chosen[row[sty_j]]
            color_level = all(str(r[sku_j]).strip() in ("1", "") for r in rs)
            if in_j is not None and done_js and color_level:
                k, n = sum(bool(str(r[done_js[-1]]).strip()) for r in rs), len(rs)
                # 글자를 앞에 — '1/1' 만 쓰면 USER_ENTERED 가 1월 1일 날짜로 바꾼다(12/11 실측 46023)
                row[in_j] = f"{'전체 입고' if k == n else '일부 입고' if k else '미입고'} ({k}/{n})"
            if diff_j is not None:
                ds = sorted({x for x in (d(r[plan_j]) for r in rs) if x})
                row[diff_j] = f"상이 {ds[0]:%m/%d}~{ds[-1]:%m/%d}" if len(ds) > 1 else ""
    keys = [r[sty_j] for r in out]
    assert len(keys) == len(set(keys)), "품번 중복이 남았다"
    return out, dict(st)


def build_sku_rows(grids: dict, target_hdr: list[str]) -> tuple[list[list[str]], dict]:
    rows, info = [], {}
    for season in launch_sources.seasons_of(grids):
        g = grids[(season, "기획")]
        hi = _hdr_row(g, ("신품번 + SKU", "DS", "MD", "SC"))
        hdr = list(g[hi])
        sk = next(i for i, x in enumerate(hdr) if _n(x) == "신품번+SKU")
        # 키 바로 왼쪽 = 품번(값으로 확인된다: 아래 STYLE_RE·startswith). 라벨은 믿지 않는다 — 27SS 는 빈칸이었다가 12월에
        #   '품번'으로 바뀌고 오른쪽 끝(GF)에 다른 '신품번' 열이 생겨, 거기를 읽고 1,327칸이 비어 갱신이 멈춰 있었다(12/29).
        hdr[sk - 1] = "신품번"
        hdr = [""] * (sk - 1) + hdr[sk - 1:]               # 신품번 왼쪽 열(26FW '팀 구분' 중복 등)은 매핑에서 뺀다
        m = col_map(target_hdr, hdr)
        n = 0
        for r in g[hi + 1:]:
            key = str(r[sk]).strip() if sk < len(r) else ""
            sty = str(r[sk - 1]).strip() if sk - 1 < len(r) else ""
            if not STYLE_RE.fullmatch(sty) or not key.startswith(sty):
                continue
            rows.append([(str(r[m[j]]).strip() if j in m and m[j] < len(r) else "") for j in range(len(target_hdr))])
            n += 1
        if n < MIN_ROWS["기획"]:
            raise RuntimeError(f"[{season}] 기획시트 {n}행 < {MIN_ROWS['기획']} — 반쯤 읽은 것으로 보고 쓰지 않는다")
        info[season] = {"rows": n, "unmapped": [target_hdr[j] for j in range(len(target_hdr)) if _n(target_hdr[j]) and j not in m]}
    return rows, info


def merge_keep(new: list[list[str]], cur: list[list[str]], key_j: int, width: int) -> tuple[list[list[str]], list[list[str]]]:
    """원천에 없는 키의 기존 행은 뒤에 그대로 붙인다(콘텐츠가 손으로 추가한 행)."""
    have = {r[key_j] for r in new}
    keep, seen = [], set()
    for r in cur:
        if len(r) > key_j and str(r[key_j]).strip() and str(r[key_j]).strip() not in have:
            row = (r + [""] * width)[:width]
            if tuple(row) in seen:          # 완전히 같은 줄만 뺀다 — 12/10 컬러 줄 시절에 쓴 뒤 원천에서 빠진 품번(파자마 6종)
                continue
            seen.add(tuple(row))
            keep.append(row)
    return new + keep, keep


_DATE = re.compile(r"^(\d{4})[-./]\s*(\d{1,2})[-./]\s*(\d{1,2})\.?$")


def _same(a, b) -> bool:
    """시트 표시값(FORMATTED) ↔ 원천 문자열이 같은 값인지. 표시 서식 차이(천단위 쉼표·반올림 표시·날짜 0채움·'01'↔1)는 같다고 본다
    — 안 그러면 적용 직후에도 매번 '변화'로 보여 매시 다시 쓴다(12/4 적용 직후 드라이런에서 원가 7·날짜 1·번호 1,973건)."""
    a, b = _n(a).replace(",", ""), _n(b).replace(",", "")
    if a == b:
        return True
    da, db = _DATE.match(a), _DATE.match(b)
    if da and db:
        return tuple(map(int, da.groups())) == tuple(map(int, db.groups()))
    try:
        fa, fb = float(a), float(b)
    except ValueError:
        return False
    return abs(fa - fb) < 1 if max(abs(fa), abs(fb)) >= 100 else abs(fa - fb) < 1e-6   # 큰 금액은 정수 표시 반올림 허용


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def sync_tab(sheets, sheet_id: str, tab: str, hdr_row: int, data_row: int, new_rows: list[list[str]], key_label: str, apply: bool, tag: str,
             allow_blank: bool = False) -> dict:
    hdr = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A{hdr_row}:AZ{hdr_row}").execute().get("values", [[]])[0]
    width = max(j for j, x in enumerate(hdr) if _n(x)) + 1        # 라벨 있는 열까지만 다시 쓴다
    key_j = next(j for j, x in enumerate(hdr) if _n(x) == _n(key_label))
    last = _col(width)
    cur = sheets.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{tab}'!A{data_row}:{last}",
                                             valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
    rows, keep = merge_keep([(r + [""] * width)[:width] for r in new_rows], cur, key_j, width)
    # 변화 요약 — 키별 첫 행 기준
    old = {}
    for r in cur:
        if len(r) > key_j and r[key_j].strip():
            old.setdefault(r[key_j].strip(), (r + [""] * width)[:width])
    new = {}
    for r in rows:
        new.setdefault(r[key_j], r)
    chg = collections.Counter()
    ex = collections.defaultdict(list)
    blanked = 0
    for k in set(old) & set(new):
        for j in range(width):
            if not _same(old[k][j], new[k][j]):
                chg[hdr[j] or _col(j + 1)] += 1
                blanked += bool(_n(old[k][j])) and not _n(new[k][j])
                if len(ex[hdr[j]]) < 3:
                    ex[hdr[j]].append((k, old[k][j], new[k][j]))
    st = {"tab": tab, "기존 행": len(cur), "새 행": len(rows), "원천 행": len(new_rows), "유지(원천에 없음)": len(keep),
          "새로 생기는 키": len(set(new) - set(old)), "사라지는 키": len(set(old) - set(new)), "열별 바뀌는 키": dict(chg.most_common()),
          "예": {k: v for k, v in ex.items()}}
    # ★반쯤 읽은 원천 가드 — 12/11 작업의뢰 기획시트에 행이 대량으로 붙는 동안 발매1 수식이 재계산 중이라 상품 실입고일
    #   89품번이 빈칸으로 읽혔고, 다음 실행엔 다시 채워졌다([[CLAUDE 1-4]]). 채워져 있던 칸이 한꺼번에 비면 쓰지 않는다.
    lim = max(20, len(old) // 50)
    if blanked > lim and not allow_blank:      # 시즌을 넣고 뺀 첫 실행은 두 시즌 공용 품번의 값이 바뀌는 게 정상
        st["skip"] = f"원천 불안정 의심 — 채워진 칸이 빈칸으로 {blanked}개(한도 {lim}) — 이번엔 쓰지 않는다"
    if not apply or st.get("skip"):
        return st
    # 매시 실행 — 바뀐 게 없으면 쓰지 않는다(멱등 [[CLAUDE 1-7]]: 재실행 0건, 남의 라이브 시트 편집 이력을 매시간 남기지 않게)
    if not chg and not st["새로 생기는 키"] and not st["사라지는 키"] and len(rows) == len(cur):
        st["skip"] = "변화 없음"
        return st
    BACKUP_DIR.mkdir(exist_ok=True)
    bk = BACKUP_DIR / f"launch_raw_{sheet_id}_{tag}_{_dt.datetime.now():%Y%m%d_%H%M%S}.json"
    bk.write_text(json.dumps({"tab": tab, "range": f"A{data_row}:{last}", "values": cur}, ensure_ascii=False), encoding="utf-8")
    meta = sheets.spreadsheets().get(spreadsheetId=sheet_id, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    p = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == tab)
    need = data_row - 1 + len(rows) + 200
    if p["gridProperties"]["rowCount"] < need:     # 끝에만 늘린다 — 중간 삽입 없음([[CLAUDE 1-6]])
        sheets.spreadsheets().batchUpdate(spreadsheetId=sheet_id, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": p["sheetId"], "gridProperties": {"rowCount": need}}, "fields": "gridProperties.rowCount"}}]}).execute()
    # ★덮어쓴 뒤 꼬리만 지운다 — '먼저 지우고 쓰기'는 중간에 끊기면 잘린 탭을 남긴다([[CLAUDE 1-3]])
    sheets.spreadsheets().values().update(spreadsheetId=sheet_id, range=f"'{tab}'!A{data_row}", valueInputOption="USER_ENTERED",
                                          body={"values": rows}).execute()
    end = data_row + len(rows)
    if len(cur) > len(rows):
        sheets.spreadsheets().values().clear(spreadsheetId=sheet_id, range=f"'{tab}'!A{end}:{last}{data_row + len(cur) + 5}", body={}).execute()
    st["backup"] = str(bk)
    return st


def check_season(season: str, plan: list[list[str]], sku: list[list[str]]) -> tuple[int, int, bool]:
    """작업의뢰가 읽을 수 있는 모양인지 → (발매1 줄 수, 기획시트 줄 수, 발매1 에 컬러가 있는지). 아니면 사람이 읽을 ValueError."""
    try:
        hi = _hdr_row(plan, ("발매일", "스타일넘버"))
    except ValueError:
        raise ValueError("발매1 머리글(발매일, 스타일넘버)을 못 찾음") from None
    try:
        hk = _hdr_row(sku, ("신품번 + SKU", "DS", "MD", "SC"))
    except ValueError:
        raise ValueError("기획시트 머리글(신품번 + SKU, DS, MD, SC)을 못 찾음") from None
    h = [_n(x) for x in plan[hi]]
    sj, cj = h.index("스타일넘버"), (h.index("품번-컬러") if "품번-컬러" in h else None)
    rows = [r for r in plan[hi + 1:] if sj < len(r) and STYLE_RE.fullmatch(str(r[sj]).strip())]
    kj = [_n(x) for x in sku[hk]].index("신품번+SKU")
    n2 = sum(kj < len(r) and bool(STYLE_RE.fullmatch(str(r[kj - 1]).strip())) for r in sku[hk + 1:])
    if not rows or not n2:
        raise ValueError("발매1 또는 기획시트에 아직 상품이 없음")
    return len(rows), n2, cj is not None and any(cj < len(r) and str(r[cj]).strip() for r in rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    svc = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))
    sh, dr = svc["sheets"], svc["drive"]
    # 시즌·파일은 이관본 '기존 대비 변경점' 탭의 표에서(콘텐츠팀이 시즌마다 링크를 넣는다)
    from soo.hero_ops.launch_copy_auto import APP_SHEET_ID
    grids, src_bad, season_changed, commit = launch_sources.load(sh, dr, COPY_ID, APP_SHEET_ID, check_season, a.apply)
    fails = []
    for sid, name in TARGETS:            # 원본·이관본을 같은 원천 읽기로 — 이관본 실패가 원본을 막지 않게 따로 잡는다
        try:
            sync_target(sh, sid, name, grids, a.apply, season_changed)
        except Exception as e:           # noqa: BLE001 — 끝에서 다시 올린다
            print(f"[raw] [{name}] 실패: {type(e).__name__}: {e}")
            fails.append(name)
    if a.apply and not fails:            # [자동] 탭을 다 쓴 뒤에만 시즌 상태를 넘긴다
        commit()
    if src_bad:                          # 정상 시즌은 다 반영한 뒤에 알린다(워크플로 실패 알림)
        fails += [f"시즌 링크 — {x}" for x in src_bad]
    if fails:
        raise SystemExit(f"[raw] 실패한 대상: {fails}")


def sync_target(sh, sid: str, name: str, grids: dict, apply: bool, season_changed: bool = False) -> None:
    plan_tab, sku_tab = _tab_name(sh, PLAN_TAB, sid), _tab_name(sh, SKU_TAB, sid)
    ph = sh.spreadsheets().values().get(spreadsheetId=sid, range=f"'{plan_tab}'!A{PLAN_HDR}:AZ{PLAN_HDR}").execute()["values"][0]
    kh = sh.spreadsheets().values().get(spreadsheetId=sid, range=f"'{sku_tab}'!A{SKU_HDR}:AZ{SKU_HDR}").execute()["values"][0]
    prow, pinfo = build_plan_rows(grids, ph)
    season_of = pinfo.pop("_season_of")
    krow, kinfo = build_sku_rows(grids, kh)
    print(f"[raw] [{name}] 발매1 열 매핑:", json.dumps(pinfo, ensure_ascii=False))
    print(f"[raw] [{name}] 기획시트 매핑 안 된 열:", json.dumps(kinfo, ensure_ascii=False))
    held: list[str] = []
    for tab, hr, dr_, rows, key, tag in ((plan_tab, PLAN_HDR, PLAN_DATA, prow, "스타일넘버", "plan"),
                                         (sku_tab, SKU_HDR, SKU_DATA, krow, "신품번 + SKU", "sku")):
        st = sync_tab(sh, sid, tab, hr, dr_, rows, key, apply, tag, season_changed)
        if st.get("skip", "").startswith("원천 불안정"):
            held.append(f"{tab} {st['skip']}")
        print(f"[raw] [{name}] {'기입' if apply else '드라이런'} " + json.dumps(st, ensure_ascii=False))
    ids = {s["properties"]["sheetId"] for s in sh.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties.sheetId").execute()["sheets"]}
    if sid == COPY_ID and DETAIL_TAB[0] not in ids:      # 이관본엔 반드시 있다 — 조용히 건너뛰지 않는다
        raise RuntimeError(f"이관본 컬러별 탭 {DETAIL_TAB} 없음 — 삭제됐나?")
    if DETAIL_TAB[0] in ids:
        drow, dinfo = build_detail_rows(grids, season_of)
        st = sync_detail(sh, sid, drow, apply)
        print(f"[raw] [{name}] 컬러 상세 못 찾은 열 {json.dumps(dinfo, ensure_ascii=False)} · {'기입' if apply else '드라이런'} "
              + json.dumps(st, ensure_ascii=False))
        if sid == COPY_ID:               # 이관본 [발매 요청] 요청 줄 생성·빈칸 채우기·발매 완료(launch_copy_auto)
            from soo.hero_ops import launch_copy_auto
            now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(hours=9)
            st = launch_copy_auto.run(sh, sid, drow, [c[0] for c in DETAIL_COLS], grids, gender_map(grids), apply, now)
            print(f"[raw] [{name}] [발매 요청] 자동화 {'기입' if apply else '드라이런'} " + json.dumps(st, ensure_ascii=False))
    # 일시적이면 다음 시간에 풀린다 — 계속 멈춰 있는 것을 조용히 두지 않게 하루 한 번(11시)만 실패로 알린다
    if held and (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=9)).hour == 11:
        raise RuntimeError("갱신이 멈춘 탭: " + " / ".join(held))


if __name__ == "__main__":
    main()
