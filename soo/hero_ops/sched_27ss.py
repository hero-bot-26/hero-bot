# -*- coding: utf-8 -*-
"""27SS 작업의뢰(★ MS_27SS_작업의뢰 '기획시트') → 보드 단계별 진행/타겟일.

26FW 보드가 `D+NN` 지연을 띄우는 원리는, 각 STY의 단계 문자열에 `기준 YYYY-MM-DD`가 박혀 있고
앱 파서(`lateDoneDays`/`overdueDays`)가 그걸 읽기 때문. 27SS도 원천에 동일한 스케줄/목표일 컬럼이
있으므로, 여기서 STY별로 읽어 같은 형식의 stages/dates(14칸)를 만들어 앱에 주입한다.
스펙 = hero-master-app/docs/27ss-schedule-targets.md

안전 규칙(오탐=슬랙 오발 방지):
  1. 값이 없거나 파싱 실패 → 그 단계는 '베이스라인 대기'(타겟 없음). 절대 임의 날짜를 만들지 않는다.
  2. 원천에 쓰레기 값이 섞여 있다(`99/10/16`, `1899-11-15` 등) → 시즌 창(WINDOW) 밖이면 버린다.
  3. 연도 오타(27SS 입고를 `27/12/22`로 적어 2027-12-22가 되는 케이스)는 상한(발매목표/입고목표)을
     넘을 때만 -1년을 시도하고, 그래도 안 맞으면 버린다. 보정분은 warnings 로 남겨 CI 로그에 노출.
  4. `원단발주 목표`는 다수 행에서 `MD입고 목표일`을 그대로 복사한 placeholder라, 두 값이 같으면
     타겟으로 쓰지 않는다(원단확정 기준일이 입고일이 되어버리는 오해 방지). 다르면 진짜 타겟으로 사용.
"""
from __future__ import annotations

import datetime as dt
import re

# ★ MS_27SS_작업의뢰(링크변경) — 레지스트리 키 `plm_27ss_req` 가 우선, 이 값은 폴백.
#   ★2026-10-22 옛 사본(1NshiE…, 8/11 이후 정지)을 가리키고 있어 레지스트리를 못 읽는 날엔 조용히 낡은 값을 읽을 뻔했다.
DEFAULT_SHEET_ID = "1IvQHP-93wxK_WMBEevVcnwyEa-QM529VoB544ojpxD0"
TAB = "기획시트"
HEADER_ROW = 5          # 라벨 행(A5:..). 데이터는 6행부터.
# ★무한범위 — FZ2000 상한일 때 원천이 2,210행으로 자라 뒤쪽 STY 가 조용히 잘렸다(2026-10-14).
RANGE = f"'{TAB}'!A{HEADER_ROW}:FZ"

# 27SS 일정이 놓일 수 있는 창. 밖이면 원천 오류로 보고 버린다.
WINDOW = (dt.date(2026, 1, 1), dt.date(2027, 12, 31))

NOT_DONE = {"미완료", "누락", "-", "N/A", "#N/A", "미정"}
DONE_MARK = "완료"
FABRIC_ORDER_COL = "원단 발주"   # 단계 매핑은 없고 원단 확정 바닥선 근거로만 쓴다

# 히어로 후보 판정 — L열 `히어로 핵심 상품`. '핵심상품'도 같은 열에 오지만 대상 아님.
HERO_COL = "히어로 핵심 상품"
HERO_MARK = "히어로"


def is_hero_mark(mark: str) -> bool:
    """★사용자 규칙(2026-10-22): `히어로 핵심 상품` 값에 '히어로' 또는 'HERO'(대소문자 무관)가 들어가면 전부 대상.
    히어로 서브·여성히어로·공통 히어로·HERO SUB 다 포함, '핵심상품'·'에센셜'·빈칸은 제외. 원천에서 빠지면 빠진다.
    시즌마다 표기가 달라도(27SS '히어로' / 27FW 'HERO'·'공통 히어로') 코드 수정 없이 붙게 한 곳에 둔다."""
    m = (mark or "").strip()
    return HERO_MARK in m or "HERO" in m.upper()

# 앱 14단계 → (진행 컬럼, 타겟 컬럼). 타겟 없는 단계는 None.
#   9 'PO 작성'(PLM 'PO발송')은 작업의뢰에 대응 컬럼이 없어 미매핑(정직하게 비움).
#   11 사후원가·12 판매가는 원천이 금액 컬럼뿐이라 날짜 없음.
STAGE_COLS: dict[int, tuple[str, str | None]] = {
    6:  ("컬러 확정",         None),
    7:  ("원단 확정",         "원단발주 목표"),
    8:  ("PO 발행 (작지투입)", None),
    # 9(PO 작성=PLM Initial PO)도 작업의뢰의 같은 PO 컬럼으로 닫힌다 — 원천에 PO 컬럼이 하나뿐이라
    # 8/9를 가르는 실적 컬럼이 없다. 타겟만 MDP에서 각각(작지 R137 / Initial PO R138) 다르게 잡는다.
    # 이렇게 두면 PO가 실제로 나갔는데 9가 '지연'으로 뜨는 오탐이 안 생긴다.
    9:  ("PO 발행 (작지투입)", None),
    10: ("테크팩 확정 (APP)",  "APP 목표"),
    13: ("입고 완료",         "MD입고 목표일"),
}

# 상한 검증용(타겟이 이보다 늦으면 연도 오타 의심) — 단계: 상한 컬럼
TARGET_CEILING = {10: "MD입고 목표일", 13: "MD 발매 목표일"}

# ── 트랙별 베이스라인(MDP 기획 관리판 '#.상세일정') ────────────────────────────
# 작업의뢰엔 STY별 목표일이 10(APP)·13(입고)뿐이라, 앞단(수량·컬러·원단·PO)은 MDP 트랙 일정이 기준.
# ★열: G=봄, J=여름 (R122~R138 구간에 한함). R139 이후는 축이 '입고 월코드'로 바뀌므로 절대 쓰지 말 것
#   (그 구간의 J는 여름이 아니라 4월이다).
MDP_SHEET_ID = "10guWc_5t06nu9QryPymTIl2oogQfV4qOEO81iXSgenI"
MDP_TAB = "#.상세일정"
MDP_YEAR = 2026
MDP_COLS = {"봄": "G", "여름": "J"}
# ★MDP에서 가져올 단계 목록(행 번호는 이제 공용 로더가 문구로 찾는다 — 값은 설명용으로만 남김)
MDP_STAGE_ROWS = {
    5:  (133, "수량 결정 & 예판가 & 발매일 확정"),
    6:  (131, "컬러 확정 및 BT 투입"),
    7:  (130, "원단 확정"),
    8:  (137, "풀패키지 PLM upload(작업지시)"),
    9:  (138, "PLM 통한 Initial PO 발행"),
}
# 판매시즌 → MDP 트랙. '상시'는 MDP에 전용 열이 없어 봄(간절기) 일정을 준용한다(비수기·캐리오버 성격).
TRACK_TO_MDP = {"간절기": "봄", "여름": "여름", "상시": "봄"}

KEY_COL, TRACK_COL, STRAT_COL = "신품번", "판매 시즌", "히어로 핵심 상품"
TRACKS = {"간절기", "여름", "상시"}

_STY_RE = re.compile(r"^([A-Z0-9]{9})(?:-[A-Z0-9]+)?$")


def _alias_key_col(H: dict[str, int]) -> None:
    """키 열 라벨 개명 대응 — '신품번'이 없으면 '신품번'으로 시작하는 첫 열을 쓴다.

    ★2026-12-04: 27SS 작업의뢰가 `신품번` → `신품번 + SKU` 로 개명되고 값도 STY(MMGJJ2A05) →
    품번-컬러(MMGJJ2A05-BK)로 바뀌어 11/15 이전부터 27SS 후보·스케줄이 조용히 직전값 유지였다.
    """
    if KEY_COL in H:
        return
    alt = next((h for h in H if h.startswith(KEY_COL)), None)
    if alt is not None:
        H[KEY_COL] = H[alt]
        print(f"  · 작업의뢰 키 열 '{alt}' 를 '{KEY_COL}' 로 사용(라벨 개명)")


def _sty(raw: str) -> str:
    """키 값 → STY. 품번-컬러(MMGJJ2A05-BK)는 앞 9자리로, 그 외는 그대로(읽는 쪽 정규화)."""
    v = (raw or "").strip()
    m = _STY_RE.match(v)
    return m.group(1) if m else v


def _norm_date(raw: str) -> dt.date | None:
    """'26-06-18' / '27/1/6' / '2027-01-13' → date. 그 외(미완료·빈칸·쓰레기)는 None."""
    s = (raw or "").strip()
    if not s or s in NOT_DONE:
        return None
    # 구분자 반복 허용 — 원천에 '26-04--28' 같은 오타가 있다(2026-10-14)
    m = re.match(r"^(\d{2}|\d{4})[-/.]+(\d{1,2})[-/.]+(\d{1,2})$", s)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    if y < 100:
        y += 2000
    try:
        return dt.date(y, mo, d)
    except ValueError:
        return None


def _in_window(d: dt.date | None) -> bool:
    return bool(d) and WINDOW[0] <= d <= WINDOW[1]


def _fmt(d: dt.date) -> str:
    return d.isoformat()


def _resolve_target(raw: str, ceiling: dt.date | None,
                    label: str, sty: str, warns: list[str]) -> dt.date | None:
    """타겟 파싱 + 창/상한 검증. 연도 오타는 -1년 1회만 시도(로그 남김). 실패 시 None."""
    d = _norm_date(raw)
    if d is None:
        return None
    if _in_window(d) and (ceiling is None or d <= ceiling):
        return d
    try:
        back = d.replace(year=d.year - 1)
    except ValueError:                                   # 2/29 등
        back = None
    if back and _in_window(back) and (ceiling is None or back <= ceiling):
        warns.append(f"{sty} {label}: '{raw.strip()}' → {_fmt(back)} 로 보정(연도 오타 추정)")
        return back
    warns.append(f"{sty} {label}: '{raw.strip()}' 폐기(범위 밖 — 타겟 없이 진행)")
    return None


def load_mdp_baseline(sheets, sheet_id: str | None = None,
                      warns: list[str] | None = None, season: str = "27SS") -> dict[str, dict[int, dt.date]]:
    """MDP '#.상세일정' → {트랙('봄'/'여름'): {stage: date}}. 실패하면 {} (호출부가 타겟 없이 진행).

    ★2026-08-01: 행/열 하드코딩을 걷어내고 **공용 로더**(`soo.hero_ops.mdp_baseline`)로 넘긴다 —
    시트에서 시즌 블록·트랙 컬럼·단계 행을 문구로 찾으므로 27FW·28SS도 코드 수정 없이 붙는다.
    공용 로더는 SS 트랙을 간절기/여름/상시로 돌려주므로 여기서 봄/여름 이름으로 바꿔 준다
    (아래 TRACK_TO_MDP 매핑을 그대로 유지하기 위함).
    """
    warns = warns if warns is not None else []
    from soo.hero_ops.mdp_baseline import load_mdp_baseline as _generic
    bl = _generic(sheets, season, sheet_id=(sheet_id or MDP_SHEET_ID), warns=warns)
    out = {}
    for app_track, mdp_track in (("간절기", "봄"), ("여름", "여름")):
        if bl.get(app_track):
            out[mdp_track] = {n: d for n, d in bl[app_track].items() if n in MDP_STAGE_ROWS}
    if not out:
        warns.append("MDP 트랙 베이스라인 비어 있음 — 앞단 단계 타겟 없이 진행")
    return out


def build_sty_dates(row: dict, today: dt.date, sty: str,
                    warns: list[str], baseline: dict[int, dt.date] | None = None,
                    plm_actual: dict[int, str] | None = None,
                    src_stat: dict[str, int] | None = None) -> tuple[list[str], list[str]]:
    """작업의뢰 1행(STY) → (stages[14], dates[14]).

    0~4(MDP~GO-DROP)와 5(1차수량)는 원천에 없어 앱 기본값을 유지하도록 ''를 돌려준다.
    (호출부/앱이 ''는 '건드리지 않음'으로 취급.)

    ★2026-09-04 (사용자 확정) **완료 판정 = PLM 실적일 · 지연 판정 = 기획시트 타겟일.**
      두 원천이 답하는 질문이 다르다 — 기획시트는 "언제까지 해야 하나(목표)",
      PLM 은 "실제로 언제 했나(실적)". 그래서 actual 만 PLM 으로 갈아끼우고 target 은 그대로 둔다.
      PLM 에 없는 단계는 기획시트 진행 컬럼으로 폴백한다(있는 값을 버리지 않기 위함).
      26FW 보드와 같은 판정 구조가 되어 화면 일관성도 맞는다.
    """
    stages = [""] * 14
    dates = [""] * 14

    # 타겟 상한(입고목표 → 발매목표 순으로 먼저 확정해야 APP목표 검증에 쓸 수 있음)
    rel_goal = _resolve_target(row.get("MD 발매 목표일", ""), None, "MD 발매 목표일", sty, warns)
    in_goal = _resolve_target(row.get("MD입고 목표일", ""), rel_goal, "MD입고 목표일", sty, warns)
    ceilings = {10: in_goal, 13: rel_goal}

    baseline = baseline or {}
    # ★완료 바닥선(2026-10-14) — 현업은 뒤 칸만 채우고 앞 칸을 '미완료'로 둔다(PO 발행됐는데 원단 확정
    #   '미완료'가 히어로 73종 중 51종). 원단을 안 정하고 PO 가 나갈 수 없으므로 후속 완료 → 선행 완료 추정.
    #   26FW 보드의 규칙 A 와 같은 원리. (APP 는 처음엔 근거에서 뺐으나 2026-10-15 사용자 결정으로 포함 — 아래)
    _isdone = lambda c: bool(_norm_date(row.get(c, ""))) or (row.get(c, "") or "").strip() == DONE_MARK  # noqa: E731
    implied: dict[int, str] = {}
    # ★2026-10-15 (사용자 결정) QC APP 완료면 앞 단계(1차수량·컬러·원단·PO) 전부 완료로 본다 — QC 는 끝났는데
    #   컬러 확정 칸만 비어 '지연'으로 뜨던 27SS 8종. 실적은 기획시트 칸 또는 PLM 실적일(혼합 판정과 같은 기준).
    if _isdone(STAGE_COLS[10][0]) or (plm_actual or {}).get(10):
        implied.update({n: "QC APP 완료" for n in (5, 6, 7, 8, 9)})
    elif _isdone("PO 발행 (작지투입)"):
        implied[6] = implied[7] = "PO 발행 완료"
    elif _isdone(FABRIC_ORDER_COL):
        implied[7] = "원단 발주 완료"
    for n in sorted(set(STAGE_COLS) | set(baseline) | set(plm_actual or {})):
        done_col, target_col = STAGE_COLS.get(n, (None, None))
        # ★2026-10-14 (사용자 지시) 실적도 기획시트만 — PLM 실적일이 부정확하다는 현업 의견.
        #   '완료'(날짜 없이 글자만)도 완료로 친다 — 전엔 날짜가 아니라서 '미완료→지연'으로 떴다.
        # ★2026-10-14 혼합: PLM 실적일이 있으면 완료(그 날짜) — 없으면 기획시트 진행 칸.
        _pa_raw = (plm_actual or {}).get(n, "")          # 'YYYY-MM-DD' 또는 DONE_MARK(=PLM 일괄 처리)
        actual, done_nodate = _norm_date(_pa_raw), False
        nodate_label = "완료 (날짜 미기록)"
        if actual:
            if src_stat is not None:
                src_stat["plm"] = src_stat.get("plm", 0) + 1
        elif done_col:
            _raw = (row.get(done_col, "") or "").strip()
            actual = _norm_date(_raw)
            done_nodate = (actual is None and _raw == DONE_MARK)
            if (actual or done_nodate) and src_stat is not None:
                src_stat["sheet"] = src_stat.get("sheet", 0) + 1
        if not actual and not done_nodate and _pa_raw == DONE_MARK:   # PLM 일괄 처리 — 완료만 인정
            done_nodate, nodate_label = True, "완료 — PLM 일괄 처리 (날짜 미기록)"
        if target_col == "MD입고 목표일":
            target = in_goal
        elif target_col:
            raw_t = row.get(target_col, "")
            # 규칙 4: 원단발주 목표가 MD입고 목표일과 같으면 placeholder → 타겟 미사용
            if target_col == "원단발주 목표" and _norm_date(raw_t) == _norm_date(row.get("MD입고 목표일", "")):
                target = None
            else:
                target = _resolve_target(raw_t, ceilings.get(n), target_col, sty, warns)
        else:
            target = None
        # 작업의뢰에 목표 컬럼이 없는 앞단(수량·컬러·원단·PO)은 MDP 트랙 베이스라인이 기준.
        if target is None and n in baseline:
            target = baseline[n]

        if done_nodate:
            stages[n] = "done"
            dates[n] = nodate_label
        elif not actual and n in implied:
            stages[n] = "done"
            dates[n] = f"완료 추정 — {implied[n]} (날짜 미기록)"
        elif actual and _in_window(actual):
            if target:
                diff = (actual - target).days
                dates[n] = f"{_fmt(actual)} (기준 {_fmt(target)}, {'+' if diff >= 0 else ''}{diff}일)"
            else:
                dates[n] = _fmt(actual)
            stages[n] = "done"
        elif target:
            if target < today:
                stages[n] = "delayed"
                dates[n] = f"지연! 기준 {_fmt(target)} 경과"
            else:
                stages[n] = "pending"
                dates[n] = f"기준 {_fmt(target)}"
        # actual·target 모두 없으면 '' (앱 기본값 '베이스라인 대기' 유지)

    return stages, dates


def load_27ss_heroes(sheets, sheet_id: str | None = None,
                     default_track: str = "") -> dict:
    """작업의뢰 기획시트 → 27SS 히어로 후보 {신품번: {heroName, category, track, colors, ownerMD, ownerDesigner}}.

    ★대상 = `히어로 핵심 상품` 값이 is_hero_mark() 인 행 전부(2026-10-22 사용자 지시 — 원천 링크가 붙으면
      '히어로'/'HERO' 들어간 건 그대로 다 긁고, 빠지면 빠진다). 전엔 정확히 '히어로'(27SS)·'HERO'(27FW)만 받아
      히어로 서브 등이 보드에서 빠졌다.
      앱 `PLM_DATA`(27SS STY 입력 화면의 후보 목록)를 이걸로 만든다. 전엔 앱에 28개가 손으로
      박혀 있어 MD가 기획시트에서 히어로를 늘려도 앱엔 영영 안 붙었다.
    ★헤더는 **첫 매치**로 인덱싱한다 — '아이템'이 두 번 나오는데(H=Coat/Outer… , V=한 글자 코드)
      마지막 매치를 쓰면 category 가 'C' 같은 코드로 깨진다.
    ★컬러는 SKU 행들의 '컬러 국문'을 순서대로 유니크 수집. 아직 SKU 전개 전인 STY 는 빈 리스트가
      정상이다(원천에 없는 걸 만들지 않는다).
    """
    vals = sheets.spreadsheets().values().get(
        spreadsheetId=(sheet_id or DEFAULT_SHEET_ID), range=RANGE).execute().get("values", [])
    if not vals:
        raise ValueError("작업의뢰 기획시트가 비어 있음")
    hdr = [c.replace(chr(10), " ").strip() for c in vals[0]]
    H: dict[str, int] = {}
    for i, h in enumerate(hdr):
        if h and h not in H:
            H[h] = i
    _alias_key_col(H)
    need = [KEY_COL, HERO_COL, "아이템", TRACK_COL, "상품명", "컬러 국문", "MD", "DS"]
    missing = [c for c in need if c not in H]
    if missing:
        raise ValueError(f"작업의뢰 헤더 불일치 — 없는 컬럼: {missing}")

    out: dict[str, dict] = {}
    for r in vals[1:]:
        def get(c):
            i = H.get(c)
            return str(r[i]).strip() if i is not None and len(r) > i else ""
        if not is_hero_mark(get(HERO_COL)):
            continue
        sty = _sty(get(KEY_COL))
        if not sty:
            continue
        e = out.setdefault(sty, {"heroName": "", "category": "", "track": "",
                                 "colors": [], "ownerMD": "", "ownerDesigner": ""})
        for field, colname in (("heroName", "상품명"), ("category", "아이템"),
                               ("track", TRACK_COL), ("ownerMD", "MD"), ("ownerDesigner", "DS")):
            if not e[field]:
                e[field] = get(colname)
        if not e["track"]:
            e["track"] = default_track
        c = get("컬러 국문")
        if c and c not in e["colors"]:
            e["colors"].append(c)
    return out


def load_27ss_sched(sheets, sheet_id: str | None = None,
                    today: dt.date | None = None,
                    only: set[str] | None = None,
                    plm_actuals: dict[str, dict[int, str]] | None = None,
                    tracks: set[str] | None = TRACKS, use_baseline: bool = True,
                    default_track: str = "") -> tuple[dict, list[str]]:
    """작업의뢰 시트 → {신품번: {'stages': [...], 'dates': [...], 'track': '간절기'}}, warnings.

    only 를 주면 그 신품번만(앱 PLM_DATA 후보와 교집합). 실패는 호출부가 가드 —
    여기선 예외를 그대로 올린다(조용한 0 덮어쓰기 방지: 호출부에서 '기존값 유지').
    """
    today = today or dt.date.today()
    vals = sheets.spreadsheets().values().get(
        spreadsheetId=(sheet_id or DEFAULT_SHEET_ID), range=RANGE).execute().get("values", [])
    if not vals:
        raise ValueError("작업의뢰 기획시트가 비어 있음")

    hdr = [c.replace("\n", " ").strip() for c in vals[0]]
    H = {h: i for i, h in enumerate(hdr) if h}
    _alias_key_col(H)
    need = [KEY_COL, TRACK_COL] + [c for c, _ in STAGE_COLS.values()]
    missing = [c for c in need if c not in H]
    if missing:
        raise ValueError(f"작업의뢰 헤더 불일치 — 없는 컬럼: {missing}")

    warns: list[str] = []
    # 27FW 는 MDP 트랙 베이스라인(27SS 봄/여름 행)이 맞지 않아 끈다 — STY 목표일(원단·APP·입고)만 기준
    base_by_track = load_mdp_baseline(sheets, warns=warns) if use_baseline else {}
    _src_stat: dict[str, int] = {}
    out: dict[str, dict] = {}
    # ★SKU 여러 행 → STY 단위로 묶는다. 진행 컬럼은 **전 SKU 가 끝나야 완료**(날짜=가장 늦은 날),
    #   하나라도 미완료면 미완료. 전엔 첫 행만 봐서 다른 컬러가 안 끝나도 완료로 떴다(2026-10-14).
    _done_cols = {c for c, _ in STAGE_COLS.values()} | ({FABRIC_ORDER_COL} & set(H))
    _rows_by: dict[str, list] = {}
    for r in vals[1:]:
        k = _sty(r[H[KEY_COL]] if len(r) > H[KEY_COL] else "")
        if k and not (only and k not in only):
            _rows_by.setdefault(k, []).append(r)

    def _merge_done(raws: list[str]) -> str:
        ds = [_norm_date(x) for x in raws]
        if not raws or any(d is None and (x or "").strip() != DONE_MARK for d, x in zip(ds, raws)):
            return "미완료"
        ds = [d for d in ds if d]
        return _fmt(max(ds)) if ds else DONE_MARK

    for sty, rs in _rows_by.items():
        r = rs[0]
        get = lambda c: (r[H[c]].strip() if c in H and len(r) > H[c] else "")   # noqa: E731
        track = get(TRACK_COL) or default_track
        if tracks and track not in tracks:
            warns.append(f"{sty}: 판매시즌 '{track}' 미인식 — 스킵")
            continue
        row = {c: get(c) for c in H}
        for c in _done_cols:
            row[c] = _merge_done([(x[H[c]].strip() if len(x) > H[c] else "") for x in rs])
        _bl = base_by_track.get(TRACK_TO_MDP.get(track, ""), {})
        stages, dates = build_sty_dates(row, today, sty, warns, baseline=_bl,
                                        plm_actual=(plm_actuals or {}).get(sty),
                                        src_stat=_src_stat)
        if not any(stages):
            continue                                     # 쓸 값이 하나도 없으면 주입 안 함
        out[sty] = {"stages": stages, "dates": dates, "track": track,
                    "strat": get(STRAT_COL)}
    if _src_stat:
        print(f"  · 완료 판정 — PLM 실적일 {_src_stat.get('plm', 0)}칸 · 기획시트 {_src_stat.get('sheet', 0)}칸")
    return out, warns
