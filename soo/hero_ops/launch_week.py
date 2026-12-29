"""차주·금일 발매 예정 리스트 — 매주 목요일/발매 당일 슬랙 스레드 + 그 뒤 바뀐 일정은 차주 스레드에 댓글 (2026-12-29).

왜 있나 (양도원님 12/23 문의 · 사용자 12/29 지시)
  콘텐츠가 매주 [발매 요청] 탭을 캡처해 '차주 발매 예정 리스트' 스레드를 만들고, 유관부서가 거기서 일정 변경을 확인했다.
  올린 뒤에도 일정이 계속 바뀌어 그 대응까지 전부 수기였다 → 올리기와 '변경 댓글' 둘 다 봇이 한다.

흐름 (매시 CI, launch_raw_sync **뒤** — 그 스텝이 발매1 날짜 변경을 [발매 요청] 요청 일자에 먼저 반영한다)
  ⓪ 발매가 있는 날 09시 이후 첫 실행(16시까지): 그날 발매분을 같은 모양으로 올린다(원장 키 day|날짜|받는 곳).
  ① 목요일 09시(KST) 이후 첫 실행: 다음 주(월~일) 발매분을 본문(날짜·시간별 SKU 수) + 댓글(제품 구분별 표)로 올린다.
     목요일 실행이 빠지면 그 주 일요일까지 다음 실행이 대신한다. 원장(주차×받는 곳)으로 한 번만.
  ② 08~20시: 올린 주가 끝날 때까지 올릴 때의 목록과 지금 [발매 요청] 을 비교해 날짜·시간 변경, 빠짐, 추가를 스레드에 댓글로 단다.
     빈 요청 시간이 채워진 것은 변경으로 안 본다(콘텐츠가 매주 하는 정상 입력).
원천 = 이관본 [발매 요청] 탭(COPY_ID). 열은 4행 라벨로 찾는다.
★TARGET 은 지금 수영님 DM. 채널로 바꾸면 원장 키가 달라져 새 채널에 새로 나간다(DM 시험이 실발송을 막지 않는다).

사용법
  python -m soo.hero_ops.launch_week              # 드라이런(본문·표·변경 출력)
  python -m soo.hero_ops.launch_week --apply      # 시각 게이트대로 발송
  python -m soo.hero_ops.launch_week --preview    # 지금 다음 주 목록을 수영님 DM 으로([미리보기], 원장 안 씀)
"""
from __future__ import annotations

import argparse
import collections
import datetime as _dt
import json
import os
import re
from pathlib import Path

from soo.auth import build_services, get_credentials
from soo.hero_ops import work_req
from soo.hero_ops.launch_copy_auto import APP_SHEET_ID, HDR_ROW, _n, fill_down, req_tab

HERO = Path(__file__).resolve().parents[2]
SHEET_ID = "1rRBEXqD26VXeNciGL0Hz-5c3Y9ImEyFn-GiF1Lg8veI"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?gid=1004885207#gid=1004885207"
PREVIEW_TO = "U09BU1F85TR"
TARGET = PREVIEW_TO              # 받는 곳(채널 ID) — 채널이 정해지면 여기만 바꾼다
POST_WEEKDAY, POST_HOUR = 3, 9   # 목요일 09시 — #pb제품발매-및-관리 12월 수기 공유 7건 중 5건이 목 09시
DAY_HOURS = range(9, 17)         # 금일 리스트도 수기 때 발매 당일 09시. 발매 시각(보통 17시)이 지나면 안 올린다
LEDGER = "_OPS_LAUNCH_WEEK"
LEDGER_HEADER = ["key", "week", "target", "channel_ts", "posted_at", "state", "updated_at"]
GROUPS = ["맨즈", "우먼즈", "키즈", "제품", "홈"]
WD = "월화수목금토일"
MIN_ROWS = 100                   # 실측 600행대 — 이보다 적으면 탭을 반쯤 읽은 것


def md(iso: str) -> str:
    d = _dt.date.fromisoformat(iso)
    return f"{d.month}/{d.day}({WD[d.weekday()]})"


def _date(x: str) -> _dt.date | None:
    """입고 예정일 열은 '2027. 1. 13' 서식이라 공백을 뺀다(안 빼면 전부 빈칸으로 읽힌다)."""
    return work_req.norm_date(x.replace(" ", ""))


def read_items(sheets) -> dict[str, dict]:
    """[발매 요청] → 품번&컬러(없으면 품번#행) → {d, t, g, s, n, inb, pre}. 발매 취소 줄은 뺀다."""
    tab = req_tab(sheets, SHEET_ID)["title"].replace("'", "''")
    v = sheets.spreadsheets().values().get(spreadsheetId=SHEET_ID, range=f"'{tab}'!A{HDR_ROW}:CZ").execute().get("values", [])
    J = {_n(x): j for j, x in reversed(list(enumerate(v[0])))}
    need = ["요청일자", "요청시간", "제품구분", "품번", "품번&컬러", "제품명", "상품입고예정일", "예약여부", "발매취소"]
    miss = [x for x in need if x not in J]
    if miss:
        raise RuntimeError(f"[발매 요청] 라벨 못 찾음: {miss}")
    out: dict[str, dict] = {}
    fs = [{x: (str(r[J[x]]).strip() if J[x] < len(r) else "") for x in need} for r in v[1:]]
    eff = fill_down([(f["품번"], f["요청일자"], f["요청시간"]) for f in fs])   # 첫 행에만 적은 일자·시간 물려받기
    for f, (ed, et) in zip(fs, eff):
        d = _date(ed)
        if not f["품번"] or not d or f["발매취소"].upper() == "TRUE":
            continue
        k = f["품번&컬러"] or f["품번"]
        inb = _date(f["상품입고예정일"])
        it = {"d": d.isoformat(), "t": et, "g": f["제품구분"] or "기타", "s": f["품번"], "n": f["제품명"],
              "inb": inb.isoformat() if inb else "", "pre": f["예약여부"]}
        # 같은 컬러가 두 번 발매되면(재발매) 나중 날짜가 앞으로의 일정이다
        if k not in out or it["d"] > out[k]["d"]:
            out[k] = it
    if len(out) < MIN_ROWS:
        raise RuntimeError(f"[발매 요청] 읽은 줄 {len(out)} < {MIN_ROWS} — 반쯤 읽은 것으로 보고 멈춘다")
    return out


def week_of(items: dict[str, dict], mon: _dt.date) -> dict[str, dict]:
    a, b = mon.isoformat(), (mon + _dt.timedelta(days=6)).isoformat()
    return {k: x for k, x in items.items() if a <= x["d"] <= b}


def colors(keys: list[str], style: str) -> str:
    return ", ".join(k[len(style):].lstrip("-") if k.startswith(style) else k for k in keys if k != style)


def _labels(names: list[str]) -> str:
    """제품명 앞 [헬리녹스 컬래버]·[시티 레저] 같은 묶음 → '[시티 레저] 2sku 포함'(수기 공유 때 쓰던 표기)."""
    c = collections.Counter(m[0] for n in names if (m := re.match(r"\[[^\]]+\]", n)))
    return ", ".join(f"{k} {v}sku" for k, v in c.most_common()) + " 포함" if c else ""


def head_text(wk: dict[str, dict], mon: _dt.date, tag: str = "", day: bool = False) -> str:
    sun = mon + _dt.timedelta(days=6)
    slot = collections.defaultdict(collections.Counter)
    for x in wk.values():
        slot[(x["d"], x["t"])][x["g"]] += 1
    lines = []
    for (d, t), c in sorted(slot.items(), key=lambda z: (z[0][0], z[0][1] or "99")):
        g = ", ".join(f"{k} {c[k]}" for k in sorted(c, key=lambda k: GROUPS.index(k) if k in GROUPS else 99))
        lb = _labels([x["n"] for x in wk.values() if (x["d"], x["t"]) == (d, t)])
        lines.append(f":spiral_calendar_pad: *{md(d)} {t or '시간 미정'} / {sum(c.values())}sku*  ({g})" + (f"\n        {lb}" if lb else ""))
    if day:
        return (f"{tag}안녕하세요! *금일 발매 예정 리스트* 공유드립니다.\n" + "\n".join(lines)
                + f"\n\n상품별 목록은 스레드에 있어요.\n<{SHEET_URL}|발매 예정 리스트 열기>")
    off = [g for g in ("맨즈", "우먼즈") if not any(x["g"] == g for x in wk.values())]
    if off:                                      # 수기 땐 '차주 맨 발매 한 주 쉬어갑니다' 로 따로 알렸다(12/24)
        lines.append(f"{', '.join(off)} 발매는 한 주 쉬어가요.")
    return (f"{tag}안녕하세요! *차주 발매 예정 리스트* 공유드립니다. ({mon.month}/{mon.day}~{sun.month}/{sun.day})\n" + "\n".join(lines)
            + "\n\n상품별 목록은 스레드에 있어요. 일정이 다르면 *작업의뢰 발매1* 날짜를 수정해 주세요."
            + "\n수정된 일정은 시트에 자동 반영되고, 이 스레드에 댓글로 알려드려요."
            + f"\n<{SHEET_URL}|발매 예정 리스트 열기>")


def tables(wk: dict[str, dict]) -> list[tuple[str, list[list[str]]]]:
    """제품 구분별 (제목, 표) — 품번 한 줄에 컬러를 모은다. 슬랙 표 한 개 100행 한도라 90줄씩 자른다."""
    by = collections.defaultdict(lambda: collections.defaultdict(list))
    for k, x in wk.items():
        by[x["g"]][(x["d"], x["t"], x["s"], x["n"])].append(k)
    out = []
    for g in sorted(by, key=lambda k: GROUPS.index(k) if k in GROUPS else 99):
        rows = []
        for (d, t, s, n), ks in sorted(by[g].items()):
            inb = max(wk[k]["inb"] for k in ks)
            pre = next((wk[k]["pre"] for k in ks if wk[k]["pre"]), "")
            rows.append([f"{md(d)} {t}".strip(), s, n or "-", colors(sorted(ks), s) or "-", str(len(ks)), md(inb) if inb else "-", pre or "-"])
        cnt = sum(len(v) for v in by[g].values())
        for i in range(0, len(rows), 90):
            out.append((f"*{g}* {len(rows)}품번 / {cnt}sku" + (f" ({i // 90 + 1})" if len(rows) > 90 else ""),
                        [["발매", "품번", "제품명", "컬러", "SKU", "입고 예정", "예약"]] + rows[i:i + 90]))
    return out


def table_block(rows: list[list[str]]) -> dict:
    return {"type": "table", "column_settings": [{"is_wrapped": True}] * len(rows[0]),
            "rows": [[{"type": "raw_text", "text": c or "-"} for c in r] for r in rows]}


def diff_week(old: dict[str, dict], items: dict[str, dict], mon: _dt.date) -> tuple[list[str], dict[str, dict]]:
    """올린 목록(old) vs 지금 → (댓글 줄, 새 상태). 같은 품번의 같은 변경은 한 줄로 묶는다. 순수 함수(시험용)."""
    now = week_of(items, mon)
    ev = collections.defaultdict(list)
    for k, a in old.items():
        b = items.get(k)
        if b is None:
            ev[(a["s"], a["n"], f"{md(a['d'])} 발매에서 빠졌어요")].append(k)
        elif b["d"] != a["d"]:
            ev[(a["s"], a["n"], f"{md(a['d'])} → *{md(b['d'])}*")].append(k)
        elif a["t"] and b["t"] and a["t"] != b["t"]:
            ev[(a["s"], a["n"], f"{md(a['d'])} {a['t']} → *{b['t']}*")].append(k)
    for k, b in now.items():
        if k not in old:
            ev[(b["s"], b["n"], f"*{md(b['d'])}* 발매로 추가됐어요")].append(k)
    lines = []
    for (s, n, w), ks in sorted(ev.items()):
        c = colors(sorted(ks), s)
        lines.append(f":small_orange_diamond: {s} {n[:30]}{f' [{c}]' if c else ''}: {w}")
    return lines, now


def _send(text: str, to: str, thread: str | None = None, blocks: list | None = None) -> tuple[str, str]:
    """MDP 봇 발송 → (채널, ts). DM 스레드는 응답의 D… 채널로 이어야 해서 ts 만 주는 persona.send_slack 을 못 쓴다."""
    from slack_sdk import WebClient
    kw = {"channel": to, "text": text, "unfurl_links": False}
    if thread:
        kw["thread_ts"] = thread
    if blocks:
        kw["blocks"] = blocks
    r = WebClient(token=os.environ["SLACK_MDP_BOT_TOKEN"]).chat_postMessage(**kw)
    return r["channel"], r["ts"]


def _post(wk: dict[str, dict], mon: _dt.date, to: str, tag: str = "", day: bool = False) -> tuple[str, str]:
    return _send(head_text(wk, mon, tag, day), to)


def _post_tables(wk: dict[str, dict], ch: str, ts: str) -> None:
    for title, rows in tables(wk):
        _send(title, ch, ts, [{"type": "section", "text": {"type": "mrkdwn", "text": title}}, table_block(rows)])


def day_items(items: dict[str, dict], day: _dt.date) -> dict[str, dict]:
    return {k: x for k, x in items.items() if x["d"] == day.isoformat()}


def due_week(now: _dt.datetime) -> _dt.date | None:
    """지금 올릴 차례면 다음 주 월요일. 목 09시 ~ 일요일 20시, 발송은 08~20시."""
    if not 8 <= now.hour < 20:
        return None
    if now.weekday() < POST_WEEKDAY or (now.weekday() == POST_WEEKDAY and now.hour < POST_HOUR):
        return None
    return now.date() + _dt.timedelta(days=7 - now.weekday())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--preview", action="store_true")
    a = ap.parse_args()
    from soo.hero_ops import launch_plan
    now = launch_plan._kst_now()
    sheets = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))["sheets"]
    items = read_items(sheets)
    nxt = now.date() + _dt.timedelta(days=7 - now.weekday())
    if not a.apply:
        wk = week_of(items, nxt)
        print(head_text(wk, nxt))
        for t, rows in tables(wk):
            print(t, *rows, sep="\n  ")
        nd = min((x["d"] for x in items.values() if x["d"] >= now.date().isoformat()), default=None)
        if nd:
            print("\n--- 가장 가까운 발매일의 금일 글\n" + head_text(day_items(items, _dt.date.fromisoformat(nd)), nxt, day=True))
        if a.preview and wk:
            ch, ts = _post(wk, nxt, PREVIEW_TO, "[미리보기] ")
            _post_tables(wk, ch, ts)
            print("[week] 미리보기 발송", ch, ts)
        return
    if not os.environ.get("SLACK_MDP_BOT_TOKEN", "").strip():
        raise RuntimeError("SLACK_MDP_BOT_TOKEN 없음 — 차주 발매 리스트를 보낼 수 없다")
    rows = launch_plan._ensure(sheets, LEDGER, LEDGER_HEADER)
    stamp = now.strftime("%Y-%m-%d %H:%M")

    def save(i: int, row: list) -> None:
        sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{LEDGER}'!A{i + 2}", valueInputOption="RAW",
                                              body={"values": [row]}).execute()

    # ② 올린 주의 변경 댓글
    for i, r in enumerate(rows):
        r = (r + [""] * len(LEDGER_HEADER))[:len(LEDGER_HEADER)]
        if not r[1]:
            continue
        mon = _dt.date.fromisoformat(r[1])
        if r[0].startswith("day|") or r[2] != TARGET or now.date() > mon + _dt.timedelta(days=6) or not 8 <= now.hour < 20:
            continue
        old = json.loads(r[5])
        lines, cur = diff_week(old, items, mon)
        if len(lines) > max(30, len(old) // 2):
            raise RuntimeError(f"{r[1]} 주 변경 {len(lines)}건 — 시트를 반쯤 읽은 것으로 보고 댓글을 달지 않는다")
        ch, ts = r[3].split("|")
        if lines:
            _send(":bell: 발매 일정이 바뀌었어요!\n" + "\n".join(lines), ch, ts)
            print(f"[week] {r[1]} 주 변경 {len(lines)}건 댓글")
        if cur != old:                       # 댓글이 나간 뒤에만 상태를 넘긴다
            save(i, r[:5] + [json.dumps(cur, ensure_ascii=False, separators=(",", ":")), stamp])
    # ⓪ 금일 발매
    td = now.date()
    dkey, today = f"day|{td}|{TARGET}", day_items(items, td)
    if today and now.hour in DAY_HOURS and not any(r and r[0] == dkey for r in rows):
        ch, ts = _post(today, td, TARGET, day=True)
        row = [dkey, td.isoformat(), TARGET, f"{ch}|{ts}", stamp, "", stamp]
        save(len(rows), row)
        rows.append(row)
        _post_tables(today, ch, ts)
        print(f"[week] 금일 {td} {len(today)}sku 발송")
    # ① 새 주 올리기
    mon = due_week(now)
    key = f"{mon}|{TARGET}"
    if not mon or any(r and r[0] == key for r in rows):
        print("[week] 올릴 차례 아님" if not mon else f"[week] {mon} 주는 이미 올림")
        return
    wk = week_of(items, mon)
    if not wk:
        print(f"[week] {mon} 주 발매 없음 — 올리지 않는다")
        return
    ch, ts = _post(wk, mon, TARGET)
    # 본문이 나간 즉시 원장 — 표 발송이 실패해도 본문을 두 번 올리지 않는다
    save(len(rows), [key, mon.isoformat(), TARGET, f"{ch}|{ts}", stamp, json.dumps(wk, ensure_ascii=False, separators=(",", ":")), stamp])
    _post_tables(wk, ch, ts)
    print(f"[week] {mon} 주 {len(wk)}sku 발송")


if __name__ == "__main__":
    main()
