"""차주·금일 발매 예정 리스트 — 매주 목요일/발매 당일 슬랙 스레드 + 그 뒤 바뀐 일정은 차주 스레드에 댓글 (2026-12-29).

왜 있나 (양도원님 12/23 문의 · 사용자 12/29 지시)
  콘텐츠가 매주 [발매 요청] 탭을 캡처해 '차주 발매 예정 리스트' 스레드를 만들고, 유관부서가 거기서 일정 변경을 확인했다.
  올린 뒤에도 일정이 계속 바뀌어 그 대응까지 전부 수기였다 → 올리기와 '변경 댓글' 둘 다 봇이 한다.

흐름 (매시 CI, launch_raw_sync **뒤** — 그 스텝이 발매1 날짜 변경을 [발매 요청] 요청 일자에 먼저 반영한다)
  ⓪ 발매가 있는 날 09시 이후 첫 실행(16시까지): 그날 발매분을 같은 모양으로 올린다(원장 키 day|날짜|받는 곳).
  ① 목요일 09시(KST) 이후 첫 실행: 다음 주(월~일) 발매분을 본문(날짜·시간별 SKU 수 + 상품 표)으로 올린다(캡처 대신 표, 사용자 12/29).
     목요일 실행이 빠지면 그 주 일요일까지 다음 실행이 대신한다. 원장(주차×받는 곳)으로 한 번만.
  ② 08~20시: 올린 주가 끝날 때까지 올릴 때의 목록과 지금 [발매 요청] 을 비교해 날짜·시간 변경, 빠짐, 추가를 댓글로 단다.
     댓글은 채널에도 보이게(reply_broadcast) 올리고 본문 표를 지금 값으로 고친다. 오늘 발매에 걸린 변경은 금일 글에만 단다(두 번 울리지 않게).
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
                + f"\n\n일정이 바뀌면 이 글의 표를 고치고 댓글로 알려드려요.\n<{SHEET_URL}|발매 예정 리스트 열기>")
    off = [g for g in ("맨즈", "우먼즈") if not any(x["g"] == g for x in wk.values())]
    if off:                                      # 수기 땐 '차주 맨 발매 한 주 쉬어갑니다' 로 따로 알렸다(12/24)
        lines.append(f"{', '.join(off)} 발매는 한 주 쉬어가요.")
    return (f"{tag}안녕하세요! *차주 발매 예정 리스트* 공유드립니다. ({mon.month}/{mon.day}~{sun.month}/{sun.day})\n" + "\n".join(lines)
            + "\n\n일정이 다르면 *작업의뢰 발매1* 날짜를 수정해 주세요."
            + "\n수정된 일정은 시트와 이 글의 표에 자동 반영되고, 댓글로 알려드려요."
            + f"\n<{SHEET_URL}|발매 예정 리스트 열기>")


def tables(wk: dict[str, dict]) -> list[list[list[str]]]:
    """상품 표 — 품번 한 줄에 컬러를 모은다. 슬랙 표 한 개 = 100행·글자 1만 자 한도라 넘치면 나눈다(둘째부터 댓글)."""
    by = collections.defaultdict(list)
    for k, x in wk.items():
        by[(GROUPS.index(x["g"]) if x["g"] in GROUPS else 99, x["g"], x["d"], x["t"], x["s"], x["n"])].append(k)
    hdr = ["구분", "발매", "품번", "제품명", "컬러", "SKU", "입고 예정", "예약"]
    out, size = [], 0
    for (_, g, d, t, s, n), ks in sorted(by.items()):
        inb = max(wk[k]["inb"] for k in ks)
        pre = next((wk[k]["pre"] for k in ks if wk[k]["pre"]), "")
        row = [g, f"{md(d)} {t}".strip(), s, n or "-", colors(sorted(ks), s) or "-", str(len(ks)), md(inb) if inb else "-", pre or "-"]
        w = sum(map(len, row))
        if not out or len(out[-1]) >= 95 or size + w > 9000:
            out.append([hdr])
            size = 0
        out[-1].append(row)
        size += w
    return out


def table_block(rows: list[list[str]]) -> dict:
    return {"type": "table", "column_settings": [{"is_wrapped": True}] * len(rows[0]),
            "rows": [[{"type": "raw_text", "text": c or "-"} for c in r] for r in rows]}


def diff_list(old: dict[str, dict], items: dict[str, dict], now: dict[str, dict], skip: str = "") -> list[str]:
    """올린 목록(old) vs 지금(now = 같은 기간의 현재 목록) → 댓글 줄. 같은 품번의 같은 변경은 한 줄로 묶는다. 순수 함수(시험용).
    skip = 금일 글이 맡은 날짜 — 그 날에서 빠지거나 그 날로 들어온 변경은 여기서 적지 않는다."""
    ev = collections.defaultdict(list)
    for k, a in old.items():
        b = items.get(k)
        if skip and skip in (a["d"], (b or a)["d"]):
            continue
        if b is None:
            ev[(a["s"], a["n"], f"{md(a['d'])} 발매에서 빠졌어요")].append(k)
        elif b["d"] != a["d"]:
            ev[(a["s"], a["n"], f"{md(a['d'])} → *{md(b['d'])}*")].append(k)
        elif a["t"] and b["t"] and a["t"] != b["t"]:
            ev[(a["s"], a["n"], f"{md(a['d'])} {a['t']} → *{b['t']}*")].append(k)
    for k, b in now.items():
        if k not in old and b["d"] != skip:
            ev[(b["s"], b["n"], f"*{md(b['d'])}* 발매로 추가됐어요")].append(k)
    lines = []
    for (s, n, w), ks in sorted(ev.items()):
        c = colors(sorted(ks), s)
        lines.append(f":small_orange_diamond: {s} {n[:30]}{f' [{c}]' if c else ''}: {w}")
    return lines


def _client():
    from slack_sdk import WebClient
    return WebClient(token=os.environ["SLACK_MDP_BOT_TOKEN"])


def _blocks(text: str, table: list[list[str]] | None) -> list[dict]:
    b = [{"type": "section", "text": {"type": "mrkdwn", "text": text[:2990]}}]
    return b + ([table_block(table)] if table else [])


def _post(wk: dict[str, dict], mon: _dt.date, to: str, tag: str = "", day: bool = False) -> tuple[str, str]:
    """본문(요약 + 표) 발송 → (채널, ts). DM 스레드는 응답의 D… 채널로 이어야 한다."""
    text = head_text(wk, mon, tag, day)
    r = _client().chat_postMessage(channel=to, text=text, blocks=_blocks(text, tables(wk)[0]), unfurl_links=False)
    return r["channel"], r["ts"]


def _post_rest(wk: dict[str, dict], ch: str, ts: str) -> None:
    """표가 한 개를 넘으면 나머지는 댓글로."""
    for t in tables(wk)[1:]:
        _client().chat_postMessage(channel=ch, thread_ts=ts, text="이어지는 목록", blocks=_blocks("이어지는 목록", t))


def _refresh(wk: dict[str, dict], mon: _dt.date, ch: str, ts: str, stamp: str, day: bool) -> None:
    """올린 글의 요약·표를 지금 값으로 고친다."""
    tb = tables(wk)
    text = f"_({stamp[5:]} 기준으로 수정)_\n" + (head_text(wk, mon, "", day) if wk else "예정됐던 발매가 모두 다른 날로 바뀌었어요.")
    _client().chat_update(channel=ch, ts=ts, text=text, blocks=_blocks(text, tb[0] if tb else None))


def _notify(lines: list[str], ch: str, ts: str) -> None:
    """변경 댓글 — 채널에도 보이게. 길면 나눠 단다(슬랙 섹션 3,000자)."""
    for i in range(0, len(lines), 20):
        _client().chat_postMessage(channel=ch, thread_ts=ts, reply_broadcast=(i == 0), unfurl_links=False,
                                   text=("발매 일정이 바뀌었어요!\n" if i == 0 else "") + "\n".join(lines[i:i + 20]))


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
        for t in tables(wk):
            print(*t, sep="\n  ")
        nd = min((x["d"] for x in items.values() if x["d"] >= now.date().isoformat()), default=None)
        if nd:
            print("\n--- 가장 가까운 발매일의 금일 글\n" + head_text(day_items(items, _dt.date.fromisoformat(nd)), nxt, day=True))
        if a.preview and wk:
            ch, ts = _post(wk, nxt, PREVIEW_TO, "[미리보기] ")
            _post_rest(wk, ch, ts)
            if nd:
                _post(day_items(items, _dt.date.fromisoformat(nd)), nxt, PREVIEW_TO, "[미리보기] ", day=True)
            print("[week] 미리보기 발송", ch, ts)
        return
    if not os.environ.get("SLACK_MDP_BOT_TOKEN", "").strip():
        raise RuntimeError("SLACK_MDP_BOT_TOKEN 없음 — 차주 발매 리스트를 보낼 수 없다")
    rows = launch_plan._ensure(sheets, LEDGER, LEDGER_HEADER)
    stamp = now.strftime("%Y-%m-%d %H:%M")

    def save(i: int, row: list) -> None:
        sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{LEDGER}'!A{i + 2}", valueInputOption="RAW",
                                              body={"values": [row]}).execute()

    # ② 올린 글의 변경 — 금일 글이 있으면 오늘 발매에 걸린 변경은 그쪽에만 단다
    td = now.date()
    dkey = f"day|{td}|{TARGET}"
    has_day = any(r and r[0] == dkey and len(r) > 5 and r[5] for r in rows)
    for i, r in enumerate(rows):
        r = (r + [""] * len(LEDGER_HEADER))[:len(LEDGER_HEADER)]
        if not r[1] or not r[5] or r[2] != TARGET or not 8 <= now.hour < 20:
            continue
        day, mon = r[0].startswith("day|"), _dt.date.fromisoformat(r[1])
        if mon != td if day else td > mon + _dt.timedelta(days=6):
            continue
        old, cur = json.loads(r[5]), day_items(items, mon) if day else week_of(items, mon)
        if cur == old:
            continue
        lines = diff_list(old, items, cur, td.isoformat() if has_day and not day else "")
        if len(lines) > max(30, len(old) // 2):
            raise RuntimeError(f"{r[0]} 변경 {len(lines)}건 — 시트를 반쯤 읽은 것으로 보고 댓글을 달지 않는다")
        ch, ts = r[3].split("|")
        if lines:
            _notify(lines, ch, ts)
            print(f"[week] {r[0]} 변경 {len(lines)}건 댓글")
        # 댓글이 나간 뒤 바로 상태를 넘긴다 — 본문 고치기가 실패해도 같은 댓글이 매시 반복되지 않게
        save(i, r[:5] + [json.dumps(cur, ensure_ascii=False, separators=(",", ":")), stamp])
        _refresh(cur, mon, ch, ts, stamp, day)
    # ⓪ 금일 발매
    today = day_items(items, td)
    if today and now.hour in DAY_HOURS and not any(r and r[0] == dkey for r in rows):
        ch, ts = _post(today, td, TARGET, day=True)
        row = [dkey, td.isoformat(), TARGET, f"{ch}|{ts}", stamp, json.dumps(today, ensure_ascii=False, separators=(",", ":")), stamp]
        save(len(rows), row)
        rows.append(row)
        _post_rest(today, ch, ts)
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
    _post_rest(wk, ch, ts)
    print(f"[week] {mon} 주 {len(wk)}sku 발송")


if __name__ == "__main__":
    main()
