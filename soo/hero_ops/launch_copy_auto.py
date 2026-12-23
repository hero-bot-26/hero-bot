"""발매 예정 리스트 **이관본**(콘텐츠팀 소유) [2026년] 자동화 — launch_raw_sync 가 이관본 RAW·컬러 상세를 쓴 직후 부른다.

배경(사용자 2026-12-11): 이관본은 콘텐츠가 소유하고, 리테일은 'O/X 확인'만 친다("어 이거 내일 발매되네 / 아냐 이건 안 돼").
  ① 발매 요청 줄 자동 생성 — 작업의뢰 발매1(27SS 품번×컬러)에 있는데 [2026년] 에 없는 품번&컬러를 발매 D-28 안에 들어오면 추가.
     ★하루 한 번 — KST 11시 이후 첫 실행에서만(사용자 2026-12-23). 11시 실행이 빠지면 다음 매시 실행이 대신한다. 나머지(②③)는 매시.
     B 요청 일자 = 발매1 발매일 · I 품번 · K 품번&컬러 · H 제품 구분 · AG 작성시간 · '생성 경로' = 자동(발매1).
     C 요청 시간(11:00/17:00)은 콘텐츠가 고른다(빈칸 → '필수 정보 점검'에 잡힌다).
  ② 빈칸 채우기 — H 제품 구분(성별·팀 구분에서) · M 고위험 소재(상품명·혼용률에서 다운/캐시미어로 **확인될 때만**, '해당없음'은 안 넣는다).
  ③ AC 발매 완료 — 입고-발매 대시보드 `_OPS_LAUNCH`(상품 DB 판매중 전환) 가 발매완료·지연발매면 체크. **켜기만 하고 끄지 않는다.**
★사람이 쓴 칸은 덮지 않는다 — 전부 '빈칸일 때만'(AC 는 FALSE→TRUE 만). 기본 드라이런, --apply 때만 쓴다([[CLAUDE 1-7]]).
★열은 4행 라벨로 찾는다([[CLAUDE 1-1]]).
"""
from __future__ import annotations

import collections
import datetime as _dt
import re

from soo.hero_ops import work_req

TAB = "2026년"
HDR_ROW, DATA_ROW = 4, 5
CREATE_DAYS = 28                  # 발매일이 내일 ~ +28일이면 요청 줄을 만든다(리스트 실측 범위 11/09~12/30 ≈ 3~4주 앞)
CREATE_HOUR = 11                  # 요청 줄 생성 시각(KST) — 마지막 생성일은 시트 developerMetadata 에 남긴다
CREATE_KEY = "launch_create_last"
CREATE_MAX = 400                  # 한 번에 이보다 많으면 이상 — 쓰지 않는다
APP_SHEET_ID = "1_tZDl-heZyWT4VQYIAT3ZHFeMoQlK2FSOpEMyZjqvm0"
LAUNCH_TAB = "_OPS_LAUNCH"
LAUNCHED = ("발매완료", "지연발매")
ORIGIN_LABEL, ORIGIN_AUTO = "생성 경로", "자동(발매1)"
H_OF_GENDER = {"남성": "맨즈", "여성": "우먼즈", "키즈": "키즈"}


def _n(x) -> str:
    return re.sub(r"\s+", "", str(x or ""))


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def h_of(gender: str, team: str) -> str:
    """[2026년] H 제품 구분 — 기존 수기 관행(실측 12/11: 맨즈↔남성 132·우먼즈↔여성 62·홈 21) 대로 성별 우선."""
    if team == "홈":
        return "홈"
    return H_OF_GENDER.get(gender, "제품" if gender == "공용" else "")


def risk_of(names: list[str], blends: list[str], fabric2: list[str]) -> str:
    """고위험 소재 — 확인될 때만 '다운'/'캐시미어'. 12/11 실측: 상품명 키워드가 기존 수기 다운 13/13·캐시미어 20/24 와 일치, 해당없음 131 중 오탐 0."""
    t = " ".join(names)
    b = " ".join(blends).lower()
    if "캐시미어" in t or "cashmere" in b:
        return "캐시미어"
    if "다운" in t or "다운" in fabric2 or re.search(r"\b(down|duck|goose)\b", b):
        return "다운"
    return ""


def _style_facts(grids: dict) -> dict[str, dict]:
    """품번 → {blend: [...], fabric2: [...]} — 기획시트 '혼용률'(27SS)·'2'(26FW 다운/패딩) 라벨로."""
    out: dict[str, dict] = collections.defaultdict(lambda: {"blend": [], "fabric2": []})
    for season in ("26FW", "27SS"):
        g = grids.get((season, "기획"))
        if not g:
            continue
        hi = next(i for i, r in enumerate(g[:15]) if "신품번+SKU" in {_n(x) for x in r})
        h = [_n(x) for x in g[hi]]
        sk = h.index("신품번+SKU")
        bj = h.index("혼용률") if "혼용률" in h else None
        fj = h.index("2") if "2" in h else None
        for r in g[hi + 1:]:
            sty = str(r[sk - 1]).strip() if sk - 1 < len(r) else ""
            if not sty:
                continue
            if bj is not None and bj < len(r) and str(r[bj]).strip():
                out[sty]["blend"].append(str(r[bj]).strip())
            if fj is not None and fj < len(r) and str(r[fj]).strip():
                out[sty]["fabric2"].append(str(r[fj]).strip())
    return out


def _launch_states(sheets) -> dict[str, str]:
    v = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{LAUNCH_TAB}'!A1:L").execute().get("values", [])
    hi = next(i for i, r in enumerate(v[:5]) if r[:2] == ["plan", "sku"])
    h = v[hi]
    si, ti = h.index("sku"), h.index("state")
    return {r[si]: r[ti] for r in v[hi + 1:] if len(r) > ti}


def create_due(now: _dt.datetime, last: str) -> bool:
    """오늘 요청 줄을 만들 차례인가 — 11시(KST) 이후이고 오늘 아직 안 만들었을 때만."""
    return now.hour >= CREATE_HOUR and last != now.date().isoformat()


def _create_mark(sheets, sid: str) -> dict | None:
    r = sheets.spreadsheets().developerMetadata().search(spreadsheetId=sid, body={"dataFilters": [
        {"developerMetadataLookup": {"metadataKey": CREATE_KEY}}]}).execute()
    m = r.get("matchedDeveloperMetadata", [])
    return m[0]["developerMetadata"] if m else None


def _save_mark(sheets, sid: str, mark: dict | None, day: str) -> None:
    if mark:
        req = {"updateDeveloperMetadata": {"dataFilters": [{"developerMetadataLookup": {"metadataId": mark["metadataId"]}}],
                                           "developerMetadata": {"metadataValue": day}, "fields": "metadataValue"}}
    else:
        req = {"createDeveloperMetadata": {"developerMetadata": {"metadataKey": CREATE_KEY, "metadataValue": day,
                                                                 "location": {"spreadsheet": True}, "visibility": "DOCUMENT"}}}
    sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [req]}).execute()


def run(sheets, sid: str, detail: list[list[str]], detail_hdr: list[str], grids: dict, gender_map: dict,
        apply: bool, now: _dt.datetime) -> dict:
    today = now.date()
    meta = sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties(title,gridProperties)").execute()
    p = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == TAB)
    last = _col(p["gridProperties"]["columnCount"])
    hdr = sheets.spreadsheets().values().get(spreadsheetId=sid, range=f"'{TAB}'!A{HDR_ROW}:{last}{HDR_ROW}").execute()["values"][0]
    J = {_n(x): j for j, x in enumerate(hdr) if _n(x)}
    need = ["요청일자", "요청시간", "제품구분", "품번", "품번&컬러", "고위험소재", "발매완료", "작성시간", _n(ORIGIN_LABEL)]
    miss = [x for x in need if x not in J]
    if miss:
        raise RuntimeError(f"[2026년] 라벨 못 찾음: {miss}")
    cB, cC, cH, cI, cK, cM, cAC, cAG, cO = (J[x] for x in need)
    grid = sheets.spreadsheets().values().get(spreadsheetId=sid, range=f"'{TAB}'!A{DATA_ROW}:{last}",
                                              valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
    W = len(hdr)
    grid = [(r + [""] * W)[:W] for r in grid]
    used = [i for i, r in enumerate(grid) if str(r[cI]).strip() or str(r[cK]).strip()]
    last_used = used[-1] if used else -1
    have_k = {str(r[cK]).strip() for r in grid if str(r[cK]).strip()}
    have_style_only = {str(r[cI]).strip() for r in grid if str(r[cI]).strip() and not str(r[cK]).strip()}
    D = {h: j for j, h in enumerate(detail_hdr)}
    facts = _style_facts(grids)
    names = collections.defaultdict(list)
    team = {}
    for d in detail:
        names[d[D["품번"]]].append(d[D["상품명"]])
        team.setdefault(d[D["품번"]], d[D["구분"]])
    upd: list[dict] = []
    st = collections.Counter()

    def put(row_i: int, j: int, val) -> None:
        upd.append({"range": f"'{TAB}'!{_col(j + 1)}{DATA_ROW + row_i}", "values": [[val]]})

    # ① 요청 줄 생성
    cand = {}
    for d in detail:
        k, sty = d[D["조회키"]], d[D["품번"]]
        ld = work_req.norm_date(d[D["발매일"]])
        if not k or not ld or not (today < ld <= today + _dt.timedelta(days=CREATE_DAYS)):
            continue
        if k in have_k or sty in have_style_only or k in cand:
            continue
        if "오프라인" in d[D["컬러추가"]]:          # 발매1 '컬러추가' 칸 '오프라인 전용' — 온라인 발매 요청 대상 아님(12/11 후보 24줄)
            st["제외: 오프라인 전용"] += 1
            continue
        cand[k] = (ld, sty, h_of(d[D["성별"]], d[D["구분"]]))
    st["생성 대상"] = len(cand)
    mark = _create_mark(sheets, sid)
    last_day = (mark or {}).get("metadataValue", "")
    due = create_due(now, last_day)
    if not due:
        st["생성 대기"] = f"하루 한 번 {CREATE_HOUR}시(KST) · 마지막 생성 {last_day or '없음'}"
        cand = {}
    if len(cand) > CREATE_MAX:
        st["생성 보류"] = f"{len(cand)}줄 > {CREATE_MAX} — 이상으로 보고 만들지 않는다"
        cand = {}
        due = False                             # 못 만들었으니 오늘 생성한 것으로 치지 않는다
    free = [i for i in range(last_used + 1, len(grid)) if not any(str(grid[i][j]).strip() for j in (cB, cC, cH, cI, cK))]
    if len(free) < len(cand):
        raise RuntimeError(f"[2026년] 빈 줄 {len(free)} < 만들 줄 {len(cand)} — 그리드를 늘려야 한다")
    stamp = now.strftime("%Y-%m-%d %H:%M")
    for (k, (ld, sty, h)), i in zip(sorted(cand.items(), key=lambda x: (x[1][0], x[0])), free):
        for j, v in ((cB, ld.isoformat()), (cI, sty), (cK, k), (cH, h), (cAG, stamp), (cO, ORIGIN_AUTO)):
            if v:
                put(i, j, v)
    st["예(생성)"] = [f"{ld:%m/%d} {k}" for k, (ld, _, _) in sorted(cand.items(), key=lambda x: (x[1][0], x[0]))[:5]]
    # ② 빈칸 채우기(기존 줄)
    for i in used:
        r = grid[i]
        sty = str(r[cI]).strip()
        if not sty:
            continue
        if not str(r[cH]).strip():
            h = h_of(gender_map.get(sty, ""), team.get(sty, ""))
            if h:
                put(i, cH, h); st["H 제품 구분 채움"] += 1
        if not str(r[cM]).strip():
            f = facts.get(sty, {"blend": [], "fabric2": []})
            m = risk_of(names.get(sty, []) + [str(r[J.get("제품명", cI)])], f["blend"], f["fabric2"])
            if m:
                put(i, cM, m); st["M 고위험 소재 채움"] += 1
    # 새로 만든 줄도 고위험 소재 확인
    for (k, (ld, sty, h)), i in zip(sorted(cand.items(), key=lambda x: (x[1][0], x[0])), free):
        f = facts.get(sty, {"blend": [], "fabric2": []})
        m = risk_of(names.get(sty, []), f["blend"], f["fabric2"])
        if m:
            put(i, cM, m); st["M 고위험 소재 채움(새 줄)"] += 1
    # ③ 발매 완료(켜기만)
    try:
        states = _launch_states(sheets)
        for i in used:
            r = grid[i]
            k = str(r[cK]).strip()
            if k and states.get(k) in LAUNCHED and str(r[cAC]).strip().upper() != "TRUE":
                put(i, cAC, True); st["AC 발매 완료 체크"] += 1
    except Exception as e:                      # noqa: BLE001 — 대시보드 탭 문제로 나머지를 막지 않는다
        st["AC 건너뜀"] = f"{type(e).__name__}: {e}"
    st["쓸 칸"] = len(upd)
    if apply and upd:
        for s in range(0, len(upd), 500):
            sheets.spreadsheets().values().batchUpdate(spreadsheetId=sid, body={"valueInputOption": "USER_ENTERED",
                                                                                "data": upd[s:s + 500]}).execute()
    if apply and due:                           # 쓰기가 끝난 뒤에만 표시 — 중간에 끊기면 다음 실행이 다시 만든다(있는 키는 건너뜀)
        _save_mark(sheets, sid, mark, today.isoformat())
    return dict(st)
