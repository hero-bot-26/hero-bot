# -*- coding: utf-8 -*-
"""입고-발매 대시보드 · 발매 파이프라인 — 시즌 작업의뢰 '발매1'(발매일) 기준 스타일별 입고 → 온라인 → 분배.

왜 있나 (2026-10-22, 사용자 지시)
  "발매일은 매 시즌 생성되는 작업의뢰 시트에서 알 수 있다" — 아이템마스터 발매일정은 "발매 완료 상품만
  업데이트"(시트 10행 문구)라 앞으로의 발매가 비어 있었다(예정 28건). 작업의뢰 '발매1' 은 26FW 744행(6/3~12/9),
  27SS 705행(12월~5월)으로 시즌 전체 계획을 들고 있다. 첫 화면을 이 목록 기준 **스타일 한 줄 파이프라인**으로
  바꾸고, "언제 발매되더라"용 발매 캘린더도 같은 행을 쓴다.

원천
  발매 계획 = 레지스트리 `launch_<시즌>` (source_registry DEFAULTS · 앱 '소스' 탭에서 교체). 시즌이 늘면 키만 추가.
    헤더는 두 줄(묶음 라벨 + 세부 라벨)을 **라벨로** 찾는다 — 26FW 는 8행·히어로/디자인실/bizest재고 열이 더 있고
    27SS 는 7행이라 같은 항목도 열이 밀려 있다([[CLAUDE 1-1]]). '예정일' 이 두 번(촬샘입고·상품입고) 나오므로 묶음 라벨로 가른다.
  입고 = asn_ingest.ASN_STYLE_SQL(무탠 전 상품 ASN 240일 · 품번×납품일, 중계 spec 'asn_style') — 시즌 전체를 WMS 기록으로 덮는다
         ★작업의뢰 '실 입고일'(수기)은 상태 판정에서 뺐다(사용자 지시 2026-10-22). 45일짜리 `_OPS_ASN` 을 쓰던 땐 6~8월 입고를
           그 수기 칸으로 메우고 있었다.
  온라인 = release_log 판매중(40) 전환 — 품번 → UID 는 아이템마스터 '무탠' 탭(E 대표품번 · C UID)
  분배 = 앱 시트 `_OPS_DIST`·`_OPS_STORES`(dist_board, 매장 기준 = 부문 대시보드 '오프라인' 탭)
  ★이 셋은 같은 CI 런에서 앞 스텝이 방금 쓴 탭을 읽는다 — 워크플로에서 asn_board·dist_board 뒤에 둘 것.

판정 (그레인 = 시즌 × 발매일 × 스타일)
  입고  : 입고 완료(WMS 업체 입고, 품번 직접·ASN 무관) > ASN 통보만 > 입고 전
  온라인: 발매일 −7일 이후 첫 판매중 전환(launch_board 와 같은 규칙). 오프라인전용은 판정 제외
  분배  : 목록 매장 중 받은 매장 수(컬러 합집합). 온라인전용은 판정 제외
  위험  : 발매 D-3 이내인데 입고 흔적 없음 / 예약 출고 D-3 인데 그 컬러 입고 전 / 발매 D-1·당일인데 상세페이지 미등록 컬러 / 발매일 지났는데 판매중 전환 없음
          ★'매장 0곳'은 위험으로 안 본다 — 모든 상품이 매장에 가지 않는데 작업의뢰엔 오프라인 계획 칸이 없어
            판매중인데 출고 0 인 스타일이 9~10월에만 86건(10/22). 상태(미분배)로만 보인다.
  창    : 입고·출고는 발매일 앞뒤 창 안의 것만(캐리오버 품번 오귀속 방지). 원천 보관 기간보다 오래된 발매는 '기록 없음'
  상태명: '대기' 대신 입고 전·출고 전(사용자 지시 — '대기'는 쓰지 않는다)

사용법
  python -m soo.hero_ops.launch_plan            # 드라이런
  python -m soo.hero_ops.launch_plan --apply    # 앱 시트 `_OPS_PLAN` 기입
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
from pathlib import Path

from soo.auth import get_credentials, build_services
from soo.hero_ops import alert_route, release_log, source_registry, work_req
from soo.hero_ops.imc_triggers import MUTAN_SHEET, MUTAN_TAB

HERO = Path(__file__).resolve().parents[2]
APP_SHEET_ID = "1_tZDl-heZyWT4VQYIAT3ZHFeMoQlK2FSOpEMyZjqvm0"
TAB = "_OPS_PLAN"
EARLY_DAYS = 7           # launch_board 와 같은 값 — 발매일 −7일 이후 첫 전환을 그 발매로 본다
INBOUND_RISK_DAYS = 3    # 발매 D-3 이내인데 입고 흔적이 없으면 위험
# 같은 품번이 여러 시즌에 걸친다(캐리오버) — 발매일 앞뒤 창 안의 입고·출고만 그 발매로 본다.
#   창이 없으면 27SS 12월 발매에 26FW 입고가 '확정'으로 붙었다(10/22 실측 27SS 12~1월 '확정' 18건).
ASN_WINDOW = (-75, 30)   # 납품예정일이 발매일 −75~+30일
DIST_FROM = -14          # 매장 출고는 발매일 −14일 이후
DETAIL_RISK_DAYS = 1     # 발매 D-1·당일인데 상세페이지 미등록 컬러가 있으면 위험(사용자 지시 2026-10-23)
PRESHIP_RISK_DAYS = (3, 14)  # 예약 출고일 D-3 ~ 지난 뒤 14일까지 그 컬러가 입고 전이면 위험(사용자 지시 2026-10-29)
DATA_DAYS = 40           # 분배 원천은 최근 45일 — 이보다 오래된 발매의 분배는 '기록 없음'
INB_DATA_DAYS = 160      # 입고 원천(ASN_STYLE_SQL)은 240일 — 발매 −75일 창을 빼면 160일 전 발매까지 온전하다
MIN_ROWS = 200           # 시즌 하나당 실측 700행대 — 이보다 적으면 탭을 반쯤 읽은 것

HEADER = ["season", "plan", "style", "line", "item", "type", "hero", "name", "sku", "plan_qty",
          "inb_plan", "inb_manual", "asn_qty", "recv_qty", "asn_last", "recv_last",
          "online_at", "online_diff", "uids", "dist_qty", "dist_shops", "dist_total", "dist_last",
          "inb_state", "online_state", "dist_state", "risk", "issue", "sourcing", "row_note", "hero_series",
          "recv_first", "preorder", "preorder_src", "preorder_ship", "detail_state", "detail_done", "detail_total", "detail_missing",
          "launch_colors", "inb_missing", "shoot_plan", "shoot_done"]   # 촬샘 예정일·실 입고일(원문) — 캘린더 카드(11/11)

# 헤더 (묶음 라벨, 세부 라벨) → 필드. 묶음이 None 이면 세부 라벨만 본다. 같은 라벨이 여럿이면 **첫 것**.
COLS = {
    "plan": (None, "발매일"), "style": (None, "스타일넘버"), "line": (None, "구분"), "item": (None, "아이템"),
    "type": (None, "컬러추가"), "hero": (None, "히어로"), "name": (None, "스타일명"), "sku": (None, "SKU"),
    "plan_qty": (None, "기획수량"), "inb_plan": ("상품입고", "예정일"), "inb_manual": (None, "실 입고일"),
    "issue": (None, "발매 이슈"), "sourcing": ("소싱담당", None), "preorder": (None, "예발여부"),
    "gender": (None, "성별구분"),     # 27SS '제품용' 묶음 — 잡화 남성/여성(26FW 엔 없음). 알림 온라인실 배정용(11/17)
}
REQUIRED = ("plan", "style", "name")
SHOOT_LEGACY = {"26FW"}      # 촬샘 완료를 발매1 '실 입고일' 로 보는 시즌
SHOOT_LAUNCH_COL = "MD 발매 목표일"      # 기획시트 SKU별 발매일 — 컬러추가 줄을 가르는 키


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _kst_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(hours=9)


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


def parse_launch(grid: list[list[str]], season: str) -> list[dict]:
    """'발매1' 그리드 → 행 목록. 헤더 행 = 세부 라벨에 '발매일'·'스타일넘버'가 같이 있는 행(위 15행 안)."""
    hi = next((i for i, r in enumerate(grid[:15]) if "발매일" in r and "스타일넘버" in r), None)
    if hi is None or hi == 0:
        raise ValueError(f"[{season}] 발매1 헤더(발매일·스타일넘버) 못 찾음")
    grp, sub = grid[hi - 1], grid[hi]
    g = lambda j: grp[j].strip() if j < len(grp) else ""
    ix: dict[str, int] = {}
    for f, (gl, sl) in COLS.items():
        for j in range(len(sub)):
            # 묶음 라벨은 뒤가 같으면 인정 — 27SS '상품입고' 가 '실제 상품입고' 로 개명돼 예정일을 못 읽고 있었다(11/30)
            if (gl is None or g(j).endswith(gl)) and (sl is None or sub[j].strip() == sl):
                ix[f] = j
                break
    miss = [f for f in REQUIRED if f not in ix]
    if miss:
        raise ValueError(f"[{season}] 발매1 필수 열 없음 {miss} — 헤더: {sub[:30]}")
    # 촬샘(촬영샘플) 입고 — 예정일 = 묶음 '촬샘입고'·세부 '예정일'. 완료 = 그 **바로 뒤 3칸 안의 첫 '실 입고일'**.
    #   묶음 라벨이 시즌마다 다르다(27SS '촬영샘플' P열 · 26FW '실입고일' Q열, 사이에 '디자인실 요청')라 위치로 가른다.
    #   ★기존 COLS 'inb_manual'(None,'실 입고일' 첫 것)도 실은 이 칸을 읽는다 — 상품 실입고가 아니라 촬샘 실입고다(11/11 확인).
    sp_j = next((j for j in range(len(sub)) if g(j) == "촬샘입고" and sub[j].strip() == "예정일"), None)
    sd_j = next((j for j in range(sp_j + 1, min(sp_j + 4, len(sub))) if sub[j].strip() == "실 입고일"), None) if sp_j is not None else None
    if sp_j is None or sd_j is None:
        print(f"[plan] ⚠ {season} 촬샘 예정일/실 입고일 열 못 찾음(예정 {sp_j} · 실입고 {sd_j}) — 이 시즌 촬샘 알림 제외")
    out = []
    for r in grid[hi + 1:]:
        c = lambda f: (r[ix[f]].strip() if f in ix and ix[f] < len(r) else "")
        sty = c("style")
        if not sty or sty in ("필터용",) or len(sty) < 6:
            continue
        raw = c("plan")
        plan = work_req.norm_date(raw)
        note = ""
        if plan and plan.year < 2000:          # 27SS 에 '1900-01-03' 6행 — 숫자만 들어간 칸(엑셀 일련번호 3)
            plan, note = None, f"발매일 칸 값 이상({raw})"
        elif not plan:
            note = f"발매일 미정({raw})" if raw else "발매일 비어 있음"
        out.append({"season": season, "plan": plan, "style": sty, "line": c("line"), "item": c("item"),
                    "type": c("type"), "hero": c("hero"), "name": c("name"), "sku": c("sku"),
                    "plan_qty": int(_num(c("plan_qty"))), "inb_plan": work_req.norm_date(c("inb_plan")),
                    "inb_manual": work_req.norm_date(c("inb_manual")), "issue": c("issue"),
                    "sourcing": c("sourcing"), "note": note, "preorder": c("preorder"), "gender": c("gender"),
                    "shoot_ok": sd_j is not None,
                    "shoot_plan": work_req.norm_date(r[sp_j].strip() if sp_j is not None and sp_j < len(r) else ""),
                    # 완료 = 실 입고일 칸에 **뭐든** 적혀 있으면(날짜가 아닌 '완료' 같은 글자도 완료로 본다)
                    "shoot_done": (r[sd_j].strip() if sd_j is not None and sd_j < len(r) else "")})
    print(f"[plan] {season} 발매1 {len(out):,}행 (헤더 {hi + 1}행 · 열 {ix} · 촬샘 예정 {sp_j} 실입고 {sd_j})")
    return out


def parse_shoot(grid: list[list[str]], season: str) -> dict[str, list[tuple]]:
    """작업의뢰 '기획시트' → {품번: [(발매일, 콘텐츠 입고 완료, 업체 수령일), …]} (SKU 한 줄씩). 완료 표시 = 컨텐츠 '입고 완료'.

    ★2026-12-29 소싱 '촬영샘플 업체 수령일'은 완료로 치지 않고 따로 돌려준다(3번째 값). 업체에서 받은 것과 콘텐츠에 전달된 것은 다르다 —
      수령일만 있던 1/6 발매 24SKU 가 11주 동안 콘텐츠에 안 갔는데 '완료'로 가려졌다.

    ★2026-11-30 완료 판정 원천을 발매1 '실 입고일' 에서 여기로 바꿨다. 발매1 그 칸은 수기가 아니라 기획시트를 끌어오는
      수식인데 708행이 엉뚱한 열(SAP 재고, 전부 빈칸)을 가리키고 일부는 수식이 지워져, 들어온 촬샘이 '미입고'로 나갔다
      (11/18~30 담당자 발송 47줄 중 30줄). 컬러추가는 수식이 같은 품번의 첫 컬러를 가져오는 문제도 있다."""
    hi = next((i for i, r in enumerate(grid[:15]) if work_req.KEY_COL in r and "원단 확정" in r), None)
    if hi is None:
        raise ValueError(f"[{season}] 기획시트 헤더(신품번·원단 확정) 못 찾음")
    h = [" ".join(x.split()) for x in grid[hi]]
    key, recv, launch = (next((j for j, x in enumerate(h) if x == lb), None)
                         for lb in (work_req.KEY_COL, "촬영샘플 업체 수령일", SHOOT_LAUNCH_COL))
    # '입고 완료' 는 본품 진척 칸에도 있는 라벨이라 **촬영샘플 묶음 안**(업체 수령일 바로 뒤 4칸)에서만 찾는다
    done = next((j for j in range(recv + 1, min(recv + 5, len(h))) if h[j] == "입고 완료"), None) if recv is not None else None
    if None in (recv, done, launch):
        raise ValueError(f"[{season}] 기획시트 촬샘 열 못 찾음 — 수령일 {recv} · 입고 완료 {done} · 발매일 {launch}")
    md = next((j for j, x in enumerate(h) if x == "MD"), None)      # PLM 에 담당 MD 가 없는 품번의 폴백
    c = lambda r, j: r[j].strip() if j < len(r) else ""
    out: dict[str, list[tuple]] = collections.defaultdict(list)
    for r in grid[hi + 1:]:
        if c(r, key):
            out[c(r, key)].append((work_req.norm_date(c(r, launch)), c(r, done), c(r, recv),
                                   c(r, md) if md is not None else ""))
    n = sum(bool(d) for v in out.values() for _, d, *_ in v)
    print(f"[shoot] {season} 기획시트 {len(out):,}품번 · 완료 표시 {n:,}줄 (열 입고완료 {done} · 수령일 {recv} · 발매일 {launch})")
    if not n:
        raise ValueError(f"[{season}] 기획시트 촬샘 완료 표시 0줄 — 열이 밀렸거나 반쯤 읽은 것")
    return out


def shoot_use(plan: _dt.date | None, skus: list[tuple]) -> list[tuple]:
    """그 발매의 컬러 줄 — 발매일이 같은 줄, 없으면(두 탭의 발매일이 다른 품번) 품번 전체."""
    return [x for x in skus if plan and x[0] == plan] or list(skus)


def shoot_done_of(plan: _dt.date | None, skus: list[tuple], recv_ok: bool = False) -> str:
    """그 발매의 컬러가 **전부** 들어왔으면 완료 표시(가장 늦은 날), 아니면 ''. 컬러추가는 발매일이 같은 줄만 —
    못 맞추면(두 탭의 발매일이 다른 품번) 품번 전체 줄. recv_ok = 업체 수령일도 인정(예정일 기준 알림용)."""
    use = [x[1] or (x[2] if recv_ok else "") for x in shoot_use(plan, skus)]
    if not use or not all(use):
        return ""
    ds = [x for x in (work_req.norm_date(d) for d in use) if x]
    return max(ds).isoformat() if ds else use[0]


def apply_shoot(rows: list[dict], skus: dict[str, list[tuple]]) -> None:
    """발매1 행의 shoot_done 을 기획시트 판정으로 바꾼다. 기획시트에 없는 품번만 발매1 값을 남긴다."""
    for p in rows:
        if p["style"] in skus:
            _set_shoot(p, skus[p["style"]])


def _set_shoot(p: dict, skus: list[tuple]) -> None:
    """shoot_done = 콘텐츠 입고 완료. shoot_recv = 업체 수령까지 인정 — 예정일 기준 알림(D-7·미입고)은 소싱에게 '예정일에 들어왔나'를
    묻는 것이라 수령일이 있으면 묻지 않는다. 그 뒤 콘텐츠 전달은 '발매임박' 알림이 본다."""
    p["shoot_done"] = shoot_done_of(p["plan"], skus)
    p["shoot_recv"] = shoot_done_of(p["plan"], skus, recv_ok=True)
    p["shoot_skus"] = [(d, r) for _, d, r, *_ in shoot_use(p["plan"], skus)]
    p["shoot_md"] = next((x[3] for x in skus if len(x) > 3 and x[3]), "")



def fill_cross(plans: list[dict], skus: dict[str, list[tuple]]) -> int:
    """다른 시즌 파일에 같은 발매(품번·발매일)가 올라온 행 — 기획시트에서 다 들어온 발매면 완료로 채운다.
    11/30: 27SS 기획시트에서 관리하는 11/25 발매 2종이 26FW 발매1 에도 올라와 실입고 빈칸으로 미입고가 나갔다."""
    n = 0
    for p in plans:
        use = [x for x in skus.get(p["style"], ()) if p["plan"] and x[0] == p["plan"]]
        if use and not p["shoot_done"]:
            _set_shoot(p, use)
            n += bool(p["shoot_done"])
    return n


def _ymd(v) -> str:
    """시트 값(20261022 · 20261022.0 · '2026-10-22') → 'YYYY-MM-DD'."""
    s = str(v or "").split(".")[0].strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 and s.isdigit() else s


def _read_tab(sheets, tab: str) -> list[dict]:
    v = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{tab}'!A1:AZ",
                                           valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
    if len(v) < 3:
        raise RuntimeError(f"{tab} 탭이 비었다 — 앞 스텝(asn_board·dist_board)부터 볼 것")
    h = [str(x).strip() for x in v[1]]
    return [{k: (r[i] if i < len(r) else "") for i, k in enumerate(h)} for r in v[2:]]


UID_COLOR: dict[str, str] = {}      # load_uids 가 채운다 — UID → 컬러코드(운영품번 '품번-컬러' 의 뒤)
UID_PLAN: dict[str, _dt.date] = {}  # load_uids 가 채운다 — UID → 아이템마스터 컬러별 발매일정(B열)


def load_uids(sheets) -> dict[str, set]:
    """아이템마스터 → {대표품번: {UID…}} (전 컬러). 부수로 UID_COLOR 를 채운다."""
    v = sheets.spreadsheets().values().get(spreadsheetId=MUTAN_SHEET, range=f"'{MUTAN_TAB}'!B12:E30000").execute().get("values", [])
    out: dict[str, set] = collections.defaultdict(set)
    from soo.hero_ops.imc_triggers import _mutan_date
    for r in v:
        uid = str(r[1]).strip() if len(r) > 1 else ""
        rep = str(r[3]).strip() if len(r) > 3 else ""
        op = str(r[2]).strip() if len(r) > 2 else ""
        if uid.isdigit():
            d = _mutan_date(r[0] if r else "")
            if d:
                UID_PLAN.setdefault(uid, d)
        if uid.isdigit():
            for k in {rep, op[:9]} - {""}:
                out[k].add(uid)
            if "-" in op:
                UID_COLOR.setdefault(uid, op.split("-", 1)[1])
    return out


def build(sheets, drive, today: _dt.date) -> tuple[list[list], collections.Counter, list[dict]]:
    reg = source_registry.load_registry(sheets)
    plans: list[dict] = []
    all_skus: dict[str, list[tuple]] = {}
    # 시즌 = 기본 시즌 ∪ 이관본 시즌 표(launch_raw_sync 가 확인을 마친 파일만 `_OPS_LAUNCH_SRC` 에 남긴다)
    from soo.hero_ops import launch_sources
    base = {k.split("_", 1)[1].upper(): source_registry.resolve(k, reg) for k in source_registry.DEFAULTS if k.startswith("launch_")}
    sheet_src = launch_sources.load_state(sheets, APP_SHEET_ID)
    for season in sorted({*base, *sheet_src}, key=launch_sources.season_key):
        src = {**base.get(season, {}), **({"id": sheet_src[season][0]} if season in sheet_src else {})}
        try:
            grid = work_req.load_grid(sheets, drive, src["id"], src.get("tab") or "발매1")
            rows = parse_launch(grid, season)
        except Exception as e:
            if season in base:
                raise
            print(f"::warning::[launch] 새 시즌 {season} 을 못 읽어 건너뜀: {type(e).__name__}: {e}")
            continue
        if season not in base and len(rows) < MIN_ROWS:
            print(f"[launch] 새 시즌 {season} 발매1 {len(rows)}행 — 아직 적어서 대시보드엔 안 싣는다")
            continue
        if len(rows) < MIN_ROWS:
            raise RuntimeError(f"[{season}] 발매1 {len(rows)}행 < {MIN_ROWS} — 탭을 반쯤 읽은 것으로 보고 쓰지 않는다")
        # 촬샘 완료 = 같은 파일 '기획시트'. 실패하면 이 시즌은 미입고·독촉 판정만 쉰다(발매1 빈칸으로 되돌아가면 오알림).
        #   xlsx(26FW)는 촬샘이 끝난 시즌이라 종전대로 발매1 칸을 본다(30MB 재다운로드 안 함).
        if any(p["shoot_ok"] for p in rows) and season not in SHOOT_LEGACY:
            try:
                skus = parse_shoot(work_req.load_grid(sheets, drive, src["id"], work_req.TAB), season)
                apply_shoot(rows, skus)
                for k, v in skus.items():
                    all_skus.setdefault(k, []).extend(v)
            except Exception as e:
                print(f"::warning::[shoot] {season} 기획시트 촬샘 읽기 실패 — 미입고·D-7 판정 건너뜀: {type(e).__name__}: {e}")
                for p in rows:
                    p["shoot_hold"] = True
        plans += rows
    print(f"[shoot] 다른 시즌 파일의 같은 발매로 완료 처리 {fill_cross(plans, all_skus)}건")

    # 입고 — 전 상품 ASN 품번×납품일 집계(240일, 중계)
    from soo.hero_ops import asn_ingest, dbx_relay
    dbx_relay.configure(sheets, "asn_style", max_age_h=30)
    try:
        arows = dbx_relay.rows(asn_ingest.ASN_STYLE_SQL, print)
    finally:
        dbx_relay._cfg["sheets"] = None
    if len(arows) < 1000:
        raise RuntimeError(f"품번별 ASN {len(arows)}행 < 1000 — 부분 결과 의심")
    asn = collections.defaultdict(list)          # 품번 → [(납품예정일, 통보량)]
    wms = collections.defaultdict(list)          # 품번 → [(입고확정일, 확정량)] — WMS 업체 입고를 품번으로 바로(ASN 무관)
    for kind, sty_, col_, d_, q_ in arows:
        e = work_req.norm_date(_ymd(d_))
        if e:
            (wms if kind == "wms" else asn)[str(sty_ or "").strip()].append((e, _num(q_), str(col_ or "").strip()))
    # 분배 — 품번-컬러 요약을 품번으로 접는다(받은 매장은 컬러 합집합)
    stores = {str(s["shop_no"]): s for s in _read_tab(sheets, "_OPS_STORES")}
    in_list = {k for k, s in stores.items() if s.get("in_list") == "Y"}
    dist = collections.defaultdict(list)         # 품번 → [(최근 출고일, 출고, 받은 목록 매장들)] (컬러별)
    for d in _read_tab(sheets, "_OPS_DIST"):
        sh = {p[0] for p in (x.split(":") for x in str(d.get("shops", "")).split(","))
              if len(p) >= 2 and _num(p[1]) > 0 and p[0] in in_list}
        dist[str(d.get("style", "")).strip()].append(
            (work_req.norm_date(_ymd(d.get("last_dt"))), _num(d.get("done_qty")), sh, str(d.get("color", "")).strip()))
    log = release_log.fetch(sheets)
    pre_log = release_log.fetch_preorder(sheets)
    no_detail, pending, integrated = release_log.fetch_detail(sheets)   # 상세 빈 UID · 대기 UID · 통합 UID 품번
    uids = load_uids(sheets)
    # 작업의뢰 '스타일명' 이 빈 행은 비제스트 상품명으로 채운다(사용자 지시 2026-10-26). 실패해도 이름만 빈 채로 계속.
    try:
        bz_names = release_log.fetch_names(sheets)
    except Exception as e:
        print(f"[plan] ⚠ 비제스트 상품명 실패 — 빈 이름 그대로 진행: {type(e).__name__}: {e}")
        bz_names = {}
    filled = collections.Counter()
    for p in plans:
        if not p["name"]:
            p["name"] = bz_names.get(p["style"], "")
            filled["비제스트로 채움" if p["name"] else "못 채움"] += 1
    print("[plan] 빈 스타일명 " + (" · ".join(f"{k} {v}" for k, v in sorted(filled.items())) or "0"))
    # 히어로 이름 — 화면 딱지 '히어로 · 라이트다운'(사용자 지시 2026-10-23 "MAIN 말고 히어로라고").
    #   작업의뢰 '히어로' 칸(MAIN/SUB)은 26FW 에만 있어 HERO STY 매핑으로 보강한다(27SS 에도 붙게).
    from soo.hero_ops.inbound_board import build_pumbon2hero
    try:
        p2h = build_pumbon2hero(sheets)
    except Exception as e:                 # 딱지만 빠질 뿐 파이프라인은 계속
        print(f"[plan] ⚠ 히어로 매핑 실패 — 딱지 없이 진행: {type(e).__name__}: {e}")
        p2h = {}

    cnt = collections.Counter()
    grid = []
    for p in sorted(plans, key=lambda x: (x["plan"] or _dt.date(2100, 1, 1), x["style"])):
        sty, plan = p["style"], p["plan"]
        offline_only, online_only = "오프라인전용" in p["type"], "온라인전용" in p["type"]
        u = sorted(uids.get(sty, ()))
        # ★이번 발매 컬러(사용자 지적 2026-10-23 MWFTL8A05 — 10/21 은 새 컬러 WH 발매인데 기존 컬러 9/1 입고가 붙었다).
        #   이미 판매중: 발매일 −7일 이전엔 판매중 전환이 없고 −7~+30일에 전환된 UID. 아직 발매 전: 등록/판매 대기 UID.
        #   못 가르면(같은 UID 재발매 등) 전 컬러. 입고·상세·분배는 이 컬러만 본다.
        launch_u = []
        # ①아이템마스터 컬러별 발매일(B열)이 이 발매일 ±7일인 컬러 — 기획MD팀이 컬러마다 적는 값이라 가장 정확하다
        #   (사용자 지적 2026-10-23 MEFSC0A26: 10/7 행에 11/4 발매 컬러 ET·NN 이 섞여 '상세 미등록'으로 보였다).
        if plan:
            launch_u = [x for x in u if x in UID_PLAN and abs((UID_PLAN[x] - plan).days) <= EARLY_DAYS]
        # ②없으면 비제스트로 추정 — 대기 컬러는 **아직 안 지난 발매**에만 넣는다(지난 발매엔 다음 발매 대기분이 섞인다)
        if plan and not launch_u:
            for x in u:
                tr = log.get(x, [])
                before = any(t.date() < plan - _dt.timedelta(days=EARLY_DAYS) for t in tr)
                near = any(plan - _dt.timedelta(days=EARLY_DAYS) <= t.date() <= plan + _dt.timedelta(days=30) for t in tr)
                # 통합 UID 품번은 컬러별 UID 가 늘 대기 상태라 '대기 = 이번 발매' 로 보면 안 된다
                if (near and not before) or (x in pending and sty not in integrated and plan >= today):
                    launch_u.append(x)
        launch_u = launch_u or u
        lcols = {UID_COLOR.get(x) for x in launch_u}
        lcols = None if (None in lcols or launch_u == u) else lcols      # 컬러를 모르거나 전 컬러면 품번 전체
        # ★예약발매(사용자 지시 2026-10-23) = **비제스트 '출고예정 구분 → 예약 배송' 설정 이력**(release_log.PREORDER_SQL).
        #   그 스타일 UID(컬러) 중 하나라도 발매일 −30~+14일 안에 예약 배송으로 설정됐으면 예약발매, 예약 출고일도 함께.
        #   작업의뢰 '예발여부'는 보조 근거(src 표기만). ★'판매 시작이 입고보다 먼저'로 추정하던 규칙은 버렸다 —
        #   WMS 확정일 지연·컬러추가(기존 컬러 재고)·신발(WMS 밖 입고) 때문에 시스템 설정과 어긋났다.
        mark = "예발" in p["preorder"]
        ships = []
        pre_by_color = {}
        if plan:
            lo_p, hi_p = plan - _dt.timedelta(days=30), plan + _dt.timedelta(days=14)
            ships = sorted({sd for x in u for (ts, sd) in pre_log.get(x, ()) if lo_p <= ts.date() <= hi_p and sd})
            # ★컬러별로 — 스타일 단위로만 보이면 '9/1 입고인데 왜 예약?'(기존 컬러 입고 · 새 컬러만 예약)이 된다(사용자 지적 MWFTL8A05)
            pre_by_color = {}
            for x in launch_u:                                              # 이번 발매 컬러
                hits = [sd for (ts, sd) in pre_log.get(x, ()) if lo_p <= ts.date() <= hi_p and sd]
                if hits:
                    pre_by_color[UID_COLOR.get(x, '통합')] = hits[-1]          # 그 컬러의 마지막 예약 설정 = 현재 예약 출고일
            # ★예약발매 딱지(Y)는 **이번 발매 컬러 전부**가 예약일 때만(사용자 확정 2026-10-23 'A안').
            #   MWFTL8A05 10/21 행 = WH 1컬러 발매(DR·EC·BK 는 8/12 발매)라 WH 예약 → 그 발매는 예약발매가 맞다.
            #   (한때 '스타일 전 컬러' 기준으로 바꿨다가 되돌림.) 통합 UID 품번은 온라인 상품 = 통합 UID 라 그것만 센다.
            base = [x for x in u if x not in UID_COLOR] if sty in integrated else launch_u
            base = base or launch_u
            n_pre = sum(1 for x in base if any(lo_p <= ts.date() <= hi_p for (ts, _) in pre_log.get(x, ())))
            sysp = any(lo_p <= ts.date() <= hi_p for x in u for (ts, _) in pre_log.get(x, ()))
        else:
            sysp, n_pre, base = False, 0, u
        # 일부만 예약이면 'P' — 화면은 딱지 대신 'WH 예약 배송 11/02' 한 줄.
        pre = ("Y" if base and n_pre >= len(base) else "P") if sysp else ""
        pre_src = ("비제스트+작업의뢰" if mark else "비제스트") if sysp else ("작업의뢰만(비제스트 설정 없음)" if mark else "")
        pre_ship = " · ".join(f"{c} {d[4:6]}/{d[6:8]}" for c, d in sorted(pre_by_color.items())) if plan and ships else ""
        old = bool(plan) and plan < today - _dt.timedelta(days=DATA_DAYS)
        old_inb = bool(plan) and plan < today - _dt.timedelta(days=INB_DATA_DAYS)
        lo_a = plan + _dt.timedelta(days=ASN_WINDOW[0]) if plan else None
        # ★작업의뢰 상품입고 예정일이 창보다 앞서면 그 2주 전까지 넓힌다 — 발매 117일 전에 들어온 컬러추가
        #   (MEEFP9A07 BE 6/5 입고 · 9/30 발매)가 '입고 전'으로 보였다(사용자 지적 2026-10-23). 컬러 단위라 섞일 위험은 작다.
        if plan and p["inb_plan"] and p["inb_plan"] - _dt.timedelta(days=14) < lo_a:
            lo_a = p["inb_plan"] - _dt.timedelta(days=14)
        hi_a = plan + _dt.timedelta(days=ASN_WINDOW[1]) if plan else None
        # ★예약발매는 판매를 먼저 켜고 물건이 나중에 온다 — 발매 +30일 창이면 예약 출고일이 늦은 건(10/21 발매·11/24 출고)이
        #   입고가 들어와도 영영 '입고 전'으로 남는다(사용자 지적 2026-10-23). 예약 출고일 +30일까지 늘린다. 딱지는 그대로.
        if plan and ships:
            last_ship = max(_dt.datetime.strptime(x, "%Y%m%d").date() for x in ships)
            hi_a = max(hi_a, last_ship + _dt.timedelta(days=ASN_WINDOW[1]))
        xs = [x for x in asn.get(sty, ()) if plan and lo_a <= x[0] <= hi_a and (lcols is None or x[2] in lcols)]
        ws = [x for x in wms.get(sty, ()) if plan and lo_a <= x[0] <= hi_a and (lcols is None or x[2] in lcols)]
        a = {"q": sum(x[1] for x in xs), "r": sum(x[1] for x in ws),
             "last": max((x[0].isoformat() for x in xs), default=""),
             "rlast": max((x[0].isoformat() for x in ws), default=""),
             "rfirst": min((x[0] for x in ws), default=None),
             "afirst": min((x[0] for x in xs), default=None)}
        inb_missing = ""
        if lcols:
            got = {x[2] for x in ws}
            miss = sorted(c for c in lcols if c not in got)
            inb_missing = " · ".join(miss)
        else:
            miss = []
        if a["r"] > 0 and miss:
            inb = "일부 입고"
        elif a["r"] > 0:
            inb = "입고 완료"
        elif a["q"] > 0:
            inb = "ASN 통보"
        elif old_inb:
            inb = "기록 없음"
        else:
            inb = "입고 전"
        # 온라인 — 발매일 −7 이후 첫 판매중 전환
        at = None
        if plan:
            lo = plan - _dt.timedelta(days=EARLY_DAYS)
            ts = sorted(t for x in u for t in log.get(x, ()) if t.date() >= lo)
            at = ts[0] if ts else None
        if offline_only:
            on = "제외"
        elif at:
            on = "판매중"
        elif not u:
            on = "UID 없음"
        elif plan and plan < today:
            on = "미전환"
        else:
            on = "예정"
        ys = [y for y in dist.get(sty, ()) if plan and y[0] and y[0] >= plan + _dt.timedelta(days=DIST_FROM)
              and (lcols is None or y[3] in lcols)]
        dd = {"q": sum(y[1] for y in ys), "shops": set().union(*[y[2] for y in ys]) if ys else set(),
              "last": max((y[0].isoformat() for y in ys), default="")}
        n_sh = len(dd["shops"])
        if online_only:
            ds = "제외"
        elif n_sh >= max(1, int(len(in_list) * 0.9)):
            ds = "완료"
        elif n_sh > 0:
            ds = "진행"
        elif old:
            ds = "기록 없음"
        elif plan and plan <= today:
            ds = "미분배"
        else:
            ds = "출고 전"
        # 상세페이지 — 스타일 UID(컬러) 중 비제스트 상세 본문이 등록된 수. UID 가 아예 없으면 상품 자체가 미등록.
        if sty in integrated:              # 온라인 = 통합 UID 하나 — 그 상세 본문이 기준
            d_done, d_total = (1 if integrated[sty] else 0), 1
            d_missing = "" if integrated[sty] else "통합 UID"
        else:
            d_done, d_total = sum(1 for x in launch_u if x not in no_detail), len(launch_u)
            d_missing = " · ".join(sorted(UID_COLOR.get(x, '통합') for x in launch_u if x in no_detail))
        if offline_only:
            dst = "제외"
        elif not u and sty not in integrated:
            dst = "상품 미등록"
        elif d_done >= d_total:
            dst = "완료"
        elif d_done == 0:
            dst = "작업 전"
        else:
            dst = "진행"
        risk = []
        if plan:
            dleft = (plan - today).days
            if 0 <= dleft <= DETAIL_RISK_DAYS and dst in ("작업 전", "진행", "상품 미등록"):
                risk.append(f"상세페이지 미등록({d_missing or '상품 코드 없음'}) D-{dleft}")
            # ★예약발매(이번 발매 컬러 전부 예약)는 물건이 나중에 오는 게 정상 — 입고 위험에서 뺀다(사용자 지시 2026-10-23)
            if 0 <= dleft <= INBOUND_RISK_DAYS and inb == "입고 전" and pre != "Y":
                risk.append(f"입고 흔적 없음 D-{dleft}")
            if dleft < 0 and on in ("미전환",):
                risk.append(f"발매일 지났는데 미전환 D+{-dleft}")
        # ★예약발매는 위 입고 조건에서 빠지니 예약 출고일 기준으로 따로 본다 — 출고 D-3 인데 그 컬러가 아직 안 들어왔으면 위험.
        #   컬러를 못 가르면(통합·lcols 없음) 스타일 입고 상태로. Y·P 모두(사용자 지시 2026-10-29).
        late = []
        for c, d in sorted(pre_by_color.items()):
            sleft = (_dt.datetime.strptime(d, "%Y%m%d").date() - today).days
            if not (-PRESHIP_RISK_DAYS[1] <= sleft <= PRESHIP_RISK_DAYS[0]):
                continue
            notin = (c in miss) if (lcols and c != '통합') else inb not in ("입고 완료",)
            if notin:
                late.append((sleft, c))
        if late:
            sl = min(x[0] for x in late)
            risk.append(f"예약 출고 전 미입고({' · '.join(c for _, c in late)}) 출고 " + (f"D-{sl}" if sl >= 0 else f"D+{-sl}"))
        if pre_src:
            cnt["preorder:" + pre_src] += 1
        for r_ in risk:
            cnt["risk:" + r_.split("(")[0].split(" D")[0]] += 1
        cnt[p["season"]] += 1
        grid.append([p["season"], plan.isoformat() if plan else "", sty, p["line"], p["item"], p["type"], p["hero"],
                     p["name"], p["sku"], p["plan_qty"],
                     p["inb_plan"].isoformat() if p["inb_plan"] else "", p["inb_manual"].isoformat() if p["inb_manual"] else "",
                     int(a["q"]), int(a["r"]), a["last"], a["rlast"],
                     at.strftime("%Y-%m-%d %H:%M") if at else "", str((at.date() - plan).days) if at and plan else "",
                     len(u), int(dd["q"]), n_sh, len(in_list), dd["last"],
                     inb, on, ds, " · ".join(risk), p["issue"][:200], p["sourcing"], p["note"],
                     p2h.get(sty, ""), a["rfirst"].isoformat() if a["rfirst"] else "", pre, pre_src, pre_ship,
                     dst, d_done, d_total, d_missing, " · ".join(sorted(lcols)) if lcols else "", inb_missing,
                     p["shoot_plan"].isoformat() if p.get("shoot_plan") else "", p.get("shoot_done", "")])
    return grid, cnt, plans


# ── 발매일 변경 감지(사용자 지시 2026-10-23 "발매일이 변경되면 알람") ─────────────────────────────
#   매 실행 (시즌, 품번) → 발매일 목록 스냅샷을 `_OPS_PLAN_SNAP` 에 두고, 직전 스냅샷과 비교한 차이를 `_OPS_PLAN_CHG` 원장에 남긴다.
#   한 품번이 여러 발매 행(컬러추가·재발매)을 가지므로 날짜 **집합**으로 비교: 빠진 날 ↔ 생긴 날을 순서대로 짝지어 '변경'.
#   짝이 안 맞는 추가·삭제는 기록하지 않는다(사용자 지시 — 기존 일정이 바뀐 것만 알림). 스냅샷에 없던 시즌도 무시.
#   ★반쯤 읽힌 시트가 '대량 변경'으로 보이지 않게 — 변경이 품번의 10%(최소 30건)를 넘으면 기록·스냅샷 갱신 없이 경고만.
#   알림 = 수영님 DM(notify.DEFAULT_TARGET), KST 08~20시에만 — 밤에 감지된 건 원장에 쌓였다가 아침 첫 실행에 나간다.
SNAP_TAB = "_OPS_PLAN_SNAP"
CHG_TAB = "_OPS_PLAN_CHG"
CHG_HEADER = ["detected_at", "season", "style", "name", "kind", "old", "new", "notified"]
# ★수신자 — 지금은 수영님 DM 한 명(사용자 지시 2026-10-23 "일단 나한테, 나중에 받는 사람을 엄청 늘려야"). 늘릴 땐 여기에
#   Slack ID 를 더하면 된다(담당자별로 자기 건만 보내려면 _notify_pending 에서 품번 → 담당자 매핑으로 묶을 것 — asn_notify 참조).
CHG_RECIPIENTS = ["U09BU1F85TR"]


# 알림 라우팅용 스타일 맥락 — (시즌, 품번) → (구분, 소싱담당). main 이 build() 결과로 채운다.
_CTX: dict[tuple[str, str], tuple[str, str]] = {}
_ROUTER: list = []


def set_ctx(plans: list[dict]) -> None:
    for p in plans:
        k = (p["season"], p["style"])
        line, src = _CTX.get(k, ("", ""))
        ln = p.get("line", "")
        # 잡화(ME) 온라인실 — ①작업의뢰 '성별구분'(27SS 제품, 남성/여성) ②비면 상품명 '우먼즈' → 여성(사용자 11/17).
        #   둘 다 없으면(신발 공용 등) 온라인실 없음
        if p["style"].startswith("ME"):
            gd = (p.get("gender") or "").strip()
            if gd in ("남성", "여성"):
                ln = gd
            elif "우먼즈" in (p.get("name") or ""):
                ln = "여성"
        _CTX[k] = (line or ln, src or p.get("sourcing", ""))


def _ctx_of(r: list) -> tuple[str, str, str]:
    line, src = _CTX.get((r[1], r[2])) or next((v for k, v in _CTX.items() if k[1] == r[2]), ("", ""))
    return r[2], line, src


def _router(sheets):
    if not _ROUTER:
        _ROUTER.append(alert_route.Router(sheets, APP_SHEET_ID))
    return _ROUTER[0]


def _snapshot(grid: list[list]) -> dict[str, dict]:
    ix = {h: i for i, h in enumerate(HEADER)}
    out: dict[str, dict] = {}
    for r in grid:
        k = f"{r[ix['season']]}|{r[ix['style']]}"
        e = out.setdefault(k, {"dates": [], "name": r[ix["name"]]})
        if r[ix["plan"]]:
            e["dates"].append(r[ix["plan"]])
    for e in out.values():
        e["dates"].sort()
    return out


def _ensure(sheets, tab: str, header: list) -> list[list]:
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title)").execute()
    if not any(x["properties"]["title"] == tab for x in meta["sheets"]):
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"addSheet": {"properties": {
            "title": tab, "hidden": True, "gridProperties": {"rowCount": 3000, "columnCount": len(header)}}}}]}).execute()
        sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{tab}'!A1", valueInputOption="RAW",
                                              body={"values": [header]}).execute()
        return []
    return sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{tab}'!A2:{_col(len(header))}").execute().get("values", [])


def track_changes(sheets, grid: list[list], now: _dt.datetime, notify: bool = True) -> list[list]:
    """스냅샷 비교 → 변경 원장 append + 스냅샷 교체 + (시간대면) 미발송분 DM. 새로 기록한 변경 행을 돌려준다."""
    cur = _snapshot(grid)
    prev_rows = _ensure(sheets, SNAP_TAB, ["key", "name", "dates"])
    prev = {r[0]: {"name": r[1] if len(r) > 1 else "", "dates": [d for d in (r[2] if len(r) > 2 else "").split(",") if d]}
            for r in prev_rows if r}
    stamp = now.strftime("%Y-%m-%d %H:%M")
    events: list[list] = []
    if prev:
        prev_seasons = {k.split("|", 1)[0] for k in prev}
        for k in sorted(set(cur) | set(prev)):
            season, sty = k.split("|", 1)
            if season not in prev_seasons:
                continue
            a = list(prev.get(k, {}).get("dates", []))
            b = list(cur.get(k, {}).get("dates", []))
            rem = [d for d in a if d not in b or a.count(d) > b.count(d)]
            add = [d for d in b if d not in a or b.count(d) > a.count(d)]
            rem, add = sorted(set(rem)), sorted(set(add))
            name = (cur.get(k) or prev.get(k) or {}).get("name", "")
            # ★'변경'만 기록한다(사용자 지시 2026-10-23 "원래 적혀 있던 일정이 바뀌었을 때만") — 새 발매 행 추가(컬러추가 등)·
            #   행 삭제·미정→날짜 확정은 알림 대상이 아니다. 빠진 날 ↔ 생긴 날이 짝을 이룰 때만 = 기존 일정이 옮겨진 것.
            for o_, n_ in zip(rem, add):
                events.append([stamp, season, sty, name, "변경", o_, n_, ""])
        limit = max(30, int(len(cur) * 0.1))
        if len(events) > limit:
            print(f"[plan] ⚠ 발매일 변화 {len(events)}건 > 한도 {limit} — 시트를 반쯤 읽은 것으로 보고 기록·스냅샷 갱신을 건너뛴다")
            return []
    else:
        print(f"[plan] 발매일 스냅샷 첫 생성 — 변경 비교는 다음 실행부터 ({len(cur):,}품번)")
    if events:
        _ensure(sheets, CHG_TAB, CHG_HEADER)
        sheets.spreadsheets().values().append(   # ★OVERWRITE — INSERT_ROWS 는 다른 탭 참조를 민다([[CLAUDE 1-6]])
            spreadsheetId=APP_SHEET_ID, range=f"'{CHG_TAB}'!A1", valueInputOption="RAW",
            insertDataOption="OVERWRITE", body={"values": events}).execute()
        print(f"[plan] 발매일 변화 {len(events)}건 기록 — " + " · ".join(f"{e[2]} {e[4]} {e[5] or '-'}→{e[6] or '-'}" for e in events[:8]))
    snap = [["key", "name", "dates"]] + [[k, v["name"], ",".join(v["dates"])] for k, v in sorted(cur.items())]
    sheets.spreadsheets().values().clear(spreadsheetId=APP_SHEET_ID, range=f"'{SNAP_TAB}'!A1:C", body={}).execute()
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    sp = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == SNAP_TAB)
    if sp["gridProperties"]["rowCount"] < len(snap) + 100:
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": sp["sheetId"], "gridProperties": {"rowCount": len(snap) + 500}},
            "fields": "gridProperties.rowCount"}}]}).execute()
    sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{SNAP_TAB}'!A1", valueInputOption="RAW",
                                          body={"values": snap}).execute()
    if notify and 8 <= now.hour < 20:
        _notify_pending(sheets, now)
    return events


def format_changes(rows: list[list], now: _dt.datetime, test: bool = False, who: list[str] | None = None) -> str:
    """원장 행(CHG_HEADER 순서) → 슬랙 본문. 시험 발송·실발송이 같은 함수를 쓴다. who = 줄마다 붙일 '(→ 받을 사람)'."""
    todo = [(i, r) for i, r in enumerate(rows)]
    md = lambda x: f"{int(x[5:7])}/{int(x[8:10])}" if x else "-"
    lines = []
    for k, (_, r) in enumerate(todo):
        old, new = (r[5] if len(r) > 5 else ""), (r[6] if len(r) > 6 else "")
        verb = {"변경": f"{md(old)} → {md(new)}", "추가": f"{md(new)} 발매 추가", "삭제": f"{md(old)} 발매 빠짐"}.get(r[4], r[4])
        lines.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — {verb}" + (who[k] if who else ""))
    # ★문구(사용자 지시 2026-10-23) — 건수·'작업의뢰 발매시트 · 감지' 같은 딱딱한 머리말과 날 URL 은 빼고,
    #   한 줄 안내 + 담당자 문의 안내 + 슬랙 링크 글자('발매 캘린더 보러가기')로.
    # 슬랙 이모지(사용자 요청 2026-10-23) — 슬랙 알림 한정. 대시보드 화면은 무신사 톤이라 이모지 금지([[CLAUDE 3-10]]).
    msg = (("[시험] " if test else "") + ":spiral_calendar_pad: 발매일이 변경되었어요!\n" + "\n".join(lines)
           + "\n:speech_balloon: 자세한 사유는 담당자에게 문의 부탁드려요!"
           + "\n:point_right: <https://hero-master-app.vercel.app/ops?tab=cal|발매 캘린더 보러가기>")
    return msg


def send_changes(msg: str, label: str = "발매일 변경 알림", targets: list[str] | None = None) -> int:
    """targets(기본 CHG_RECIPIENTS) 전원에게 DM. 성공 수를 돌려준다(토큰 없으면 0 — 로컬 시험).

    ★보내는 봇 = **MUSINSA STANDARD MDP 봇**(사용자 지시 2026-10-23 — 히어로 봇과 분리). 토큰 = Secret SLACK_MDP_BOT_TOKEN
      (로컬 = hero_bot/secrets.yaml `mdp_bot_token`). 히어로 봇 토큰엔 chat:write.customize 가 없어 이름만 바꾸는 건 불가였다.
      히어로 봇 토큰으로 폴백하지 않는다 — 조용히 다른 이름으로 나가느니 안 보내고 원장에 남겨 다음 실행에 다시 보낸다.
    """
    import os
    tok = os.environ.get("SLACK_MDP_BOT_TOKEN", "").strip()
    if not tok:
        print(f"[plan] SLACK_MDP_BOT_TOKEN 없음 — {label} 스킵(원장엔 미발송으로 남는다)")
        return 0
    from soo import persona
    mdp = persona.Persona(**{**persona.RANKING_BOT.__dict__, "slack_username": None, "slack_icon_emoji": None, "slack_icon_url": None})
    ok = 0
    targets = CHG_RECIPIENTS if targets is None else targets
    for target in targets:
        try:
            if alert_route.send_parts(lambda m: persona.send_slack(m, bot_token=tok, target=target, persona=mdp), msg):
                ok += 1
        except Exception as e:
            print(f"[plan] {label} 실패({target}): {type(e).__name__}: {e}")
    print(f"[plan] {label} {ok}/{len(targets)}명")
    return ok


def _notify_pending(sheets, now: _dt.datetime) -> None:
    _ensure(sheets, CHG_TAB, CHG_HEADER)            # 변경이 한 번도 없었으면 원장 탭이 아직 없다
    rows = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{CHG_TAB}'!A2:H").execute().get("values", [])
    todo = [(i, r) for i, r in enumerate(rows) if len(r) >= 5 and not (r[7] if len(r) > 7 else "").strip()]
    if not todo:
        return
    # 받는 팀 = 기획·디자인·콘텐츠마케팅·온라인실·오프라인실(사용자 지시 2026-11-17, alert_route.ROUTES)
    ok = alert_route.deliver(todo, "launch_chg", _ctx_of, _router(sheets),
                             lambda rs, who=None: format_changes(rs, now, who=who),
                             lambda m, lb, t: send_changes(m, label=lb, targets=t), "발매일 변경 알림")
    if not ok:                           # ★기록은 발송 성공 시에만([[CLAUDE 1-3]]) — 실패분은 다음 실행에 다시 나간다
        print(f"[plan] 발매일 변경 알림 미발송 {len(todo)}건 — 원장에 '보냄' 표시 안 함")
        return
    sent = ("" if alert_route.ALERT_LIVE else "TEST ") + now.strftime("%Y-%m-%d %H:%M")
    data = [{"range": f"'{CHG_TAB}'!H{i + 2}", "values": [[sent]]} for i, _ in todo if i in ok]
    sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID,
                                               body={"valueInputOption": "RAW", "data": data}).execute()
    print(f"[plan] 발매일 변경 알림 {len(todo)}건 발송")


# ── 상품 입고 예정일 변경 감지(사용자 지시 2026-12-04) ─────────────────────────────────────────────
#   배경: 발매 예정 리스트 RAW 탭을 작업의뢰에서 자동으로 채우게 되면서 콘텐츠가 손으로 고치던 과정이 없어졌다 →
#   기획시트에서 바뀐 걸 콘텐츠가 '알람으로' 알아야 한다(사용자 "기획실에서 아무 알람없이 바꾸면 안 되지 않아?").
#   발매일·촬샘일 변경은 이미 콘텐츠에 가고, 빠져 있던 게 **상품(실제 상품) 입고 예정일** — 발매일 뒤로 밀리면 예약발매로 바뀐다.
#   방식 = 발매일 변경과 같다: (시즌, 품번) → 입고 예정일 집합 스냅샷, 빠진 날 ↔ 생긴 날 짝만 '변경'(미정→확정·추가·삭제는 X).
#   ★이미 발매가 끝난 품번(발매일이 전부 오늘 이전)은 원장에도 안 적는다 — 지난 일정의 사후 정리는 소음.
#   수신 = 발매일 변경과 같은 팀(launch_chg). 소싱은 바꾸는 주체라 뺀다(촬샘일 변경과 같은 이유).
#   ★INB_CHG_LIVE=False 동안은 수영님 DM 시험본만, 원장에 'TEST …'. LIVE 로 바꿔도 TEST 행은 다시 보내지 않는다([[CLAUDE 1-3]]).
INB_SNAP_TAB = "_OPS_INB_SNAP"
INB_CHG_TAB = "_OPS_INB_CHG"
INB_CHG_HEADER = ["detected_at", "season", "style", "name", "kind", "old", "new", "launch", "notified"]
INB_CHG_LIVE = False


def _inb_snapshot(grid: list[list]) -> dict[str, dict]:
    ix = {h: i for i, h in enumerate(HEADER)}
    out: dict[str, dict] = {}
    for r in grid:
        k = f"{r[ix['season']]}|{r[ix['style']]}"
        e = out.setdefault(k, {"dates": set(), "launch": set(), "name": r[ix["name"]]})
        if r[ix["inb_plan"]]:
            e["dates"].add(r[ix["inb_plan"]])
        if r[ix["plan"]]:
            e["launch"].add(r[ix["plan"]])
    return {k: {"name": v["name"], "dates": sorted(v["dates"]), "launch": sorted(v["launch"])} for k, v in out.items()}


def inb_events(cur: dict[str, dict], prev: dict[str, dict], today: _dt.date, stamp: str) -> list[list]:
    """스냅샷 둘 → 원장 행. 순수 함수(시험용)."""
    events: list[list] = []
    prev_seasons = {k.split("|", 1)[0] for k in prev}
    for k in sorted(set(cur) & set(prev)):
        season, sty = k.split("|", 1)
        if season not in prev_seasons:
            continue
        launch = cur[k]["launch"]
        upcoming = [d for d in launch if d >= today.isoformat()]
        if launch and not upcoming:
            continue                                  # 발매 끝난 품번
        a, b = prev[k]["dates"], cur[k]["dates"]
        rem, add = sorted(set(a) - set(b)), sorted(set(b) - set(a))
        for o_, n_ in zip(rem, add):
            events.append([stamp, season, sty, cur[k]["name"], "변경", o_, n_, (upcoming or [""])[0], ""])
    return events


def track_inb(sheets, grid: list[list], now: _dt.datetime, notify: bool = True) -> list[list]:
    """상품 입고 예정일 스냅샷 비교 → 원장 append + 스냅샷 교체 + (시간대면) 미발송분 발송."""
    cur = _inb_snapshot(grid)
    prev_rows = _ensure(sheets, INB_SNAP_TAB, ["key", "name", "dates", "launch"])
    prev = {r[0]: {"name": r[1] if len(r) > 1 else "", "dates": [d for d in (r[2] if len(r) > 2 else "").split(",") if d]}
            for r in prev_rows if r}
    events: list[list] = []
    if prev:
        events = inb_events(cur, prev, now.date(), now.strftime("%Y-%m-%d %H:%M"))
        limit = max(30, int(len(cur) * 0.1))
        if len(events) > limit:
            print(f"[plan] ⚠ 입고 예정일 변화 {len(events)}건 > 한도 {limit} — 반쯤 읽은 것으로 보고 기록·스냅샷 갱신을 건너뛴다")
            return []
    else:
        print(f"[plan] 입고 예정일 스냅샷 첫 생성 — 변경 비교는 다음 실행부터 ({len(cur):,}품번)")
    if events:
        _ensure(sheets, INB_CHG_TAB, INB_CHG_HEADER)
        sheets.spreadsheets().values().append(   # ★OVERWRITE([[CLAUDE 1-6]])
            spreadsheetId=APP_SHEET_ID, range=f"'{INB_CHG_TAB}'!A1", valueInputOption="RAW",
            insertDataOption="OVERWRITE", body={"values": events}).execute()
        print(f"[plan] 입고 예정일 변화 {len(events)}건 기록 — " + " · ".join(f"{e[2]} {e[5]}→{e[6]}" for e in events[:8]))
    snap = [["key", "name", "dates", "launch"]] + [[k, v["name"], ",".join(v["dates"]), ",".join(v["launch"])] for k, v in sorted(cur.items())]
    sheets.spreadsheets().values().clear(spreadsheetId=APP_SHEET_ID, range=f"'{INB_SNAP_TAB}'!A1:D", body={}).execute()
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    sp = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == INB_SNAP_TAB)
    if sp["gridProperties"]["rowCount"] < len(snap) + 100:
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": sp["sheetId"], "gridProperties": {"rowCount": len(snap) + 500}},
            "fields": "gridProperties.rowCount"}}]}).execute()
    sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{INB_SNAP_TAB}'!A1", valueInputOption="RAW",
                                          body={"values": snap}).execute()
    if notify and 8 <= now.hour < 20:
        _notify_inb(sheets, now)
    return events


def format_inb(rows: list[list], test: bool = False, who: list[str] | None = None) -> str:
    """원장 행(INB_CHG_HEADER) → 슬랙 본문. 새 입고일이 발매일보다 늦으면 '예약발매 확인' 꼬리."""
    md = lambda x: f"{int(x[5:7])}/{int(x[8:10])}" if x else "-"
    lines = []
    for k, r in enumerate(rows):
        old, new, launch = r[5], r[6], (r[7] if len(r) > 7 else "")
        tail = f" (발매 {md(launch)})" if launch else ""
        if launch and new > launch:
            tail = f" — 발매일 {md(launch)}보다 늦어요, 예약발매 확인 필요"
        lines.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — {md(old)} → {md(new)}{tail}" + (who[k] if who else ""))
    return (("[시험] " if test else "") + ":package: 상품 입고 예정일이 변경되었어요!\n" + "\n".join(lines)
            + "\n:speech_balloon: 자세한 사유는 담당 소싱에게 문의 부탁드려요!"
            + "\n:point_right: <https://hero-master-app.vercel.app/ops?tab=cal|발매 캘린더 보러가기>")


def _notify_inb(sheets, now: _dt.datetime) -> None:
    _ensure(sheets, INB_CHG_TAB, INB_CHG_HEADER)
    rows = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{INB_CHG_TAB}'!A2:I").execute().get("values", [])
    todo = [(i, r) for i, r in enumerate(rows) if len(r) >= 7 and not (r[8] if len(r) > 8 else "").strip()]
    if not todo:
        return
    if INB_CHG_LIVE and alert_route.ALERT_LIVE:
        ok = alert_route.deliver(todo, "inb_chg", _ctx_of, _router(sheets),
                                 lambda rs, who=None: format_inb(rs, who=who),
                                 lambda m, lb, t: send_changes(m, label=lb, targets=t), "입고 예정일 변경 알림")
        tag = ""
    else:                                # 시험 — 수영님 DM 한 통
        ok = {i for i, _ in todo} if send_changes(format_inb([r for _, r in todo], test=True),
                                                  label="입고 예정일 변경 알림[TEST]", targets=alert_route.STRATEGY_DM) else set()
        tag = "TEST "
    if not ok:                           # 기록은 발송 성공 시에만([[CLAUDE 1-3]])
        print(f"[plan] 입고 예정일 변경 알림 미발송 {len(todo)}건 — 원장에 '보냄' 표시 안 함")
        return
    sent = tag + now.strftime("%Y-%m-%d %H:%M")
    data = [{"range": f"'{INB_CHG_TAB}'!I{i + 2}", "values": [[sent]]} for i, _ in todo if i in ok]
    sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"valueInputOption": "RAW", "data": data}).execute()
    print(f"[plan] 입고 예정일 변경 알림 {len(data)}건 발송({'LIVE' if not tag else 'TEST'})")


# ── 촬샘 입고 알림(사용자 지시 2026-11-11) ────────────────────────────────────────────────────
#   ①예정일 변경 — 발매일 변경과 같은 방식(스냅샷 날짜 집합 비교, 빠진 날↔생긴 날 짝만 '변경'). 담당 소싱을 같이 적는다.
#     ('누가 바꿨는지'는 칸 단위 편집자를 API 로 못 읽어 담당 소싱으로 대신 — 사용자 확정)
#   ②미입고 — 예정일이 하루 이상 지났는데 '실 입고일' 칸이 비어 있으면 한 번. 키 = (시즌, 품번, 예정일) 원장 dedup.
#     '어제'만 보지 않고 원장에 없는 지난 건 전부를 본다 — 주말·CI 빠진 날도 다음 실행에 잡힌다([[CLAUDE 1-3]]).
#     ★첫 실행엔 이미 밀린 건을 '기준선'으로만 적고 보내지 않는다(11/11 실측 27SS 21건).
#   ③사전(독촉) — 예정일 D-7 이내(오늘~+7일)인데 실 입고일 빈칸이면 한 번(사용자 지시 2026-11-13 "소싱이 늦어져도 본인도
#     모르거나 노티가 없다 — D-1주에 담당 소싱·담당 기획MD 에게만 '제대로 들어오는 거 맞나요?'"). 11/11 의 'D-3 사전 알림 안 함'을
#     사용자가 이 목적(일정 확인 독촉)으로 바꿨다. 키 = (시즌, 품번, 예정일) — 예정일이 바뀌면 새 날짜로 다시 한 번.
#     수신 = 그 품번의 소싱(PLM sc_nm ∪ 발매1 '소싱담당' — 둘이 다른 품번이 있어 합집합) + 기획MD(PLM md_nm), 사람별 자기 건만.
#     ★alert_route.ALERT_LIVE=False(배포 전)면 수영님에게만 '→ 받을 사람' 을 붙여 보내고 원장에 'TEST …' 로 적는다.
#       LIVE 로 바꾸면 'TEST' 건 중 아직 예정일 전·미입고인 것은 실담당자에게 다시 나간다(테스트 발송이 원장을 소비하지 않게 [[CLAUDE 1-3]]).
#   알림(①②) = CHG_RECIPIENTS DM · MDP 봇 · KST 08~20시(발매일 변경과 같음). 배포 때 관련 팀 전원으로 넓힐 예정(사용자 11/13).
SHOOT_SNAP_TAB = "_OPS_SHOOT_SNAP"
SHOOT_TAB = "_OPS_SHOOT_CHG"
SHOOT_HEADER = ["detected_at", "season", "style", "name", "kind", "old", "new", "sourcing", "notified", "md", "channel"]
# ── 촬샘 채널 게시(사용자 지시 2026-12-03) ─────────────────────────────────────────────────────
#   개인 DM 은 그대로 두고, 변경·미입고 두 알림을 콘텐츠x생산팀 샘플문의 채널에 **추가로** 올린다. 담당 소싱을 태그해
#   콘텐츠가 소싱에게 1:1로 묻고 전달하던 '연락 허브' 일을 봇이 대신한다(도원님 R&R 제안 덱 '콘텐츠 업무 범위' 문제).
#   원장 K열 'channel' 로 DM 과 따로 dedup — DM 성공·채널 실패(또는 반대)가 서로를 막지 않는다.
#   ★SHOOT_CHANNEL_LIVE=False 면 수영님 DM 으로 시험본만(태그는 '@이름' 글자, 실제 멘션 X), 원장에 'TEST …'.
#     LIVE 로 바꿔도 'TEST' 행은 다시 올리지 않는다 — 밀린 걸 한꺼번에 채널에 풀지 않는다([[CLAUDE 1-3]]).
#   ★SINCE 이전 원장 행(기능 전에 쌓인 것)과 '기준선' 행은 올리지 않는다. 감지 4일 지난 행도 건너뛴다(낡은 건 소음).
SHOOT_CHANNEL = "C044Q5JFGBA"          # #커머스콘텐츠x생산팀-샘플문의 (비공개 — MDP 봇 초대 필요)
SHOOT_CHANNEL_LIVE = True    # 2026-12-03 사용자 지시 — 콘텐츠(양도원님) OK 후 채널 실게시 개시
SHOOT_CHANNEL_SINCE = "2026-12-03"
SHOOT_CHANNEL_KINDS = ("변경", "미입고")
SHOOT_GRACE_DAYS = 1      # 예정일 + 1일부터 미입고
SHOOT_MISS_MAX_DAYS = 3   # 미입고는 D+3 까지 매일, 최대 3회(사용자 지시 2026-11-18 — 다음날 한 번만 X)
SHOOT_MISS_MONDAY_DAYS = SHOOT_MISS_MAX_DAYS + 2   # 토·일엔 미입고를 안 보내고, 그 이틀에 걸린 건은 월요일에 한 통으로(사용자 지시 2026-11-23)
SHOOT_NEAR_KIND = "발매임박"  # ④ 발매 D-21 이내인데 콘텐츠 입고 완료 없음(사용자 지시 2026-12-29)
SHOOT_NEAR_DAYS = 21
SHOOT_NEAR_GAP = 7           # 촬샘 예정일이 발매 7일 전보다 늦으면 예정일 전이라도 알린다
SHOOT_NEAR_MAX = 120        # 실측 약 24품번(12/29)
SHOOT_NEAR_LIVE = True       # 사용자 승인 2026-12-29 — 개인 DM 없이 SHOOT_CHANNEL 에만, 소싱·기획MD 태그
SHOOT_NEAR_SINCE = "2026-12-30"   # 이 날 08시부터 채널 게시(그 전 실행은 수영님 DM 시험 그대로)
SHOOT_REMIND_DAYS = 7     # 예정일 D-7 이내 진입 시 사전 독촉(사용자 지시 2026-11-13)
# ★수신 라우팅·LIVE 스위치는 alert_route(ALERT_LIVE · ROUTES) — 네 알림이 한 스위치를 쓴다(2026-11-17)


def _read_opt(sheets, tab: str, ncol: int) -> list[list] | None:
    """탭이 없으면 None(드라이런은 탭을 만들지 않는다)."""
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title)").execute()
    if not any(x["properties"]["title"] == tab for x in meta["sheets"]):
        return None
    return sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{tab}'!A2:{_col(ncol)}").execute().get("values", [])


def _shoot_owners(p: dict, owners: dict[str, dict]) -> tuple[str, str]:
    """(소싱, 기획MD) 이름 문자열 ', ' 구분.
    소싱 = **작업의뢰 발매1 '소싱담당'이 정본**(사용자 결정 11/13 — PLM sc_nm 과 13건 중 8건이 달랐고, 니트는 발매1 의 김우진(소싱/니트)이 맞음).
    발매1 칸이 비었을 때만 PLM sc_nm 폴백. 기획MD = PLM md_nm."""
    from soo.hero_ops.asn_notify import _names
    o = owners.get(p["style"], {})
    sc = _names(p.get("sourcing")) or _names(o.get("sc"))
    return ", ".join(sc), ", ".join(_names(o.get("md")))


def _shoot_in(p: dict) -> str:
    """예정일 기준 알림(D-7·미입고)의 '들어옴' — 콘텐츠 입고 완료 또는 업체 수령."""
    return p.get("shoot_done") or p.get("shoot_recv") or ""


def near_items(plans: list[dict], today: _dt.date) -> dict[tuple, dict]:
    """발매 D-21 이내(오늘~)인데 콘텐츠 '입고 완료'가 빈 발매 → {(시즌, 품번, 발매일): {name, src, state}}.
    촬샘 예정일 유무와 무관하다 — 예정일이 빈칸이면 D-7·미입고 알림이 원리상 못 잡는다(2026-12-29 1/6 발매 24SKU)."""
    out: dict[tuple, dict] = {}
    for p in plans:
        d = p.get("plan")
        if (not d or not 0 <= (d - today).days <= SHOOT_NEAR_DAYS or p["season"] in SHOOT_LEGACY
                or not p.get("shoot_ok") or p.get("shoot_hold") or p["shoot_done"]):
            continue
        sk = p.get("shoot_skus") or []
        miss = [r for done, r in sk if not done]
        ds = sorted(x for x in (work_req.norm_date(r) for r in miss) if x)
        sp = p.get("shoot_plan")
        if not ds and sp and today <= sp <= d - _dt.timedelta(days=SHOOT_NEAR_GAP):
            continue                          # 예정일이 아직 안 지났고 발매까지 여유도 있다 — 예정일이 지나면 그때 잡힌다
        st = (f"업체 수령 {ds[-1].month}/{ds[-1].day}" if ds and len(ds) == len(miss)
              else f"일부만 업체 수령({len(ds)}/{len(miss)})" if ds
              else f"예정 {p['shoot_plan'].month}/{p['shoot_plan'].day}" if p.get("shoot_plan") else "예정일도 빈칸")
        out.setdefault((p["season"], p["style"], d.isoformat()),
                       {"name": p["name"], "src": p.get("sourcing", ""), "md": p.get("shoot_md", ""), "state": st if sk else f"기획시트에 줄 없음 · {st}"})
    return out


def format_near(rows: list[list], today: _dt.date, test: bool = False, tags=None) -> str:
    """발매일별로 묶어 한 통. 상태(G열)는 감지 때 글자. tags(행) → 태그 줄이면 같은 담당끼리 태그를 한 번만 적는다(채널용)."""
    by: dict[str, list[list]] = collections.defaultdict(list)
    for r in rows:
        by[r[5]].append(r)
    body = []
    for d in sorted(by):
        x = _dt.date.fromisoformat(d)
        body.append(f"*{x.month}/{x.day} 발매 (D-{(x - today).days})*")
        last = None
        for r in sorted(by[d], key=lambda r: (tags(r) if tags else "", r[2])):
            if tags:
                if tags(r) != last:
                    last = tags(r)
                    body.append(last)
                body.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — {r[6]}")
                continue
            who = " · ".join(y for y in (f"소싱 {r[7]}" if r[7] else "", f"MD {r[9]}" if len(r) > 9 and r[9] else "") if y)
            body.append(f":small_orange_diamond: {r[2]} {r[3][:30]} — {r[6]}" + (f" ({who})" if who else ""))
    # 키즈는 12/29 까지 '입고 완료' 칸을 쓴 적이 없다(397SKU 중 0) — 빼지 않고 표시를 부탁한다(사용자 12/29)
    kids = ("\n:point_right: 키즈도 콘텐츠에 전달되면 '입고 완료' 칸에 꼭 표시해 주세요. 표시가 없으면 계속 미입고로 잡혀요."
            if any(str(r[2]).startswith("MK") for r in rows) else "")
    return (("[시험] " if test else "") + ":rotating_light: 발매가 3주 안으로 다가왔는데 촬샘이 콘텐츠에 입고됐다는 표시가 없어요\n"
            + "\n".join(body)
            + "\n:point_right: 아직 전달 전이면 콘텐츠마케팅에 전달해 주시고, 일정이 어려우면 발매일을 미리 조율해 주세요."
            + "\n:point_right: 이미 전달됐으면 작업의뢰 '기획시트' 촬영샘플 '입고 완료' 칸에 날짜를 적어 주세요." + kids
            + "\n:point_right: <https://hero-master-app.vercel.app/ops?tab=cal|발매 캘린더 보러가기>")


def _near_tags(router, r: list) -> str:
    """'<@U…> (소싱) · <@U…> (MD)' — Slack ID 가 없으면 '@이름'. PLM 에 MD 가 없으면 기획시트 MD(원장 J열)."""
    o = router.owners.setdefault(r[2], {})
    if not o.get("md"):
        o["md"] = r[9]
    who = [(role, n, sid) for role, n, sid in router.who("shoot_near", *_ctx_of(r)) if n]
    out = [" ".join(f"<@{sid}>" if sid else f"@{n}(ID 없음)" for x, n, sid in who if x == role) + f" ({ko})"
           for role, ko in (("sc", "소싱"), ("md", "MD")) if any(x == role for x, _, _ in who)]
    return " · ".join(out) or "(담당 미지정)"


def _notify_near(sheets, now: _dt.datetime, rows: list[list], col: str, near: dict[tuple, dict]) -> None:
    """'발매임박' 발송 — 샘플문의 채널 한 곳(사용자 지시 2026-12-29, 개인 DM 없음). SINCE 전이면 수영님 DM 시험, 원장 'TEST …'.
    LIVE 가 되면 TEST 로 보낸 건 중 아직 미입고인 것도 채널에 한 번 나간다."""
    live = SHOOT_NEAR_LIVE and now.date().isoformat() >= SHOOT_NEAR_SINCE

    def due(r):
        n = (r[8] if len(r) > 8 else "").strip()
        return (not n or (live and n.startswith("TEST"))) and (r[1], r[2], r[5]) in near

    todo = [(i, list(r) + [""] * (len(SHOOT_HEADER) - len(r))) for i, r in enumerate(rows)
            if len(r) >= 6 and r[4] == SHOOT_NEAR_KIND and due(r)]
    if not todo:
        return
    for _, r in todo:
        r[6] = near[(r[1], r[2], r[5])]["state"]      # 보내는 시점의 상태로
    tags = None
    if live:
        router = _router(sheets)
        tags = lambda r: _near_tags(router, r)
    msg = format_near([r for _, r in todo], now.date(), test=not live, tags=tags)
    if not send_changes(msg, label="촬샘 발매임박 " + ("채널" if live else "알림[TEST]"),
                        targets=[SHOOT_CHANNEL] if live else alert_route.STRATEGY_DM):
        print(f"[shoot] 촬샘 발매임박 알림 미발송 {len(todo)}건 — 원장에 '보냄' 표시 안 함")
        return
    tag = ("LIVE " if live else "TEST ") + now.strftime("%Y-%m-%d %H:%M")
    sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"valueInputOption": "RAW", "data": [
        {"range": f"'{SHOOT_TAB}'!{col}{i + 2}", "values": [[tag]]} for i, _ in todo]}).execute()
    print(f"[shoot] 촬샘 발매임박 알림 {len(todo)}건 발송({tag.split()[0]})")


def shoot_events(plans: list[dict], snap_rows: list[list] | None, ledger: list[list] | None,
                 now: _dt.datetime, owners: dict[str, dict] | None = None) -> tuple[list[list], list[list], dict]:
    """(새 원장 행, 새 스냅샷 행, 통계). 원장 행 notified 칸: '' = 보낼 것 · '기준선' = 첫 실행 밀린 건."""
    today, stamp = now.date(), now.strftime("%Y-%m-%d %H:%M")
    cur: dict[str, dict] = {}
    for p in plans:
        if not p.get("shoot_ok"):
            continue
        e = cur.setdefault(f"{p['season']}|{p['style']}", {"dates": set(), "name": p["name"], "src": "", "done": 0})
        if p["shoot_plan"]:
            e["dates"].add(p["shoot_plan"].isoformat())
        e["src"] = e["src"] or p["sourcing"]
        e["done"] += bool(_shoot_in(p))
    events: list[list] = []
    st = {"styles": len(cur), "done_now": sum(v["done"] for v in cur.values())}
    # ① 예정일 변경
    if snap_rows:
        prev = {r[0]: [d for d in (r[2] if len(r) > 2 else "").split(",") if d] for r in snap_rows if r}
        st["done_prev"] = sum(int(r[3]) for r in snap_rows if len(r) > 3 and str(r[3]).isdigit())
        prev_seasons = {k.split("|", 1)[0] for k in prev}
        chg = []
        for k in sorted(set(cur) & set(prev)):
            season, sty = k.split("|", 1)
            if season not in prev_seasons:
                continue
            a, b = set(prev[k]), cur[k]["dates"]
            for o_, n_ in zip(sorted(a - b), sorted(b - a)):
                chg.append([stamp, season, sty, cur[k]["name"], "변경", o_, n_, cur[k]["src"], ""])
        limit = max(30, int(len(cur) * 0.1))
        if len(chg) > limit:
            print(f"[shoot] ⚠ 촬샘 예정일 변화 {len(chg)}건 > 한도 {limit} — 반쯤 읽은 것으로 보고 변경 기록 건너뜀")
            chg = []
        events += chg
    # ② 미입고 — 완료 칸이 통째로 비면(반쯤 읽기·열 이동) 무더기 오알림이 난다 → 직전 대비 완료 수가 20% 넘게 줄면 건너뜀
    if snap_rows and st.get("done_prev", 0) >= 20 and st["done_now"] < st["done_prev"] * 0.8:
        print(f"[shoot] ⚠ 실 입고일 기입 {st['done_prev']}→{st['done_now']} 급감 — 미입고 판정 건너뜀")
    else:
        # 키별 원장 기록일 — D+1~D+3 동안 실 입고일이 계속 비면 하루 한 번씩 최대 3회(사용자 지시 2026-11-18)
        seen: dict[tuple, set] = collections.defaultdict(set)
        for r in ledger or []:
            if len(r) > 5 and r[4] == "미입고":
                seen[(r[1], r[2], r[5])].add(str(r[0])[:10])
        first = ledger is None
        miss = {}
        # ★주말엔 원장 행도 만들지 않는다 — 만들면 월요일에 토·일 행이 함께 나가고 3회 한도도 소진된다
        max_late = SHOOT_MISS_MONDAY_DAYS if today.weekday() == 0 else SHOOT_MISS_MAX_DAYS
        for p in ([] if today.weekday() >= 5 else plans):
            sp = p.get("shoot_plan")
            late = (today - sp).days if sp else -1
            if not p.get("shoot_ok") or not sp or _shoot_in(p) or p.get("shoot_hold") or late < SHOOT_GRACE_DAYS:
                continue
            k = (p["season"], p["style"], sp.isoformat())
            days = seen.get(k, set())
            # 처음 보는 건은 늦어도 한 번(CI 빠진 날 보전) · 이미 보낸 건은 D+3 이내·하루 한 번·합 3회까지
            if not days or (late <= max_late and len(days) < SHOOT_MISS_MAX_DAYS and today.isoformat() not in days):
                miss.setdefault(k, [stamp, *k[:2], p["name"], "미입고", k[2], "", p["sourcing"], "기준선" if first else ""])
        events += sorted(miss.values(), key=lambda r: (r[5], r[2]))
        # ③ 사전(D-7 이내) — 같은 급감 가드 안에 둔다(완료 칸이 통째로 비면 무더기 독촉이 나간다)
        seen_r = {(r[1], r[2], r[5]) for r in (ledger or []) if len(r) > 5 and r[4] == "사전"}
        pre = {}
        for p in plans:
            sp = p.get("shoot_plan")
            if not p.get("shoot_ok") or not sp or _shoot_in(p) or p.get("shoot_hold") or not 0 <= (sp - today).days <= SHOOT_REMIND_DAYS:
                continue
            k = (p["season"], p["style"], sp.isoformat())
            if k not in seen_r and k not in pre:
                sc, md = _shoot_owners(p, owners or {})
                pre[k] = [stamp, *k[:2], p["name"], "사전", k[2], "", sc, "", md]
        events += sorted(pre.values(), key=lambda r: (r[5], r[2]))
    # ④ 발매임박 — 발매일 기준(예정일이 빈칸이어도 잡는다). (시즌, 품번, 발매일)마다 한 번, 주말엔 만들지 않는다
    if today.weekday() < 5:
        seen_n = {(r[1], r[2], r[5]) for r in (ledger or []) if len(r) > 5 and r[4] == SHOOT_NEAR_KIND}
        items = near_items(plans, today)
        if len(items) > SHOOT_NEAR_MAX:     # 완료 칸이 통째로 비면(반쯤 읽기) 무더기 오알림
            print(f"::warning::[shoot] 발매임박 {len(items)}건 > {SHOOT_NEAR_MAX} — 반쯤 읽은 것으로 보고 건너뜀")
            items = {}
        for k, v in sorted(items.items(), key=lambda x: (x[0][2], x[0][1])):
            if k not in seen_n:
                sc, md = _shoot_owners({"style": k[1], "sourcing": v["src"]}, owners or {})
                events.append([stamp, k[0], k[1], v["name"], SHOOT_NEAR_KIND, k[2], v["state"], sc, "", md or v["md"]])
    snap = [[k, v["name"], ",".join(sorted(v["dates"])), v["done"]] for k, v in sorted(cur.items())]
    return events, snap, st


def format_shoot(rows: list[list], kind: str, test: bool = False, who: list[str] | None = None) -> str:
    """who = 줄마다 붙일 '(→ 받을 사람)'(시험본·수영님 사본). 담당자에게 가는 본문엔 없다."""
    md = lambda x: f"{int(x[5:7])}/{int(x[8:10])}" if x else "-"
    src = lambda r: f" (소싱 {r[7]})" if len(r) > 7 and r[7] else ""
    lines = []
    for k, r in enumerate(rows):
        tail = who[k] if who else ""
        if kind == "사전":
            d = (_dt.date.fromisoformat(r[5]) - _kst_now().date()).days
            lines.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — 예정 {md(r[5])} (D-{d}){tail}")
            continue
        what = f"{md(r[5])} → {md(r[6])}" if kind == "변경" else f"예정 {md(r[5])}" + (f" (D+{(_kst_now().date() - _dt.date.fromisoformat(r[5])).days})" if kind == "미입고" else "")
        lines.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — {what}{src(r) if not tail else ''}{tail}")
    if kind == "변경":
        head, tail = ":camera: 촬샘 입고일자가 변경되었어요!", ":speech_balloon: 자세한 사유는 담당 소싱에게 문의 부탁드려요!"
    elif kind == "사전":
        head = ":camera: 촬샘 입고 D-7 예정인 스타일이에요!"
        tail = (":point_right: 일정대로 들어오는 게 맞나요? 변경이 필요하면 작업의뢰 시트 촬샘 예정일 업데이트 및 "
                "관련 분들께 노티 부탁드려요!")
    else:
        head = ":warning: 촬샘 입고 예정일이 지났는데 아직 입고 완료 표시가 없어요"
        tail = (":point_right: 꼭 스케줄대로 들어왔는지 확인 부탁드려요!\n"
                ":point_right: 촬샘 입고 완료된 거면 작업의뢰 '기획시트' 촬영샘플 '입고 완료' 칸에 꼭 표시해주세요!")
    # 링크 — 발매일 변경과 같은 발매 캘린더(사용자 11/17 "촬샘 알림에도 붙여")
    return (("[시험] " if test else "") + head + "\n" + "\n".join(lines) + "\n" + tail
            + "\n:point_right: <https://hero-master-app.vercel.app/ops?tab=cal|발매 캘린더 보러가기>")


def track_shoot(sheets, plans: list[dict], now: _dt.datetime, apply: bool) -> list[list]:
    snap_rows = _read_opt(sheets, SHOOT_SNAP_TAB, 4)
    ledger = _read_opt(sheets, SHOOT_TAB, len(SHOOT_HEADER))
    from soo.hero_ops import asn_notify
    owners = asn_notify.load_owners(sheets)          # PLM `데이터` + `_OPS_CAT` 원장 보충(ASN 알림과 같은 경로)
    events, snap, st = shoot_events(plans, snap_rows, ledger, now, owners)
    ck = collections.Counter((r[4], r[8] or "보낼 것") for r in events)
    print(f"[shoot] 품번 {st['styles']:,} · 실입고 기입 {st['done_now']}(직전 {st.get('done_prev', '-')}) · "
          + (" · ".join(f"{k[0]}/{k[1]} {v}" for k, v in sorted(ck.items())) or "새 건 없음")
          + ("" if snap_rows else " · 스냅샷 첫 생성(변경 비교는 다음 실행부터)"))
    for r in events[:10]:
        print("   ", r[1], r[2], r[3][:20], r[4], r[5], "→" if r[6] else "", r[6], r[7], r[8])
    if not apply:
        near = [r for r in events if r[4] == SHOOT_NEAR_KIND]
        if near:
            print("--- 미리보기(발매임박) ---\n" + format_near(near, now.date(), test=True))
        for kind in ("변경", "미입고", "사전"):
            todo = [r for r in events if r[4] == kind and not r[8]]
            if todo:
                print(f"--- 미리보기({kind}) ---\n" + format_shoot(todo, kind, test=True))
                if kind in SHOOT_CHANNEL_KINDS:
                    print(f"--- 채널 미리보기({kind}) ---\n" + format_shoot_channel(todo, kind, lambda n: "@" + n, test=True))
        return events
    _ensure(sheets, SHOOT_TAB, SHOOT_HEADER)      # ★건이 없어도 만든다 — 원장 탭 유무가 '첫 실행(기준선)' 판정이다
    _fix_header(sheets)
    if events:
        sheets.spreadsheets().values().append(   # ★OVERWRITE([[CLAUDE 1-6]])
            spreadsheetId=APP_SHEET_ID, range=f"'{SHOOT_TAB}'!A1", valueInputOption="RAW",
            insertDataOption="OVERWRITE", body={"values": events}).execute()
    _ensure(sheets, SHOOT_SNAP_TAB, ["key", "name", "dates", "done"])
    sheets.spreadsheets().values().clear(spreadsheetId=APP_SHEET_ID, range=f"'{SHOOT_SNAP_TAB}'!A1:D", body={}).execute()
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    sp = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == SHOOT_SNAP_TAB)
    if sp["gridProperties"]["rowCount"] < len(snap) + 100:
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": sp["sheetId"], "gridProperties": {"rowCount": len(snap) + 500}},
            "fields": "gridProperties.rowCount"}}]}).execute()
    sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{SHOOT_SNAP_TAB}'!A1", valueInputOption="RAW",
                                          body={"values": [["key", "name", "dates", "done"]] + snap}).execute()
    if 8 <= now.hour < 20:
        open_keys = {(p["season"], p["style"], p["shoot_plan"].isoformat()) for p in plans
                     if p.get("shoot_ok") and p.get("shoot_plan") and not _shoot_in(p) and not p.get("shoot_hold")}
        _notify_shoot(sheets, now, open_keys, near_items(plans, now.date()))
    return events


def _fix_header(sheets) -> None:
    """11/11 에 만든 원장은 9열 — 사전 알림용 'md' 열(J)을 머리말에 붙인다(행 구조 불변, 열만 뒤에 [[CLAUDE 1-6]])."""
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    sp = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == SHOOT_TAB)
    if sp["gridProperties"]["columnCount"] < len(SHOOT_HEADER):
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": sp["sheetId"], "gridProperties": {"columnCount": len(SHOOT_HEADER)}},
            "fields": "gridProperties.columnCount"}}]}).execute()
    h = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID,
                                           range=f"'{SHOOT_TAB}'!A1:{_col(len(SHOOT_HEADER))}1").execute().get("values", [[]])
    if (h[0] if h else []) != SHOOT_HEADER:
        sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{SHOOT_TAB}'!A1", valueInputOption="RAW",
                                              body={"values": [SHOOT_HEADER]}).execute()


def format_shoot_channel(rows: list[list], kind: str, tag, test: bool = False) -> str:
    """채널용 — 소싱별로 묶고 그 소싱을 태그한다. tag(이름) → '<@U…>' 또는 '@이름'."""
    md = lambda x: f"{int(x[5:7])}/{int(x[8:10])}" if x else "-"
    today = _kst_now().date()
    groups: dict[tuple, list[list]] = collections.OrderedDict()
    uniq: dict[tuple, list] = {}
    for r in rows:                       # 같은 (품번, 예정일)이 날마다 쌓였으면 마지막 한 줄만
        uniq[(r[1], r[2], r[5], r[6] if len(r) > 6 else "")] = r
    for r in uniq.values():
        groups.setdefault(tuple(alert_route._names(r[7] if len(r) > 7 else "")), []).append(r)
    body = []
    for names, rs in groups.items():
        body.append(" ".join(tag(x) for x in names) if names else "(소싱 미지정)")
        for r in rs:
            what = (f"{md(r[5])} → {md(r[6])}" if kind == "변경"
                    else f"예정 {md(r[5])} (D+{(today - _dt.date.fromisoformat(r[5])).days})")
            body.append(f":small_orange_diamond: [{r[1]}] {r[2]} {r[3][:30]} — {what}")
    if kind == "변경":
        head = ":camera: 촬샘 입고 예정일이 바뀌었어요"
        tail = ":point_right: 콘텐츠: 촬영 일정에 영향이 있으면 이 메시지 스레드에서 바로 조율해 주세요."   # 소싱 사유 요청 줄은 사용자 지시로 뺌(12/03)
    else:
        head = ":warning: 촬샘 입고 예정일이 지났는데 아직 입고 표시가 없어요"
        tail = (":point_right: 소싱 - 들어왔으면 작업의뢰 '기획시트' *촬영샘플 업체 수령일*에 날짜를, "
                "일정이 바뀌었으면 *촬영샘플 입고 예정일*을 고쳐 주세요. 시트에 적으면 다음 알림부터 빠져요.")
    return (("[채널 시험 — 실제론 #커머스콘텐츠x생산팀-샘플문의] " if test else "") + head + "\n"
            + "\n".join(body) + "\n" + tail)


def _post_channel(sheets, now: _dt.datetime, rows: list[list], kind: str) -> None:
    """원장 행 중 채널에 아직 안 올린 kind 건을 한 통으로 올린다(DM 과 별개 dedup — K열)."""
    ci = SHOOT_HEADER.index("channel")
    floor = max(SHOOT_CHANNEL_SINCE, (now.date() - _dt.timedelta(days=4)).isoformat())

    def due(r):
        r = list(r) + [""] * (len(SHOOT_HEADER) - len(r))
        return (r[4] == kind and str(r[0])[:10] >= floor and r[8].strip() != "기준선" and not r[ci].strip())

    todo = [(i, r) for i, r in enumerate(rows) if len(r) >= 6 and due(r)]
    if not todo:
        return
    router = _router(sheets)

    def tag(name: str) -> str:
        sid = router._sid(name) or router.ids.get(name, "")
        return f"<@{sid}>" if (SHOOT_CHANNEL_LIVE and sid) else f"@{name}" + ("" if sid else "(ID 없음)")

    msg = format_shoot_channel([r for _, r in todo], kind, tag, test=not SHOOT_CHANNEL_LIVE)
    target = SHOOT_CHANNEL if SHOOT_CHANNEL_LIVE else alert_route.STRATEGY_DM[0]
    if not send_changes(msg, label=f"촬샘 {kind} 채널", targets=[target]):
        print(f"[shoot] ⚠ 촬샘 {kind} 채널 게시 실패 {len(todo)}건 — 봇이 채널 멤버인지 확인(원장 표시 안 함, 다음 실행에 재시도)")
        return
    stamp = ("LIVE " if SHOOT_CHANNEL_LIVE else "TEST ") + now.strftime("%Y-%m-%d %H:%M")
    sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"valueInputOption": "RAW", "data": [
        {"range": f"'{SHOOT_TAB}'!{_col(ci + 1)}{i + 2}", "values": [[stamp]]} for i, _ in todo]}).execute()
    print(f"[shoot] 촬샘 {kind} 채널 게시 {len(todo)}건({stamp.split()[0]})")


def _notify_shoot(sheets, now: _dt.datetime, open_keys: set | None = None, near: dict | None = None) -> None:
    # ★토·일엔 촬샘 알림 3종 모두 보내지 않는다(사용자 지시 2026-11-23). notified 빈칸인 행은 월요일 첫 발송 시각에 나간다
    if now.weekday() >= 5:
        print("[shoot] 주말 — 촬샘 알림 발송 보류(월요일에 발송)")
        return
    _ensure(sheets, SHOOT_TAB, SHOOT_HEADER)
    rows = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID,
                                              range=f"'{SHOOT_TAB}'!A2:{_col(len(SHOOT_HEADER))}").execute().get("values", [])
    col = _col(SHOOT_HEADER.index("notified") + 1)    # I — 'md' 열(J)이 붙어도 notified 는 I
    _notify_remind(sheets, now, rows, col, open_keys or set())
    try:
        _notify_near(sheets, now, rows, col, near or {})
    except Exception as e:
        print(f"::warning::[shoot] 촬샘 발매임박 알림 오류: {type(e).__name__}: {e}")
    for kind in SHOOT_CHANNEL_KINDS:        # 채널 게시는 DM 과 독립 — DM 실패해도 채널은 나간다
        try:
            _post_channel(sheets, now, rows, kind)
        except Exception as e:
            print(f"::warning::[shoot] 촬샘 {kind} 채널 게시 오류: {type(e).__name__}: {e}")
    for kind in ("변경", "미입고"):          # '사전' 은 _notify_remind(사람별)
        todo = [(i, r) for i, r in enumerate(rows) if len(r) >= 6 and r[4] == kind and not (r[8] if len(r) > 8 else "").strip()]
        if not todo:
            continue
        route = "shoot_chg" if kind == "변경" else "shoot_miss"     # 변경 = 기획·콘텐츠만(소싱은 바꾸는 주체, 사용자 11/17)
        ok = alert_route.deliver(todo, route, _ctx_of, _router(sheets),
                                 lambda rs, who=None, kind=kind: format_shoot(rs, kind, who=who),
                                 lambda m, lb, t: send_changes(m, label=lb, targets=t), f"촬샘 {kind} 알림")
        if not ok:
            print(f"[shoot] 촬샘 {kind} 알림 미발송 {len(todo)}건 — 원장에 '보냄' 표시 안 함")   # 기록은 성공 시에만
            continue
        sent = ("" if alert_route.ALERT_LIVE else "TEST ") + now.strftime("%Y-%m-%d %H:%M")
        sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"valueInputOption": "RAW", "data": [
            {"range": f"'{SHOOT_TAB}'!{col}{i + 2}", "values": [[sent]]} for i, _ in todo if i in ok]}).execute()
        print(f"[shoot] 촬샘 {kind} 알림 {len(todo)}건 발송")


def _notify_remind(sheets, now: _dt.datetime, rows: list[list], col: str, open_keys: set) -> None:
    """사전(D-7) 독촉 발송. 보낼 행 = kind '사전' · 아직 미입고·같은 예정일(open_keys) · notified 빈칸(LIVE 땐 'TEST…'도).
    받는 사람·TEST/LIVE 는 alert_route.deliver(route 'shoot_pre' = 기획·소싱)."""
    stamp = now.strftime("%Y-%m-%d %H:%M")
    today = now.date()

    def due(r):
        n = (r[8] if len(r) > 8 else "").strip()
        if not (not n or (alert_route.ALERT_LIVE and n.startswith("TEST"))):
            return False
        try:
            left = (_dt.date.fromisoformat(r[5]) - today).days
        except ValueError:
            return False
        return left >= 0 and (r[1], r[2], r[5]) in open_keys

    todo = [(i, r) for i, r in enumerate(rows) if len(r) >= 6 and r[4] == "사전" and due(r)]
    if not todo:
        return
    sent_rows = alert_route.deliver(todo, "shoot_pre", _ctx_of, _router(sheets),
                                    lambda rs, who=None: format_shoot(rs, "사전", test=not alert_route.ALERT_LIVE, who=who),
                                    lambda m, lb, t: send_changes(m, label=lb, targets=t), "촬샘 사전(D-7) 알림")
    label = "LIVE" if alert_route.ALERT_LIVE else "TEST"
    if not sent_rows:
        print(f"[shoot] 촬샘 사전 알림 미발송 {len(todo)}건 — 원장에 '보냄' 표시 안 함")
        return
    sheets.spreadsheets().values().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"valueInputOption": "RAW", "data": [
        {"range": f"'{SHOOT_TAB}'!{col}{i + 2}", "values": [[f"{label} {stamp}"]]} for i in sorted(sent_rows)]}).execute()
    print(f"[shoot] 촬샘 사전 알림 {len(sent_rows)}/{len(todo)}건 발송({label})")


def write(sheets, grid: list[list], label: str) -> None:
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    hit = next((s["properties"] for s in meta["sheets"] if s["properties"]["title"] == TAB), None)
    need = len(grid) + 500
    if hit is None:
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"addSheet": {"properties": {
            "title": TAB, "hidden": True, "gridProperties": {"rowCount": need, "columnCount": len(HEADER), "frozenRowCount": 2}}}}]}).execute()
    elif hit["gridProperties"]["rowCount"] < len(grid) + 2 or hit["gridProperties"]["columnCount"] < len(HEADER):
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": hit["sheetId"], "gridProperties": {"rowCount": need, "columnCount": len(HEADER)}},
            "fields": "gridProperties.rowCount,gridProperties.columnCount"}}]}).execute()
    body = [[label] + [""] * (len(HEADER) - 1), HEADER] + grid
    sheets.spreadsheets().values().clear(spreadsheetId=APP_SHEET_ID, range=f"'{TAB}'!A1:{_col(len(HEADER))}", body={}).execute()
    sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{TAB}'!A1",
                                          valueInputOption="RAW", body={"values": body}).execute()
    back = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{TAB}'!C3:C").execute().get("values", [])
    if len(back) != len(grid):
        raise RuntimeError(f"[{TAB}] 되읽기 {len(back)}행 ≠ 기입 {len(grid)}행")
    print(f"[{TAB}] 기입 {len(grid):,}행 · 되읽기 일치")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    svc = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))
    now = _kst_now()
    grid, cnt, plans = build(svc["sheets"], svc["drive"], now.date())
    print("[plan] " + " · ".join(f"{k} {v:,}" for k, v in sorted(cnt.items())))
    set_ctx(plans)
    if 8 <= now.hour < 20:     # 콘텐츠마케팅 명단 — 하루 한 번 슬랙 소속으로 갱신(실패해도 알림은 기존 명단으로)
        try:
            alert_route.sync_team(svc["sheets"], APP_SHEET_ID, now, apply=a.apply)
        except Exception as e:
            print(f"::warning::[route] 팀 명단 갱신 실패 {type(e).__name__}: {e}")
    if a.apply:
        # 변경 감지는 화면 기입 **뒤에** — 실패하면 예외로 스텝을 실패시켜 워크플로 실패 알림이 오게 한다(조용히 삼키지 않는다).
        write(svc["sheets"], grid, f"발매 파이프라인 · 발매일=시즌 작업의뢰 '발매1' · 입고=WMS 업체 입고(품번) · 예약발매=비제스트 예약 배송 이력 "
                                   f"· 온라인=판매중 전환 · 분배=매장 출고(부문 대시보드 매장 기준) · 생성 {now:%Y-%m-%d %H:%M} KST")
        track_changes(svc["sheets"], grid, now)
        track_inb(svc["sheets"], grid, now)
        track_shoot(svc["sheets"], plans, now, apply=True)
    else:
        track_shoot(svc["sheets"], plans, now, apply=False)
        print("(드라이런 — --apply 로 기입)")


if __name__ == "__main__":
    main()
