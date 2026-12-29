"""26FW 입고 보드 데이터 빌더.

★용어(2026-08-06 사용자 확정) — 두 날짜는 다른 사건이다.
  입고예정 = 오더시트 '생산관리' AK/AL(금주입고일·금주입고량) = 물류센터 도착 계획.
  입고확정 = WMS 데이터에 입고로 잡힌 날/수량. 입고예정일 이후 통상 3~7일 걸린다.
  → 입고예정일이 지났다고 바로 빨간불(미입고)이 아니라, 확정 유예(CONFIRM_GRACE_DAYS)를
     넘겨도 데이터가 0이면 그때 미입고. 히어로는 타이트하게 달력 3일.
  ※ 준비수량(MSTRD 상품MAP)은 '남은 재고 + 추가 발주'라 입고예정과 성격이 다르다 — 같을 이유가 없다.

플랜(입고예정)  = 무탠본부_오더시트 '생산관리' 탭 (SKU=품번-컬러 단위).
실적(입고확정)  = 우선 시트 실입고일/량(AO/AP). DBX WMS(입고일자별) 탭이 생기면 그걸로 대체/보강.

히어로 범위 = MSTRD_26FW 상품MAP '발매스케줄'(품번→시리즈) 15 히어로.
매핑 = 생산관리 신품번(K/M) 또는 품번-컬러 base → 품번 → 히어로.

산출 구조(소스 무관):
INBOUND_BOARD = {
  season, as_of, source, cutoff,
  heroes: [{name, grade, launch, status, plan_total, actual_total, sku_count, skus: [
     {sku, style, name, color, planned:[{date,qty,ordered}], actual:[{date,qty}],
      plan_total, actual_total, ordered_total, status, next_date,
      late_days,        # 미확정 최초 입고예정일로부터 경과일(확정 대기/미입고 배지용)
      short_late}       # 일부 확정인데 잔량이 유예를 넘긴 차수가 있음
  ]}],
  status = 예정 / 확정 대기 / 미입고 / 일부 확정 / 확정 완료
  days: [{date, plan_qty, actual_qty, sku_count}]   # 날짜순 집계(캘린더용)
}
"""
import datetime, re
from collections import defaultdict, OrderedDict

PROD_SID = "13R4gcJ7cDlReY-vwjXZf0kMZ7tC4kr2-S7PC9uziVUQ"   # 무탠본부_오더시트
PROD_TAB = "생산관리"
MAP_SID = "1tvtbz6u3xob_SkZQBH79xX6J8dRpsHAa1-nn-KMeY-g"      # MSTRD_26FW 상품MAP
HERO_STY_TAB = "HERO STY"       # 현행 진실소스(R6 헤더·R7~)
SCHED_TAB = "발매스케줄"          # 구 소스(2026-08 상품MAP에서 삭제됨) — 폴백으로만

GRADE = {'라이트다운':'S','힛탠다드':'S','커브드팬츠':'S',
 '웜 팬츠':'A','빅토리아 울':'A','그리드/메시 플리스':'A','에센셜 플리스':'A','리커버리':'A',
 '헤비다운':'E','슬랙스':'E','데님팬츠':'E','스웨트팬츠':'E','벨트':'E','양말':'E','심리스 브라':'E'}
ALIAS = {'그리드/알파 플리스':'그리드/메시 플리스'}
HERO_ORDER = ['라이트다운','힛탠다드','커브드팬츠','웜 팬츠','빅토리아 울','그리드/메시 플리스',
 '에센셜 플리스','리커버리','헤비다운','데님팬츠','슬랙스','스웨트팬츠','벨트','양말','심리스 브라']

# 생산관리 열(0-based)
C_SKU, C_STYLE_K, C_NAME, C_STYLE_M = 8, 10, 11, 12
C_COLOR, C_ORDQTY = 25, 26
C_PLAN_DATE, C_PLAN_QTY, C_ACT_DATE, C_ACT_QTY = 36, 37, 40, 41

# 26FW 시즌 관련 입고만: 이 날짜 이후 예정/실입고만 포함(상시 히어로 과거 이력 배제)
CUTOFF = datetime.date(2026, 6, 1)

# ★입고확정 유예(달력 일수). 입고예정일 + 이 일수를 넘겨도 확정 데이터가 0이면 '미입고'(빨강).
#   현업 리드타임은 3~7일이지만 히어로는 타이트하게 3일로 확정(2026-08-06 사용자).
CONFIRM_GRACE_DAYS = 3


def _pdate(s):
    """'26-07-31' / '2026-07-31' / '26. 7. 8' → date. 실패 시 None."""
    s = (s or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{2,4})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})", s)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 100:
        y += 2000
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def _num(s):
    s = str(s or "").replace(",", "").strip()
    if not s or s in ("-", "#REF!", "#N/A"):
        return 0
    try:
        return int(round(float(s)))
    except ValueError:
        return 0


def _g(row, j):
    return str(row[j]).strip() if len(row) > j else ""


def build_pumbon2hero(sheets):
    """{품번: 히어로}. 15 히어로 전체(시즌 무관, 캐리오버 포함).

    ★소스 = 상품MAP `HERO STY` 탭(R6 헤더 / R7~ : A·C 품번, B HERO/HERO SUB, D 시리즈).
      실적·매핑 진실소스와 같은 탭이다. 구 소스 `발매스케줄` 탭은 2026-08 상품MAP에서
      **사라졌고**(탭 목록에 없음) 그동안 보드 빌드가 통째로 실패하고 있었다 →
      HERO STY 우선, 없으면 발매스케줄 폴백, 둘 다 안 되면 예외를 올린다(조용한 0 금지).
    """
    def _from_hero_sty():
        rows = sheets.spreadsheets().values().get(
            spreadsheetId=MAP_SID, range=f"'{HERO_STY_TAB}'!A7:H600",
            valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
        out = {}
        for r in rows:
            ser = ALIAS.get(_g(r, 3), _g(r, 3))
            if ser not in GRADE:
                continue
            p = _g(r, 2) or _g(r, 0)
            if p and p != "발주전":
                out[p] = ser
        return out

    def _from_sched():
        rows = sheets.spreadsheets().values().get(
            spreadsheetId=MAP_SID, range=f"'{SCHED_TAB}'",
            valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
        out = {}
        for r in rows[9:]:                   # 헤더 R9, 데이터 R10~
            ser = ALIAS.get(_g(r, 4), _g(r, 4))
            if ser not in GRADE:
                continue
            p = _g(r, 3)
            if p and p != "발주전":
                out[p] = ser
        return out

    for name, fn in (("HERO STY", _from_hero_sty), ("발매스케줄", _from_sched)):
        try:
            p2h = fn()
        except Exception as e:
            print(f"[입고보드] 히어로 매핑 '{name}' 읽기 실패: {type(e).__name__}: {e}")
            continue
        if p2h:
            # ★앱 공통 제외 STY 를 같이 뺀다 — 실적·발매센터는 imc_triggers.MSTRD_STY_EXCLUDE 로 빼는데
            #   보드만 HERO STY 탭을 직접 읽어 협업 STY(MMFDJ9A94)가 라이트다운 입고에 5,700장 남아 있었다(2026-10-13).
            from soo.hero_ops.imc_triggers import MSTRD_STY_EXCLUDE
            _drop = [p for p in p2h if p.split("-")[0] in MSTRD_STY_EXCLUDE]
            for p in _drop:
                p2h.pop(p)
            print(f"[입고보드] 히어로 매핑 소스='{name}' 품번 {len(p2h)}개 · 히어로 {len(set(p2h.values()))}종"
                  + (f" · 제외 {len(_drop)}" if _drop else ""))
            return p2h
    raise RuntimeError("입고 보드 히어로 매핑을 어느 탭에서도 못 읽었습니다 — 상품MAP 탭 구성 확인 필요")


# 읽는 열의 6행 머리말 — 열이 밀리면 조용히 틀린 열을 읽지 말고 멈춘다([[CLAUDE 1-1]]).
PROD_HEADER = {"E": "오더구분", "G": "오더차수", "H": "PO넘버", "I": "품번-컬러", "K": "신품번", "L": "품명",
               "Z": "CL 명", "AA": "발주량", "AK": "금주입고일", "AL": "금주입고량",
               "AE": "준비시즌", "AO": "실입고일", "AP": "실입고량"}


def _read_prod_columns(sheets):
    """생산관리 필요한 열만 batchGet(28k행 부하 감소). 행 인덱스로 정렬."""
    ranges = [f"'{PROD_TAB}'!I7:I", f"'{PROD_TAB}'!K7:M",      # I=8 / K:M=10~12
              f"'{PROD_TAB}'!Z7:AA", f"'{PROD_TAB}'!AK7:AL",   # Z:AA=25~26 / AK:AL=36~37
              f"'{PROD_TAB}'!AO7:AP", f"'{PROD_TAB}'!E7:H",    # AO:AP=40~41 / E:H=오더구분·세부·차수·PO
              f"'{PROD_TAB}'!AE7:AE",                          # AE=준비시즌(2026FW·2027SS)
              f"'{PROD_TAB}'!A6:AP6"]
    res = sheets.spreadsheets().values().batchGet(
        spreadsheetId=PROD_SID, ranges=ranges,
        valueRenderOption="FORMATTED_VALUE").execute()
    vr = res.get("valueRanges", [])
    cols = [v.get("values", []) for v in vr]
    hdr = (cols.pop() or [[]])[0]
    _ci = lambda L: sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(L))) - 1
    bad = {L: (hdr[_ci(L)] if _ci(L) < len(hdr) else "") for L, want in PROD_HEADER.items()
           if want not in str(hdr[_ci(L)] if _ci(L) < len(hdr) else "").replace("\n", " ")}
    if bad:
        raise RuntimeError(f"[생산관리] 6행 머리말이 예상과 다름(열 밀림?) {bad} — 기대 {PROD_HEADER}")
    n = max((len(c) for c in cols), default=0)

    def cell(ci, ri, off=0):
        block = cols[ci]
        return str(block[ri][off]).strip() if ri < len(block) and off < len(block[ri]) else ""

    rows = []
    for ri in range(n):
        rows.append({
            "sku": cell(0, ri),                       # I 품번-컬러
            "style_k": cell(1, ri, 0),                # K 신품번
            "name": cell(1, ri, 1),                   # L 품명
            "style_m": cell(1, ri, 2),                # M 신품번
            "color": cell(2, ri, 0),                  # Z 색상 국문
            "ordqty": cell(2, ri, 1),                 # AA 발주량
            "plan_date": cell(3, ri, 0),              # AK 입고예정일
            "plan_qty": cell(3, ri, 1),               # AL 입고예정량
            "act_date": cell(4, ri, 0),               # AO 실입고일
            "act_qty": cell(4, ri, 1),                # AP 실입고량
            "ord_kind": cell(5, ri, 0),               # E 오더구분
            "ord_no": cell(5, ri, 2),                 # G 오더차수
            "po": cell(5, ri, 3),                     # H PO넘버
            "season": cell(6, ri, 0).replace("20", "", 1) if cell(6, ri, 0)[:2] == "20" else "",   # AE 2026FW → 26FW
        })
    _cap_plans(rows)
    return rows


def _cap_plans(rows) -> None:
    """★한 오더(PO)의 입고예정을 발주량으로 막는다 → r["plan_eff"] (2026-10-29).

    생산관리는 한 PO 를 분할 입고 행으로 쪼개 적는데, 금주입고량이 **겹쳐 적힌다**:
      · 첫 행에 PO 전체(25,000) + 분할 행마다 실제 분량(14,000·8,050·3,270…) → 예정 2배 (MMFNP4A19-LI 4차)
      · 분할 6행에 같은 예정(2,768 / 9/2)이 복사돼 있음 (MMFPK8B70-ML)
      · 발주 62,000 인데 예정 행 합 118,000 — 실입고 28,300+33,700 으로 끝났고 30,000·26,000 행은 옛 예정 (MMFUBBZ01-BK)
    부푼 예정이 FIFO 로 WMS 확정을 먼저 먹어 **뒤 차수가 거짓 '미입고'**가 됐다(10/29 전 상품 미입고 243차수 중 다수).
    규칙: 같은 (품번-컬러, PO 또는 오더구분·차수) 묶음의 예정 합 ≤ max(발주량, 시트 실입고 합).
      실입고가 적힌 행부터 날짜순으로 채우고, 남는 용량만 아직 안 들어온 행에 준다. 발주량이 비면 손대지 않는다."""
    grp = defaultdict(list)
    for i, r in enumerate(rows):
        r["plan_eff"] = _num(r["plan_qty"])
        key = r["po"] or (f"{r['ord_kind']}|{r['ord_no']}" if (r["ord_kind"] or r["ord_no"]) else "")
        if r["sku"] and key:
            grp[(r["sku"], key)].append(r)
    cut_n = cut_q = 0
    for rs in grp.values():
        ordered = max((_num(r["ordqty"]) for r in rs), default=0)
        if not ordered:
            continue
        cap = max(ordered, sum(_num(r["act_qty"]) for r in rs))
        order = sorted(rs, key=lambda r: (0 if _num(r["act_qty"]) else 1, str(_pdate(r["plan_date"]) or "")))
        for r in order:
            take = min(r["plan_eff"], cap)
            if take < r["plan_eff"]:
                cut_n += 1; cut_q += r["plan_eff"] - take
            r["plan_eff"] = take
            cap -= take
    print(f"[생산관리] 오더 {len(grp):,}묶음 · 발주량 넘는 겹친 예정 {cut_n:,}행 {cut_q:,}개 덜어냄")


SALES_SHEET_ID = "1iHH2qG8Uj5vmlC3aXkey96usktWODmguDPD_ToT2rfA"   # 히어로 실적 (자동) — DBX 잡 산출


def load_dbx_actuals(sheets, sheet_id=SALES_SHEET_ID, tab="입고일자별"):
    """DBX '입고일자별' 탭(R1 라벨·R2 헤더·R3~ 데이터) → {품번-컬러: [{date,qty}]}.
    BARCODE 파싱 sku_code가 시트 품번-컬러와 동일 키. dt=yyyyMMdd→ISO. 실패 시 None(=시트 실적 폴백)."""
    try:
        if sheet_id == SALES_SHEET_ID:           # Databricks 직접 추출본(2026-12-29~)
            from soo.hero_ops import sales_direct
            vals = sales_direct.values(tab)
        else:
            vals = sheets.spreadsheets().values().get(
                spreadsheetId=sheet_id, range=f"'{tab}'!A2:G200000",
                valueRenderOption="UNFORMATTED_VALUE").execute().get("values", [])
    except Exception as e:
        print(f"[입고일자별] 읽기 실패 → 시트 실적 폴백: {type(e).__name__}: {e}")
        return None
    if not vals:
        return None
    hdr = [str(c).strip() for c in vals[0]]
    idx = {h: i for i, h in enumerate(hdr)}
    if "sku_code" not in idx or "dt" not in idx or "inbound_qty" not in idx:
        print(f"[입고일자별] 헤더 예상과 다름: {hdr} → 폴백")
        return None
    out = defaultdict(list)
    for row in vals[1:]:
        def gv(k):
            i = idx[k]
            return row[i] if i < len(row) else ""
        sku = str(gv("sku_code")).strip()
        dt = str(gv("dt")).strip()
        dt = dt.split(".")[0]                       # 20260601.0 방어
        qty = _num(gv("inbound_qty"))
        if sku and len(dt) == 8 and qty:
            out[sku].append({"date": f"{dt[:4]}-{dt[4:6]}-{dt[6:8]}", "qty": qty})
    # 같은 날짜 병합
    for sku, arr in out.items():
        m = {}
        for a in arr:
            m[a["date"]] = m.get(a["date"], 0) + a["qty"]
        out[sku] = [{"date": d, "qty": q} for d, q in sorted(m.items())]
    return dict(out)


ALL_GROUP = ""   # all_products=True 일 때 히어로가 아닌 품번이 모이는 묶음


def build_inbound_board(sheets, as_of=None, launch_meta=None, dbx_actuals=None, asn=None, all_products=False):
    """all_products=True → 히어로 아닌 품번도 ALL_GROUP("") 묶음으로 싣는다(입고-발매 대시보드 `/ops`, 2026-10-29).
    판정·FIFO 배분·예정 외 처리는 히어로 보드와 같은 코드를 탄다 — 규칙이 두 벌로 갈리지 않게."""
    as_of = as_of or datetime.date.today()
    p2h = build_pumbon2hero(sheets)
    prod = _read_prod_columns(sheets)

    # 히어로 → sku코드 → 집계
    hero_sku = defaultdict(lambda: defaultdict(lambda: {
        "sku": "", "style": "", "name": "", "color": "",
        "planned": [], "actual": [], "ordered_total": 0}))

    _cut0 = CUTOFF.isoformat()
    for r in prod:
        style = r["style_k"] or r["style_m"]
        sku = r["sku"]
        base = sku.rsplit("-", 1)[0] if "-" in sku else sku
        hero = p2h.get(r["style_k"]) or p2h.get(r["style_m"]) or p2h.get(base)
        if not hero:
            if not all_products:
                continue
            hero = ALL_GROUP
        pd, ad = _pdate(r["plan_date"]), _pdate(r["act_date"])
        # 26FW 시즌 관련만: 예정일 또는 실입고일이 컷오프 이후
        if not ((pd and pd >= CUTOFF) or (ad and ad >= CUTOFF)):
            continue
        if not sku:
            continue
        cell = hero_sku[hero][sku]
        cell["sku"], cell["style"], cell["color"] = sku, style, r["color"]
        cell["name"] = cell["name"] or r["name"]
        cell["ordered_total"] += _num(r["ordqty"])
        pq = r.get("plan_eff", _num(r["plan_qty"]))
        if ad and ad < CUTOFF and pd and pd >= CUTOFF:
            # 예정은 컷오프 뒤인데 실제론 앞서 들어온 차수 — 그 날부터 확정을 읽어야 한다(MMEPK302 3/27 입고·6/1 예정)
            cell["from"] = min(cell.get("from") or _cut0, ad.isoformat())
        if pd and pq:
            cell["planned"].append({"date": pd.isoformat(), "qty": pq, "season": r.get("season", "")})
        aq = _num(r["act_qty"])
        if ad and aq:
            cell["actual"].append({"date": ad.isoformat(), "qty": aq})

    lm = launch_meta or {}
    heroes_out = []
    day_plan = defaultdict(lambda: {"plan_qty": 0, "actual_qty": 0, "skus": set()})
    day_act = defaultdict(lambda: {"actual_qty": 0})
    UNPLANNED = []          # (히어로, WMS키, 수량) — 예정에 없던 WMS 입고(아래 블록에서 채움)

    _hero_styles = {p.split("-")[0] for p in p2h}
    for hero in HERO_ORDER + ([ALL_GROUP] if all_products else []):
        skus = hero_sku.get(hero, {})
        _cut = CUTOFF.isoformat()
        dbx_keys = set(dbx_actuals) if dbx_actuals is not None else set()
        # ★벨트류 폴백: 색이 없는 상품은 시트 SKU=품번-사이즈(예 MECBE0Z50-59)인데
        #   WMS STL_NO은 품번(MECBE0Z50, 사이즈는 GDS_OPT) → col8 미스. 이때 style(신품번)로
        #   폴백 매칭 + 사이즈행 병합(중복합산 방지). 의류는 col8이 이미 매칭돼 폴백 안 탐.
        merged = OrderedDict()
        for code, c in skus.items():
            style = c["style"]
            _alt = f"{style}-{code.rsplit('-', 1)[1]}" if style and "-" in code else ""
            if dbx_actuals is not None and code not in dbx_keys and style and style in dbx_keys:
                out_key, dbx_key = style, style           # 벨트 폴백 → style로 병합
            elif dbx_actuals is not None and code not in dbx_keys and _alt in dbx_keys:
                # ★품번-컬러 칸에 구품번(MMEPK302-BK)이 남은 행 — WMS 는 신품번(MMEPK6Z02-BK)으로 받는다
                out_key, dbx_key = code, _alt
            else:
                out_key, dbx_key = code, code
            if out_key not in merged:
                merged[out_key] = {"sku": out_key, "style": style, "name": c["name"],
                                   "color": c["color"], "planned": [], "actual_sheet": [],
                                   "ordered_total": 0, "dbx_key": dbx_key, "n": 0, "from": _cut}
            m = merged[out_key]
            m["from"] = min(m["from"], c.get("from") or _cut)
            m["planned"] += c["planned"]; m["actual_sheet"] += c["actual"]
            m["ordered_total"] += c["ordered_total"]; m["n"] += 1
            if not m["name"]:
                m["name"] = c["name"]
        sku_list = []
        h_plan = h_act = 0
        for code, c in merged.items():
            planned = sorted(c["planned"], key=lambda x: x["date"])
            plan_total = sum(p["qty"] for p in planned)
            # 실적 소스: DBX(WMS) 있으면 그걸로(컷오프 이후만), 없으면 시트 AO/AP
            if dbx_actuals is not None:
                actual = sorted([a for a in dbx_actuals.get(c["dbx_key"], []) if a["date"] >= c["from"]],
                                key=lambda x: x["date"])
            else:
                actual = sorted(c["actual_sheet"], key=lambda x: x["date"])
            act_total = sum(a["qty"] for a in actual)
            # ★시트 AO/AP(실입고일·량) = 담당자가 적는 '실제로 들어온 내용'. WMS 확정과 별개 트랙으로 보관.
            #   WMS는 커버리지가 넓고(시트 공란인 70 SKU·197k개도 잡음) 시트는 확정 전 도착을 먼저 알려준다.
            #   → 실적은 WMS 기준을 쓰되, WMS가 0인데 시트에 입고가 적혀 있으면 '미입고' 빨간불을 켜지 않는다.
            sheet_actual = sorted([a for a in c["actual_sheet"] if a["date"] >= c["from"]],
                                  key=lambda x: x["date"])
            sheet_total = sum(a["qty"] for a in sheet_actual)
            # 차수별 실입고 배분(FIFO): 실입고를 예정 차수 순서대로 채움 → '이 차수 예정만큼 들어왔나'
            # 누적이 아니라 각 예정 차수에 귀속된 실입고량(recv)을 계산.
            _pool = [dict(a) for a in actual]   # 소모용 복사본
            for p in planned:
                _need = p["qty"]; _got = 0; _fd = []
                for a in _pool:
                    if _need <= 0:
                        break
                    if a["qty"] <= 0:
                        continue
                    _take = min(_need, a["qty"])
                    a["qty"] -= _take; _need -= _take; _got += _take
                    _fd.append(a["date"])
                p["recv"] = _got
                p["recv_dates"] = sorted(set(_fd))
            # 예정 초과분(예정에 귀속 안 된 실입고) = 예정 외 입고
            leftover = [{"date": a["date"], "qty": a["qty"]} for a in _pool if a["qty"] > 0 and a["date"] >= _cut]
            # 시트 실입고도 같은 FIFO로 차수에 귀속(srecv/sdates) — '계획이 밀려 나중에 들어온 물량'을
            # 그 차수 앞에 붙여 준다. 수량 집계엔 쓰지 않고 상태 판정·표기용.
            _spool = [dict(a) for a in sheet_actual]
            for p in planned:
                _need = p["qty"]; _got = 0; _sd = []
                for a in _spool:
                    if _need <= 0:
                        break
                    if a["qty"] <= 0:
                        continue
                    _take = min(_need, a["qty"])
                    a["qty"] -= _take; _need -= _take; _got += _take
                    _sd.append(a["date"])
                p["srecv"] = _got
                p["sdates"] = sorted(set(_sd))
            _color = ("전 사이즈" if c["n"] > 1 else c["color"])
            next_date = None
            for p in planned:
                if act_total < plan_total or not actual:
                    next_date = p["date"]
                    break
            # ★상태 = 입고예정 대비 입고확정(WMS) 진행. 예정일 경과만으론 빨간불이 아니다.
            #   확정 0 & 경과 < 유예 → '확정 대기'(회색) / 유예 경과 → '미입고'(빨강)
            # ASN(입하 통보) — 컷오프 이후 이 SKU 앞으로 통보된 물량. 게이트·배지용이며 수량 집계엔 안 쓴다.
            _asn = (asn or {}).get(code) or (asn or {}).get(c["style"]) or {}
            asn_total = int(_asn.get("qty", 0) or 0)
            asn_dates = _asn.get("dates", [])
            first_open = next((p["date"] for p in planned if p.get("recv", 0) < p["qty"]), None)
            late_days = (as_of - _pdate(first_open)).days if first_open else None
            short_late = any(
                p.get("recv", 0) < p["qty"] and p.get("srecv", 0) < p["qty"]
                and (as_of - _pdate(p["date"])).days >= CONFIRM_GRACE_DAYS
                for p in planned)
            if plan_total and act_total >= plan_total:
                status = "확정 완료"
            elif act_total > 0:
                status = "일부 확정"
            elif late_days is None:
                status = "예정"
            elif sheet_total > 0:
                status = "확정 대기"          # 시트엔 입고가 적혀 있다 = 물류는 들어옴, 데이터만 아직
            elif asn_total > 0:
                # ★ASN(업체 입하 통보)이 떠 있으면 빨간불을 켜지 않는다 — 물건은 통보됐고 WMS 확정만 남았다.
                #   2026-09-09 실측: '미입고' 29건 중 5건이 이 경우였다(MWFFE9B03-BK 는 검수까지 끝난 상태).
                status = "확정 대기"
            elif late_days >= CONFIRM_GRACE_DAYS:
                status = "미입고"
            elif late_days >= 0:
                status = "확정 대기"
            else:
                status = "예정"
            sku_list.append({
                "sku": code, "style": c["style"], "name": c["name"], "color": _color,
                "dbx_key": c["dbx_key"], "from": c["from"],
                "planned": planned, "actual": actual, "leftover": leftover,
                "plan_total": plan_total, "actual_total": act_total,
                "sheet_total": sheet_total, "sheet_actual": sheet_actual,
                "ordered_total": c["ordered_total"], "status": status,
                "asn_total": asn_total, "asn_dates": asn_dates,
                "late_days": late_days, "short_late": short_late,
                "next_date": next_date or (planned[0]["date"] if planned else None)})
            h_plan += plan_total
            h_act += act_total
            for p in planned:
                day_plan[p["date"]]["plan_qty"] += p["qty"]
                day_plan[p["date"]]["skus"].add(code)
            for a in actual:
                day_plan[a["date"]]["actual_qty"] += a["qty"]
                day_plan[a["date"]]["skus"].add(code)

        # ★★2026-09-11 WMS 에만 있고 생산관리 예정에 없는 입고를 버리지 않는다.
        #   `입고일자별` 원천은 헤더가 "BARCODE 파싱, **품번-컬러 단위**"인데 실제로는 **컬러가 안 붙은
        #   STY 행**이 섞여 있다(6/1~ 96종 610,160장). 위 매칭은 SKU(품번-컬러) 키라 그 행을 통째로
        #   흘렸고, 그래서 **같은 앱의 대시보드 'FW입고'(STY 앞자리 합산)와 입고보드가 갈렸다**
        #   — 커브드팬츠 390,013 vs 322,044(차이 67,969 중 **66,661 이 컬러 없는 행**).
        #   ※ 중복이 아님을 실측 확인: 컬러 없는 행이 있는 (일자,스타일) 177조합 중 **166조합
        #     473,384장은 그날 컬러 행이 아예 없다**(정확히 겹치는 건 1조합 506장뿐).
        #     → 실제 입고인데 바코드에서 컬러만 못 뽑은 것이다.
        #   컬러를 지어내 배분하지 않고 '(컬러 미상)' 행으로 **그대로 드러낸다**(원칙: 필터로 영구
        #   드롭하지 말고 표시 단계에서 가린다). 근본 수정은 원천 바코드 파싱 쪽.
        if dbx_actuals is not None:
            _used = {m["dbx_key"] for m in merged.values()}
            # ★생산관리 탭에 행이 없는 히어로 품번(캐리오버 등)도 포함 — 예전엔 생산관리 기준 품번만 봐서
            #   심리스 브라(3 STY 모두 캐리오버)는 WMS 입고 28,314장이 통째로 0 이었다(2026-10-13).
            _hstyles = ({m["style"] for m in merged.values() if m["style"]}
                        | {p.split("-")[0] for p, h in p2h.items() if h == hero})
            for _k, _arr in dbx_actuals.items():
                if _k in _used:
                    continue
                _base = _k.split("-")[0]
                if hero == ALL_GROUP:
                    # 전 상품 묶음 = 히어로 품번이 아닌 무탠 품번 전부(생산관리에 행이 없는 캐리오버 포함).
                    # 바코드 미파싱(숫자) 키는 품번을 모르니 뺀다 — 아래 _unmapped 로 따로 센다.
                    if _base in _hero_styles or not re.match(r"^M[A-Z0-9]{8}$", _base):
                        continue
                elif _base not in _hstyles:
                    continue
                _act = sorted([a for a in _arr if a["date"] >= _cut], key=lambda x: x["date"])
                _t = sum(a["qty"] for a in _act)
                if not _t:
                    continue
                _nm = next((m["name"] for m in merged.values() if m["style"] == _base and m["name"]), "")
                sku_list.append({
                    "sku": _k, "style": _base, "name": _nm,
                    "color": "(컬러 미상)" if _k == _base else "(예정 없음)",
                    # 예정이 없으므로 planned 는 비우고, 전량을 leftover(계획 외 확정)로 보낸다.
                    "planned": [], "actual": _act, "leftover": [dict(a) for a in _act],
                    "plan_total": 0, "actual_total": _t,
                    "sheet_total": 0, "sheet_actual": [], "ordered_total": 0,
                    "status": "예정 외", "unplanned": True,
                    "asn_total": 0, "asn_dates": [],
                    "late_days": None, "short_late": False, "next_date": None})
                h_act += _t
                UNPLANNED.append((hero, _k, _t))
                for a in _act:
                    day_plan[a["date"]]["actual_qty"] += a["qty"]
                    day_plan[a["date"]]["skus"].add(_k)

        # 정렬: 상태(미입고 먼저) → next_date
        srank = {"미입고": 0, "일부 확정": 1, "확정 대기": 2, "예정": 3, "확정 완료": 4}
        sku_list.sort(key=lambda s: (srank.get(s["status"], 9), s["next_date"] or "9999"))
        meta = lm.get(hero, {})
        heroes_out.append({
            "name": hero, "grade": GRADE.get(hero, ""),
            "launch": meta.get("launch"), "hero_status": meta.get("status"),
            "plan_total": h_plan, "actual_total": h_act, "sku_count": len(sku_list),
            "skus": sku_list})

    days = [{"date": d, "plan_qty": v["plan_qty"], "actual_qty": v["actual_qty"],
             "sku_count": len(v["skus"])}
            for d, v in sorted(day_plan.items())]

    # ★반영·미반영을 **건수로 찍는다** — 조용히 빠지면 다음 사람이 또 같은 차이를 본다.
    #   미매핑 = 바코드 파싱이 아예 실패해 sku_code 가 숫자(바코드)인 행. 품번을 모르니 히어로에 못 붙인다
    #   (2026-09-11 실측 6/1~ 70,000장, 예: 8809894048837). 이건 **대시보드 FW입고에도 안 잡힌다**.
    _bare_q = sum(q for _, k, q in UNPLANNED if "-" not in k)
    _unmapped = 0
    if dbx_actuals is not None:
        _cutiso = CUTOFF.isoformat()
        for _k, _arr in dbx_actuals.items():
            if not re.match(r"^M[A-Z0-9]{8}", _k):
                _unmapped += sum(a["qty"] for a in _arr if a["date"] >= _cutiso)
    if UNPLANNED or _unmapped:
        print(f"[입고보드] 예정 외 WMS 입고 반영: {len(UNPLANNED)}건 "
              f"{sum(q for _, _, q in UNPLANNED):,}장 (컬러 미상 {_bare_q:,}장) "
              f"· 바코드 미파싱으로 히어로에 못 붙인 물량 {_unmapped:,}장")

    return {
        "season": "26FW", "as_of": as_of.isoformat(),
        "source": "생산관리 탭(입고예정 AK/AL) + " + ("DBX WMS 입고확정(입고일자별)" if dbx_actuals is not None else "시트 입고확정(AO/AP)")
                   + (" + ASN 입하통보" if asn else ""),
        "asn_on": bool(asn),
        "cutoff": CUTOFF.isoformat(), "grace_days": CONFIRM_GRACE_DAYS,
        # 예정에 없던 WMS 입고(=컬러 미상 포함)와, 바코드 파싱 실패로 히어로에 못 붙인 물량.
        # 화면 각주용 — 숫자가 대시보드와 갈리는 이유를 사람이 읽을 수 있게 같이 싣는다.
        "unplanned_qty": sum(q for _, _, q in UNPLANNED),
        "unplanned_bare_qty": _bare_q,
        "unmapped_qty": _unmapped,
        "heroes": heroes_out, "days": days}


if __name__ == "__main__":
    import json, sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from soo.auth import get_credentials, build_services
    ROOT = Path(__file__).resolve().parents[2]
    svc = build_services(get_credentials(ROOT / "credentials.json", ROOT / "token.json"))
    lm = {}
    lf = ROOT / "hero_launch_26fw.json"
    if lf.exists():
        lm = json.load(open(lf, encoding="utf-8")).get("heroes", {})
    dbx = load_dbx_actuals(svc["sheets"])
    print(f"DBX 실적 SKU 수: {len(dbx) if dbx else 0}")
    board = build_inbound_board(svc["sheets"], launch_meta=lm, dbx_actuals=dbx)
    out = ROOT / "hero_inbound_26fw.json"
    json.dump(board, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"저장: {out}")
    print(f"\nas_of {board['as_of']}  cutoff {board['cutoff']}  날짜버킷 {len(board['days'])}")
    for h in board["heroes"]:
        print(f"  [{h['grade']}] {h['name']:14s} SKU{h['sku_count']:3d} "
              f"입고예정 {h['plan_total']:>8,} 입고확정 {h['actual_total']:>8,} 발매 {h['launch'] or '-'}")
    # 상태 분포
    from collections import Counter
    st = Counter(s["status"] for h in board["heroes"] for s in h["skus"])
    print("\n상태 분포:", dict(st))
    # 샘플 SKU
    print("\n샘플(데님팬츠 일부입고/완료):")
    for h in board["heroes"]:
        if h["name"] == "데님팬츠":
            for s in h["skus"][:6]:
                print(f"  {s['sku']:14s} {s['color']:8s} 예정{s['plan_total']:>6,} 실{s['actual_total']:>6,} "
                      f"{s['status']:4s} next {s['next_date']} plan{s['planned']} act{s['actual']}")
