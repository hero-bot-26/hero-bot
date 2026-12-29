"""시즌 작업의뢰 링크 — 이관본 '기존 대비 변경점' 탭의 표에서 읽는다 (사용자 2026-12-29).

왜 있나: 기획실이 시즌마다 작업의뢰 파일을 새로 만든다(26FW, 27SS, 27FW …). 링크가 코드에 있으면 시즌마다 개발이 필요했다
  → 콘텐츠팀이 표에 시즌 이름과 링크만 넣으면 launch_raw_sync 가 다음 매시 실행부터 그 파일을 읽는다.

규칙
  · 표 = A열 '시즌' + B열 '작업의뢰 링크' 머리글 아래 줄들. C열 '확인 결과' 는 봇이 쓴다(바뀔 때만).
  · 링크 칸은 주소 글자·하이퍼링크·파일 칩 모두 받는다.
  · 새 링크를 못 읽으면 그 시즌은 **마지막으로 정상이던 파일**로 계속 돌고(앱 시트 `_OPS_LAUNCH_SRC`), C열에 이유를 적고 스텝을 실패시켜 알린다(같은 이유로 매시 울리지 않게 C열 글이 바뀐 때만).
  · 링크가 그대로인데 못 읽으면 원천의 일시 장애로 보고 예외 — 아무것도 쓰지 않는다(예전과 같음).
  · 표를 못 찾으면 마지막 정상 목록으로 돌고 알린다. 줄을 지운 시즌은 더 안 읽는다(12/29 26FW 뺌. 입고-발매 대시보드는 기본 시즌이라 계속 본다)([자동] 품번별 탭의 기존 줄은 남는다).
"""
from __future__ import annotations

import re

from soo.hero_ops import source_registry, work_req

TAB_ID = 524288626                    # '기존 대비 변경점' — 이름이 바뀌어도 ID 로 찾는다
HEAD = ("시즌", "작업의뢰링크")
STATE_TAB = "_OPS_LAUNCH_SRC"
STATE_HEADER = ["season", "file_id", "rows_plan", "rows_sku"]
OK = "정상, 반영 중"
OK_STYLE = "정상, 반영 중. 단 발매1에 컬러 정보가 없어 줄 자동 생성은 안 됨"
SEASON_RE = re.compile(r"^(?:20)?(\d{2})(SS|FW)$")


def _n(x) -> str:
    return re.sub(r"\s+", "", str(x or ""))


def norm_season(x: str) -> str:
    m = SEASON_RE.match(_n(x).upper())
    return m[1] + m[2] if m else ""


def season_key(s: str) -> tuple[int, int]:
    """시간 순서 — 글자 순서로는 27FW 가 27SS 앞에 온다."""
    return int(s[:2]), 0 if s[2:] == "SS" else 1


def seasons_of(grids: dict) -> list[str]:
    return sorted({s for s, _ in grids}, key=season_key)


def _cell_link(c: dict) -> str:
    cand = [c.get("hyperlink", "")]
    cand += [r.get("format", {}).get("link", {}).get("uri", "") for r in c.get("textFormatRuns", [])]
    cand += [r.get("chip", {}).get("richLinkProperties", {}).get("uri", "") for r in c.get("chipRuns", [])]
    cand.append(c.get("formattedValue", ""))
    # 글자로 붙여넣은 주소가 옛 하이퍼링크를 물고 있을 수 있다 — 글자가 주소면 글자가 이긴다
    if "/d/" in cand[-1]:
        cand.insert(0, cand[-1])
    for u in cand:
        m = re.search(r"/d/([A-Za-z0-9_-]{20,})", u or "")
        if m:
            return m[1]
    return ""


def parse_table(rows: list[dict]) -> tuple[list[dict], str] | None:
    """그리드 rowData → ([{row, season, id, raw, status}], 머리글 못 찾으면 None). 순수 함수(시험용)."""
    vals = [r.get("values", []) for r in rows]
    txt = lambda r, j: (r[j].get("formattedValue", "") if j < len(r) else "")
    hi = next((i for i, r in enumerate(vals) if (_n(txt(r, 0)), _n(txt(r, 1))) == HEAD), None)
    if hi is None:
        return None
    out = []
    for i in range(hi + 1, len(vals)):
        r = vals[i]
        a, b = txt(r, 0).strip(), txt(r, 1).strip()
        fid = _cell_link(r[1]) if len(r) > 1 else ""
        if a.startswith("※"):
            break
        if not a and not b and not txt(r, 2).strip():
            continue
        out.append({"row": i + 1, "season": norm_season(a), "raw": a, "id": fid, "link": b, "status": txt(r, 2).strip()})
    return out


def _why(e: Exception) -> str:
    code = getattr(getattr(e, "resp", None), "status", None)
    if str(code) in ("403", "404"):
        return "파일을 열 수 없음. 주소와 공유 권한 확인"
    if isinstance(e, KeyError) or "Unable to parse range" in str(e):
        return "‘발매1’ 또는 ‘기획시트’ 탭이 없음. 탭 이름 확인"
    if isinstance(e, ValueError):
        return str(e)
    return ""                          # 그 밖(시간 초과·5xx) = 링크 문제가 아니다


def load_state(sheets, app: str) -> dict[str, list]:
    meta = sheets.spreadsheets().get(spreadsheetId=app, fields="sheets.properties(title)").execute()
    if not any(x["properties"]["title"] == STATE_TAB for x in meta["sheets"]):
        reg = source_registry.load_registry(sheets)      # 첫 실행 — 지금까지 쓰던 파일
        return {k.split("_", 1)[1].upper(): [source_registry.resolve(k, reg)["id"], 0, 0]
                for k in source_registry.DEFAULTS if k.startswith("launch_")}
    v = sheets.spreadsheets().values().get(spreadsheetId=app, range=f"'{STATE_TAB}'!A2:D").execute().get("values", [])
    return {r[0]: [r[1], int(r[2] or 0), int(r[3] or 0)] for r in v if len(r) >= 4 and r[0]}


def save_state(sheets, app: str, st: dict[str, list]) -> None:
    from soo.hero_ops import launch_plan
    launch_plan._ensure(sheets, STATE_TAB, STATE_HEADER)
    rows = [STATE_HEADER] + [[s, *st[s]] for s in sorted(st, key=season_key)]
    rows += [[""] * len(STATE_HEADER)] * 20      # 시즌이 줄면 옛 줄이 꼬리에 남아 load_state 가 그걸 마지막 값으로 읽는다
    sheets.spreadsheets().values().update(spreadsheetId=app, range=f"'{STATE_TAB}'!A1", valueInputOption="RAW",
                                          body={"values": rows}).execute()


def choose(entries: list[dict] | None, state: dict[str, list], load, check) -> tuple[dict, dict, dict, list[str]]:
    """표 + 마지막 정상 상태 → (grids, 새 상태, {행: 확인 결과}, 문제 목록).

    load(id) → (발매1 grid, 기획시트 grid) · check(season, 발매1, 기획) → (발매1 줄 수, 기획 줄 수, 컬러 있음) 또는 ValueError."""
    grids, new, notes, bad = {}, {}, {}, []
    if entries is None:
        bad.append("시즌 작업의뢰 표를 못 찾음(머리글 '시즌'·'작업의뢰 링크') — 마지막 정상 목록으로 돌았다")
        entries = [{"row": 0, "season": s, "raw": s, "id": v[0], "link": "", "status": ""} for s, v in state.items()]

    def use(season: str, fid: str) -> bool:
        p, k = load(fid)
        np_, nk, colored = check(season, p, k)
        old = state.get(season)
        if old and old[0] == fid and (np_ < old[1] * 0.5 or nk < old[2] * 0.5):
            raise RuntimeError(f"[{season}] 줄 수 급감 발매1 {old[1]}→{np_} · 기획 {old[2]}→{nk} — 반쯤 읽은 것으로 보고 쓰지 않는다")
        grids[(season, "발매1")], grids[(season, "기획")] = p, k
        new[season] = [fid, np_, nk]
        return colored

    for e in entries:
        s, why = e["season"], ""
        if not s:
            why = "시즌은 27SS, 27FW처럼 입력"
        elif s in new:
            why = "같은 시즌이 두 줄. 한 줄만 남기기"
        elif not e["id"]:
            why = "작업의뢰 링크를 넣어 주세요"
        if not why:
            try:
                notes[e["row"]] = OK if use(s, e["id"]) else OK_STYLE
                continue
            except Exception as x:                       # noqa: BLE001 — 링크 문제만 골라 적고 나머지는 그대로 올린다
                why = _why(x)
                if not why or (state.get(s) or [""])[0] == e["id"]:
                    raise
        back = state.get(s) if s and s not in new else None
        if back:
            use(s, back[0])
            why += " (이전 파일로 계속 반영 중)"
        notes[e["row"]] = "오류: " + why
        bad.append(f"{e['raw'] or '(시즌 빈칸)'} {why}")
    if not grids:
        raise RuntimeError("읽을 수 있는 시즌 작업의뢰가 하나도 없다")
    return grids, new, notes, bad


def load(sheets, drive, sid: str, app: str, check, apply: bool):
    """→ (grids, 새로 알릴 문제, 시즌 구성이 바뀌었나, 상태 저장 함수).

    저장은 호출부가 [자동] 탭을 다 쓴 뒤에 부른다 — 먼저 저장하면 쓰다 실패했을 때 다음 실행이 '구성 변화'를 몰라 빈칸 가드에 막힌다."""
    m = sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties(sheetId,title)").execute()
    title = next((x["properties"]["title"] for x in m["sheets"] if x["properties"]["sheetId"] == TAB_ID), None)
    entries = None
    if title:
        g = sheets.spreadsheets().get(spreadsheetId=sid, ranges=[f"'{title}'!A1:C200"], fields=(
            "sheets(data(rowData(values(formattedValue,hyperlink,textFormatRuns(format(link)),chipRuns))))")).execute()
        entries = parse_table(g["sheets"][0]["data"][0].get("rowData", []))
    if entries is not None and not entries:
        entries = None                                   # 표를 통째로 비웠다 — 실수로 본다
    state = load_state(sheets, app)
    grids, new, notes, bad = choose(
        entries, state,
        lambda fid: (work_req.load_grid(sheets, drive, fid, "발매1"), work_req.load_grid(sheets, drive, fid, work_req.TAB)), check)
    print("[src] " + " · ".join(f"{s} {v[0][:8]}… 발매1 {v[1]:,} 기획 {v[2]:,}" for s, v in new.items())
          + (" · 문제: " + " / ".join(bad) if bad else ""))
    if apply:
        up = [{"range": f"'{title}'!C{e['row']}", "values": [[notes[e["row"]]]]}
              for e in entries or [] if notes.get(e["row"]) and notes[e["row"]] != e["status"]]
        if up:
            sheets.spreadsheets().values().batchUpdate(spreadsheetId=sid, body={"valueInputOption": "RAW", "data": up}).execute()
    keep = {s: v for s, v in state.items() if s not in new and any(b.startswith(s) for b in bad)}
    after = {**keep, **new}

    def commit() -> None:
        if after != state:
            save_state(sheets, app, after)
    changed = set(after) != set(state)
    if changed:
        print(f"[src] 시즌 구성 변경 {sorted(state)} → {sorted(after)}")
    if entries is None:
        return grids, bad, changed, commit
    return grids, [f"{e['raw'] or '(시즌 빈칸)'} {notes[e['row']]}" for e in entries
                   if notes[e["row"]].startswith("오류") and notes[e["row"]] != e["status"]], changed, commit
