"""발매 예정 리스트(콘텐츠·리테일 상품운영 발매 관리 시트)의 RAW 탭 두 개를 작업의뢰에서 자동으로 채운다.

배경(사용자·양도원님 확인 2026-12-03): '[2026년]' 탭은 품번만 넣으면 입고 예정일·제품명·담당자 등을 RAW 탭에서
XLOOKUP 으로 끌어온다. RAW 탭은 운영이 처음 한 번 값으로 붙여넣고, 이후 일정이 바뀔 때마다 **콘텐츠가 손으로 한 칸씩**
고쳐 왔다 → 11/27·12/2 발매일 변경이 빠진 채 멈춰 있었고 27SS 는 25줄뿐이었다.

  '작업용_26f/w ver.'    ← 26FW·27SS 작업의뢰 '발매1'  (품번 1줄로 접음 — 27SS 발매1 은 12/10부터 컬러 줄 · 발매일·촬샘·입고 일정)
  '작업용_26f/w ver.(2)' ← 26FW·27SS 작업의뢰 '기획시트' (품번×컬러 1줄 · DS/MD/SC 담당)

★열은 라벨로 맞춘다([[CLAUDE 1-1]]) — 두 시즌 발매1 의 열 배치가 다르다(26FW '요청'·'bizest재고', 27SS '실 입고일' 2번).
  같은 라벨이 여러 번이면 **나온 순서끼리** 짝짓는다(예정일 1번째=촬샘, 2번째=상품).
★원천에 없는 행은 지우지 않는다(보충 [[CLAUDE 1-5-1]]) — 콘텐츠가 탭 아래에 손으로 붙인 홈&프로덕트·제주 컬래버 등
  46품번을 [2026년] 이 32개 참조 중. 기존 탭에서 원천에 없는 키의 행은 그대로 뒤에 붙인다.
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
from soo.hero_ops import source_registry, work_req

HERO = Path(__file__).resolve().parents[2]
SHEET_ID = "1HLvSXgB-wqjl8QIyZf9tDEp__q9HIQTlEtO6fHj7LSI"      # 발매 예정 리스트
PLAN_TAB = (1485253575, "작업용_26f/w ver.")                    # (sheetId, 이름) — 이름이 바뀌어도 ID 로 찾는다
SKU_TAB = (1995254022, "작업용_26f/w ver.(2)")
PLAN_HDR, PLAN_DATA = 6, 8        # 세부 라벨 6행(묶음 5행) · 7행 합계 · 8행부터 데이터
SKU_HDR, SKU_DATA = 5, 6
# 대상 라벨 → 원천에서 같은 뜻의 라벨(공백 제거 비교). 순서 짝짓기는 '대표 라벨' 기준으로 센다.
SYN = {"상품명": ("상품명", "스타일명"), "입고예정일": "예정일", "예약여부": "예발여부", "실입고→발매": ("실입고→발매", "상품입고→발매"),
       "테마": ("테마", "히어로"), "히어로": ("히어로", "히어로핵심상품")}   # 26FW 발매1 은 테마 자리에 히어로(MAIN/SUB)
VALUE_FIX = {"예약여부": {"예발": "예약"}}   # 기존 탭 표기(예약 109칸) 유지 — [2026년] 수식은 둘 다 받는다
STYLE_RE = re.compile(r"[A-Z0-9]{9}")
MIN_ROWS = {"발매1": 500, "기획": 1000}
BACKUP_DIR = HERO / "backups"


def _n(x) -> str:
    return re.sub(r"\s+", "", str(x or ""))


def _tab_name(sheets, sid_name: tuple[int, str]) -> str:
    meta = sheets.spreadsheets().get(spreadsheetId=SHEET_ID, fields="sheets.properties(sheetId,title)").execute()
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
    for season in ("26FW", "27SS"):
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
    rows, info["collapse"] = collapse_style(rows, target_hdr)
    return rows, info


def collapse_style(rows: list[list[str]], hdr: list[str], today: _dt.date | None = None) -> tuple[list[list[str]], dict]:
    """품번 1줄로 접는다 — [2026년] 탭은 품번(I)으로 XLOOKUP 해 **첫 줄**만 집는다(보호 범위라 수식은 리테일 소관).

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
    for sty in order:
        seasons = by[sty]
        if len(seasons) > 1:
            st["시즌 겹침(캐리오버)"] += 1
            up = [(min(x for x in (d(r[plan_j]) for r in rs) if x and x >= today - _dt.timedelta(days=14)), s)
                  for s, rs in seasons.items() if any((x := d(r[plan_j])) and x >= today - _dt.timedelta(days=14) for r in rs)]
            season = min(up)[1] if up else sorted(seasons)[-1]
        else:
            season = next(iter(seasons))
        rs = seasons[season]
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
    keys = [r[sty_j] for r in out]
    assert len(keys) == len(set(keys)), "품번 중복이 남았다"
    return out, dict(st)


def build_sku_rows(grids: dict, target_hdr: list[str]) -> tuple[list[list[str]], dict]:
    rows, info = [], {}
    for season in ("26FW", "27SS"):
        g = grids[(season, "기획")]
        hi = _hdr_row(g, ("신품번 + SKU", "DS", "MD", "SC"))
        hdr = list(g[hi])
        sk = next(i for i, x in enumerate(hdr) if _n(x) == "신품번+SKU")
        if not _n(hdr[sk - 1]):                           # 27SS 는 신품번 열 라벨이 비어 있다 — 바로 왼쪽 열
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


def sync_tab(sheets, tab: str, hdr_row: int, data_row: int, new_rows: list[list[str]], key_label: str, apply: bool, tag: str) -> dict:
    hdr = sheets.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=f"'{tab}'!A{hdr_row}:AZ{hdr_row}").execute().get("values", [[]])[0]
    width = max(j for j, x in enumerate(hdr) if _n(x)) + 1        # 라벨 있는 열까지만 다시 쓴다
    key_j = next(j for j, x in enumerate(hdr) if _n(x) == _n(key_label))
    last = _col(width)
    cur = sheets.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=f"'{tab}'!A{data_row}:{last}",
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
    if blanked > lim:
        st["skip"] = f"원천 불안정 의심 — 채워진 칸이 빈칸으로 {blanked}개(한도 {lim}) — 이번엔 쓰지 않는다"
    if not apply or st.get("skip"):
        return st
    # 매시 실행 — 바뀐 게 없으면 쓰지 않는다(멱등 [[CLAUDE 1-7]]: 재실행 0건, 남의 라이브 시트 편집 이력을 매시간 남기지 않게)
    if not chg and not st["새로 생기는 키"] and not st["사라지는 키"] and len(rows) == len(cur):
        st["skip"] = "변화 없음"
        return st
    BACKUP_DIR.mkdir(exist_ok=True)
    bk = BACKUP_DIR / f"launch_raw_{SHEET_ID}_{tag}_{_dt.datetime.now():%Y%m%d_%H%M%S}.json"
    bk.write_text(json.dumps({"tab": tab, "range": f"A{data_row}:{last}", "values": cur}, ensure_ascii=False), encoding="utf-8")
    meta = sheets.spreadsheets().get(spreadsheetId=SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    p = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == tab)
    need = data_row - 1 + len(rows) + 200
    if p["gridProperties"]["rowCount"] < need:     # 끝에만 늘린다 — 중간 삽입 없음([[CLAUDE 1-6]])
        sheets.spreadsheets().batchUpdate(spreadsheetId=SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": p["sheetId"], "gridProperties": {"rowCount": need}}, "fields": "gridProperties.rowCount"}}]}).execute()
    # ★덮어쓴 뒤 꼬리만 지운다 — '먼저 지우고 쓰기'는 중간에 끊기면 잘린 탭을 남긴다([[CLAUDE 1-3]])
    sheets.spreadsheets().values().update(spreadsheetId=SHEET_ID, range=f"'{tab}'!A{data_row}", valueInputOption="USER_ENTERED",
                                          body={"values": rows}).execute()
    end = data_row + len(rows)
    if len(cur) > len(rows):
        sheets.spreadsheets().values().clear(spreadsheetId=SHEET_ID, range=f"'{tab}'!A{end}:{last}{data_row + len(cur) + 5}", body={}).execute()
    st["backup"] = str(bk)
    return st


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    svc = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))
    sh, dr = svc["sheets"], svc["drive"]
    reg = source_registry.load_registry(sh)
    grids = {}
    for key in [k for k in source_registry.DEFAULTS if k.startswith("launch_")]:
        src = source_registry.resolve(key, reg)
        season = key.split("_", 1)[1].upper()
        grids[(season, "발매1")] = work_req.load_grid(sh, dr, src["id"], src.get("tab") or "발매1")
        grids[(season, "기획")] = work_req.load_grid(sh, dr, src["id"], work_req.TAB)
    plan_tab, sku_tab = _tab_name(sh, PLAN_TAB), _tab_name(sh, SKU_TAB)
    ph = sh.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=f"'{plan_tab}'!A{PLAN_HDR}:AZ{PLAN_HDR}").execute()["values"][0]
    kh = sh.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=f"'{sku_tab}'!A{SKU_HDR}:AZ{SKU_HDR}").execute()["values"][0]
    prow, pinfo = build_plan_rows(grids, ph)
    krow, kinfo = build_sku_rows(grids, kh)
    print("[raw] 발매1 열 매핑:", json.dumps(pinfo, ensure_ascii=False))
    print("[raw] 기획시트 매핑 안 된 열:", json.dumps(kinfo, ensure_ascii=False))
    for tab, hr, dr_, rows, key, tag in ((plan_tab, PLAN_HDR, PLAN_DATA, prow, "스타일넘버", "plan"),
                                         (sku_tab, SKU_HDR, SKU_DATA, krow, "신품번 + SKU", "sku")):
        st = sync_tab(sh, tab, hr, dr_, rows, key, a.apply, tag)
        print(f"[raw] {'기입' if a.apply else '드라이런'} " + json.dumps(st, ensure_ascii=False))


if __name__ == "__main__":
    main()
