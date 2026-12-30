"""기존 발매 예정 리스트(리테일 원본)의 사람 입력 → 콘텐츠팀 이관본, 하루 한 번 (사용자 2026-12-30 "당분간 원본 기준으로 매일").

왜 있나: 새 시트로 완전히 넘어가기 전까지 원본에 입력이 계속된다. 차주 발매 리스트 슬랙(launch_week, 목 09시)은 이관본을 읽으므로 그 전에 맞춰 둔다.
흐름: 매시 CI, launch_raw_sync 뒤 · launch_week 앞. KST 08시 이후 첫 실행에서만(실패하면 다음 매시 실행이 다시).
규칙
  · 지난번에 본 원본 값과 비교해 **원본에서 바뀐 칸만** 옮긴다(상태 = 앱 시트 `_OPS_LAUNCH_ORIG`).
    → 콘텐츠팀이 이관본에 직접 고친 칸, 발매1 을 따라 바뀐 요청 일자는 원본이 다시 바뀔 때까지 그대로다. 둘 다 바뀌면 원본이 이긴다.
  · 첫 실행(상태 없음)은 다른 칸을 전부 옮기되 요청 일자는 뺀다(이관본은 발매1 날짜를 따라가 있다).
  · 원본이 빈칸이 된 것은 옮기지 않는다. 체크 해제(TRUE→FALSE)는 옮긴다 — 발매 완료만 예외(이관본은 판매 전환으로 켜진다).
  · 원본에 새로 생긴 줄은 이관본에 추가한다. 전에 본 줄이 이관본에 없으면 사람이 지운 것 → 다시 안 만든다. 줄 삭제는 하지 않는다.
  · 이관본의 수식 칸은 쓰지 않는다. 원본은 읽기만 한다.
끄기: 전환이 끝나면 ENABLED = False.

  python -m soo.hero_ops.launch_orig_sync                  # 드라이런(시각 무관)
  python -m soo.hero_ops.launch_orig_sync --apply          # 하루 한 번 게이트
  python -m soo.hero_ops.launch_orig_sync --apply --force  # 게이트 무시
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
from pathlib import Path

from soo.auth import build_services, get_credentials
from soo.hero_ops import work_req
from soo.hero_ops.launch_copy_auto import APP_SHEET_ID, HDR_ROW, MOVE_MAX, ORIGIN_LABEL, _col, _n, req_tab
from soo.hero_ops.launch_raw_sync import COPY_ID, SHEET_ID as ORIG_ID

ENABLED = True
RUN_HOUR = 8
STATE_TAB, STATE_HEADER, LAST = "_OPS_LAUNCH_ORIG", ["key", "values"], "__last__"
ORIGIN_ORIG = "자동(기존 시트)"
ADD_MAX = 150
HERO = Path(__file__).resolve().parents[2]
DATE, DONE = "요청일자", "발매완료"
COLS = [DATE, "요청시간", "제품구분", "고위험소재", "제출서류", "선승인티켓링크(D-117시까지)", "성적서/접수증등록여부", "옵션",
        "상품정보등록현황", "비고", "추가발매승인티켓", "추가발매승인", DONE, "발매취소사유", "발매취소", "작성시간",
        "디자인요청완료", "이미지수급완료", "업로드요청완료", "디자이너", "이미지전달", "Mas업로드여부"]


def decide(h: str, x: str, y: str, prev: str | None, first: bool) -> bool:
    """이 칸을 원본 값으로 쓸까. x=원본 지금, y=이관본 지금, prev=지난번 원본(None=처음 본 줄). 순수 함수(시험용)."""
    if x == y or not x:
        return False
    if x.upper() == "FALSE":
        return h != DONE and prev is not None and prev.upper() == "TRUE" and y.upper() == "TRUE"
    if x == "-" and y:                                  # '-' 는 해당 없음 기본값 — 적힌 값을 지우지 않는다
        return False
    if prev is None:
        return not (h == DATE and y)
    return x != prev


def pair_rows(o: list[dict], c: list[dict], known: set[str]) -> tuple[list[tuple[int, int]], list[int], list[int]]:
    """원본 줄 ↔ 이관본 줄 → (짝, 추가할 원본 줄, 짝 없는 원본 줄). 줄 = {sty, key, date, id}. 순수 함수."""
    by = collections.defaultdict(list)
    for j, r in enumerate(c):
        if r["sty"]:
            by[r["key"] or r["sty"]].append(j)
    pairs, used, left = [], set(), []
    cnt = collections.Counter(r["key"] or r["sty"] for r in o if r["sty"])
    seen = collections.Counter()
    for i, r in enumerate(o):
        if not r["sty"]:
            continue
        k = r["key"] or r["sty"]
        cand = [j for j in by[k] if j not in used]
        same = [j for j in cand if c[j]["date"] == r["date"]]
        n = seen[k]
        seen[k] += 1
        if cnt[k] == len(by[k]):
            j = by[k][n]                                # 줄 수가 같으면 순서대로(날짜가 바뀐 줄도 짝)
        elif same:
            j = same[0]
        elif cand and len(cand) >= cnt[k] - n:
            j = cand[0]
        else:
            left.append(i)
            continue
        pairs.append((i, j))
        used.add(j)
    add, lost = [], []
    for i in left:
        r = o[i]
        # 컬러 없이 품번만 적은 줄·오타 줄 → 같은 품번·날짜의 남은 줄
        j = next((j for j, x in enumerate(c) if j not in used and x["sty"] == r["sty"] and x["date"] == r["date"]), None)
        if j is not None:
            pairs.append((i, j))
            used.add(j)
        elif r["id"] in known or (not r["key"] and any(x["sty"] == r["sty"] for x in c)):
            lost.append(i)
        else:
            add.append(i)
    return pairs, add, lost


def _load(sheets, sid: str) -> dict:
    p = req_tab(sheets, sid)                            # 탭 이름은 해마다 바뀐다 — 사본이라 탭 ID 가 같다
    t = p["title"].replace("'", "''")
    end = _col(p["gridProperties"]["columnCount"])
    a, b = (sheets.spreadsheets().values().get(spreadsheetId=sid, range=f"'{t}'!A{HDR_ROW}:{end}", valueRenderOption=o)
            .execute().get("values", []) for o in ("FORMATTED_VALUE", "FORMULA"))
    J = {_n(x): j for j, x in reversed(list(enumerate(a[0]))) if _n(x)}
    miss = [x for x in COLS + ["품번", "품번&컬러"] if x not in J]
    if miss:
        raise RuntimeError(f"[{p['title']}] {sid[:8]} 라벨 못 찾음: {miss}")
    W = p["gridProperties"]["columnCount"]
    N = p["gridProperties"]["rowCount"] - HDR_ROW
    pad = lambda g: [([str(x) if not isinstance(x, (int, float, bool)) else x for x in r] + [""] * W)[:W] for r in g[1:]] + [[""] * W] * (N - len(g) + 1)
    v, f = pad(a), pad(b)
    rows, seen = [], collections.Counter()
    for r in v:
        g = lambda h: str(r[J[h]]).strip()
        k = g("품번&컬러") or g("품번")
        rows.append({"sty": g("품번"), "key": g("품번&컬러"), "date": g(DATE), "id": f"{k}#{seen[k]}"})
        if k:
            seen[k] += 1
    return {"t": t, "J": J, "v": v, "f": f, "rows": rows}


def _state(sheets) -> dict[str, dict]:
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title)").execute()
    if not any(x["properties"]["title"] == STATE_TAB for x in meta["sheets"]):
        return {}
    v = sheets.spreadsheets().values().get(spreadsheetId=APP_SHEET_ID, range=f"'{STATE_TAB}'!A2:B").execute().get("values", [])
    return {r[0]: json.loads(r[1]) for r in v if len(r) > 1 and r[0]}


def _save_state(sheets, st: dict[str, dict]) -> None:
    from soo.hero_ops import launch_plan
    launch_plan._ensure(sheets, STATE_TAB, STATE_HEADER)
    rows = [STATE_HEADER] + [[k, json.dumps(x, ensure_ascii=False)] for k, x in sorted(st.items())]
    meta = sheets.spreadsheets().get(spreadsheetId=APP_SHEET_ID, fields="sheets.properties(title,sheetId,gridProperties)").execute()
    p = next(x["properties"] for x in meta["sheets"] if x["properties"]["title"] == STATE_TAB)
    if p["gridProperties"]["rowCount"] < len(rows) + 50:
        sheets.spreadsheets().batchUpdate(spreadsheetId=APP_SHEET_ID, body={"requests": [{"updateSheetProperties": {
            "properties": {"sheetId": p["sheetId"], "gridProperties": {"rowCount": len(rows) + 1000}}, "fields": "gridProperties.rowCount"}}]}).execute()
    # 키는 줄지 않는다(이전 상태를 물려받는다) — 덮어쓰면 꼬리가 남지 않는다
    sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{STATE_TAB}'!A1", valueInputOption="RAW",
                                          body={"values": rows}).execute()


def run(sheets, apply: bool, force: bool, now: _dt.datetime) -> None:
    st = _state(sheets)
    today = now.date()
    if apply and not force and (now.hour < RUN_HOUR or st.get(LAST, {}).get("day") == today.isoformat()):
        print(f"[orig] 차례 아님 — 하루 한 번 {RUN_HOUR}시 이후, 마지막 {st.get(LAST, {}).get('day', '없음')}")
        return
    first = not st
    O, C = _load(sheets, ORIG_ID), _load(sheets, COPY_ID)
    no, nc = sum(bool(r["sty"]) for r in O["rows"]), sum(bool(r["sty"]) for r in C["rows"])
    print(f"[orig] 원본 {no}줄 · 이관본 {nc}줄 · 지난 상태 {max(len(st) - 1, 0)}줄")
    if no < max(100, st.get(LAST, {}).get("rows", 0) // 2):
        raise RuntimeError(f"[orig] 원본 {no}줄 — 지난번({st.get(LAST, {}).get('rows', 0)})의 절반 미만, 반쯤 읽은 것으로 보고 쓰지 않는다")
    pairs, add, lost = pair_rows(O["rows"], C["rows"], set(st))
    upd, log, cnt = [], [], collections.Counter()

    def put(j: int, h: str, val) -> None:
        upd.append({"range": f"'{C['t']}'!{_col(C['J'][h] + 1)}{HDR_ROW + 1 + j}", "values": [[val]]})

    old = (today - _dt.timedelta(days=60)).isoformat()
    ov = lambda i, h: str(O["v"][i][O["J"][h]]).strip()
    bad_date = lambda x: (d := work_req.norm_date(x.replace(" ", ""))) is None or d.isoformat() < old   # 연도 오타(2026-01-06) 방지
    for i, j in pairs:
        prev = st.get(O["rows"][i]["id"])
        for h in COLS:
            x, y = ov(i, h), str(C["v"][j][C["J"][h]]).strip()
            if str(O["f"][i][O["J"][h]]).startswith("=") or str(C["f"][j][C["J"][h]]).startswith("="):
                continue
            if h == DATE and x and x != y and (prev is None or x != prev.get(h, "")) and (bad_date(x) or (prev is None and y)):
                log.append(f"요청 일자 다름(안 옮김) {O['rows'][i]['id']} 원본 {x} / 이관본 {y}")
                continue
            if decide(h, x, y, None if prev is None else prev.get(h, ""), first):
                put(j, h, O["f"][i][O["J"][h]])
                cnt[h] += 1
                log.append(f"{HDR_ROW + 1 + j}행 {O['rows'][i]['id']} {h}: {y or '빈칸'} → {x}")
    if cnt[DATE] > MOVE_MAX or len(add) > ADD_MAX:
        raise RuntimeError(f"[orig] 요청 일자 {cnt[DATE]}칸·새 줄 {len(add)} — 이상으로 보고 쓰지 않는다")
    last_used = max((j for j, r in enumerate(C["rows"]) if r["sty"] or r["key"]), default=-1)
    free = [j for j in range(last_used + 1, len(C["rows"])) if not any(str(C["v"][j][C["J"][h]]).strip() for h in (DATE, "요청시간", "제품구분"))]
    if len(free) < len(add):
        raise RuntimeError(f"[orig] 빈 줄 {len(free)} < 추가할 줄 {len(add)}")
    for i, j in zip(add, free):
        r = O["rows"][i]
        for h in ("품번", "품번&컬러"):
            if ov(i, h):
                put(j, h, ov(i, h))
        for h in COLS:
            x = O["f"][i][O["J"][h]]
            if ov(i, h) and ov(i, h).upper() != "FALSE" and not str(x).startswith("=") and not str(C["f"][j][C["J"][h]]).startswith("="):
                put(j, h, x)
        if _n(ORIGIN_LABEL) in C["J"]:
            put(j, _n(ORIGIN_LABEL), ORIGIN_ORIG)
        log.append(f"{HDR_ROW + 1 + j}행 새 줄 {r['id']} {r['date']}")
    for i in lost:
        log.append(f"이관본에 짝 없음(안 만듦) {O['rows'][i]['id']} {O['rows'][i]['date']}")
    print(f"[orig] 짝 {len(pairs)} · 새 줄 {len(add)} · 짝 없음 {len(lost)} · 쓸 칸 {len(upd)} {dict(cnt)}")
    for x in log[:200]:
        print("  ", x)
    if not apply:
        return
    if upd:
        (HERO / "backups").mkdir(exist_ok=True)
        (HERO / "backups" / f"launch_orig_{COPY_ID}_{now:%Y%m%d_%H%M%S}.json").write_text(json.dumps(C["f"], ensure_ascii=False), encoding="utf-8")
        # ★행 번호로 쓴다 — 읽는 사이 행이 움직였으면 엉뚱한 줄에 들어간다. 쓰기 직전에 다시 대조
        for h in ("품번", "품번&컬러"):
            c = _col(C["J"][h] + 1)
            again = sheets.spreadsheets().values().get(spreadsheetId=COPY_ID, range=f"'{C['t']}'!{c}{HDR_ROW + 1}:{c}").execute().get("values", [])
            a = [str((r or [""])[0]).strip() for r in again]
            b = [r["sty" if h == "품번" else "key"] for r in C["rows"]]
            if a + [""] * (len(b) - len(a)) != b:
                print("[orig] 읽는 사이 행이 바뀜 — 다음 매시 실행에서 다시")
                return
        for s in range(0, len(upd), 500):
            sheets.spreadsheets().values().batchUpdate(spreadsheetId=COPY_ID, body={"valueInputOption": "RAW", "data": upd[s:s + 500]}).execute()
    new = dict(st)
    for i, r in enumerate(O["rows"]):
        if r["sty"]:
            new[r["id"]] = {h: ov(i, h) for h in COLS if ov(i, h)}
    new[LAST] = {"day": today.isoformat(), "rows": no, "at": f"{now:%Y-%m-%d %H:%M}"}
    _save_state(sheets, new)                            # 쓰기가 끝난 뒤에만 — 중간에 끊기면 다음 실행이 다시 한다
    print("[orig] 기입 완료")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if not ENABLED:
        print("[orig] 꺼짐")
        return
    sheets = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))["sheets"]
    now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(hours=9)
    run(sheets, a.apply, a.force, now)


if __name__ == "__main__":
    main()
