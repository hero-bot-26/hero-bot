"""차주 발매 예정 리스트 — 매주 목요일 09시, 맨·우먼·홈 따로 슬랙 글 + 그 뒤 바뀐 일정은 그 글에 댓글 (2026-12-29).

왜 있나 (양도원님 12/23 문의 · 사용자 12/29 지시)
  콘텐츠가 매주 [발매 요청] 탭을 캡처해 '차주 발매 예정 리스트' 스레드를 만들고, 유관부서가 거기서 일정 변경을 확인했다.
  올린 뒤에도 일정이 계속 바뀌어 그 대응까지 전부 수기였다 → 올리기와 '변경 댓글' 둘 다 봇이 한다.

흐름 (매시 CI, launch_raw_sync **뒤** — 그 스텝이 발매1 날짜 변경을 [발매 요청] 요청 일자에 먼저 반영한다)
  ① 목요일 09시(KST) 이후 첫 실행: 다음 주(월~일) 발매분을 본문(날짜·시간별 SKU 수 + 상품 표)으로 올린다(캡처 대신 표, 사용자 12/29).
     제품 구분마다 글 하나(사용자 12/29). 맨·우먼은 발매가 없으면 '한 주 쉬어가요', 홈·키즈·그 밖은 있을 때만.
     올린 뒤 새로 생긴 구분(홈 등)은 그때 올린다. 당일 발매 글은 담당자가 직접 올린다(사용자 12/29 — 봇은 안 올림).
     목요일 실행이 빠지면 그 주 일요일까지 다음 실행이 대신한다. 원장(주차×받는 곳×구분)으로 한 번만.
  ② 08~20시: 올린 주가 끝날 때까지 올릴 때의 목록과 지금 [발매 요청] 을 비교해 날짜·시간 변경, 빠짐, 추가를 댓글로 단다.
     댓글은 채널에도 보이게(reply_broadcast) 올리고 본문 표를 지금 값으로 고친다.
     빈 요청 시간이 채워진 것은 변경으로 안 본다(콘텐츠가 매주 하는 정상 입력).
원천 = 이관본 [발매 요청] 탭(COPY_ID). 열은 4행 라벨로 찾는다.
★TARGET = 지금은 수영님 DM(12/30~, 채널은 확인 뒤). 원장 키에 받는 곳이 들어 있어 DM 시험 기록이 실발송을 막지 않는다.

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
CHANNEL = "C02C9F430EP"          # #pb제품발매-및-관리 — 확인받은 뒤 사용자가 켜라고 하면 TARGET = CHANNEL (봇 초대 완료 12/30)
TARGET = PREVIEW_TO              # 사용자 2026-12-30 "일단 나한테만 계속 보내" — 원장 키에 받는 곳이 들어 있어 DM 기록이 채널 발송을 막지 않는다
POST_WEEKDAY, POST_HOUR = 3, 9   # 목요일 09시 — #pb제품발매-및-관리 12월 수기 공유 7건 중 5건이 목 09시
POST_LIVE = True                  # False = 어디에도 안 보냄
LEDGER = "_OPS_LAUNCH_WEEK"
LEDGER_HEADER = ["key", "week", "target", "channel_ts", "posted_at", "state", "updated_at"]
GROUPS = ["맨즈", "우먼즈", "홈", "키즈"]        # 글 올리는 순서 — 목록에 없는 구분(스페셜 등)도 뒤에 따로 올린다(조용히 빠지지 않게)
ALWAYS = ("맨즈", "우먼즈")                    # 발매가 없어도 '쉬어가요' 글을 올리는 구분(수기 관행 12/24)
SHORT = {"맨즈": "맨", "우먼즈": "우먼"}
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


def groups_of(wk: dict[str, dict]) -> list[str]:
    """이번에 글을 올릴 구분 — 맨·우먼은 항상, 나머지는 발매가 있을 때만."""
    have = {x["g"] for x in wk.values()}
    return [g for g in GROUPS if g in have or g in ALWAYS] + sorted(have - set(GROUPS))


def of_group(wk: dict[str, dict], g: str) -> dict[str, dict]:
    return {k: x for k, x in wk.items() if x["g"] == g}


def head_text(wk: dict[str, dict], mon: _dt.date, g: str, tag: str = "") -> str:
    """wk = 그 구분의 목록."""
    sun = mon + _dt.timedelta(days=6)
    nm, span = SHORT.get(g, g), f"({mon.month}/{mon.day}~{sun.month}/{sun.day})"
    link = f"<{SHEET_URL}|발매 예정 리스트 열기>"
    if not wk:
        return f"{tag}안녕하세요! *차주 {nm} 발매*는 한 주 쉬어가요. {span}\n일정이 새로 잡히면 이 글에 댓글로 알려드려요.\n{link}"
    slot = collections.Counter((x["d"], x["t"]) for x in wk.values())
    lines = []
    for (d, t), n in sorted(slot.items(), key=lambda z: (z[0][0], z[0][1] or "99")):
        lb = _labels([x["n"] for x in wk.values() if (x["d"], x["t"]) == (d, t)])
        lines.append(f":spiral_calendar_pad: *{md(d)} {t or '시간 미정'} / {n}sku*" + (f"  ({lb})" if lb else ""))
    return (f"{tag}안녕하세요! *차주 {nm} 발매 예정 리스트* 공유드립니다. {span}\n" + "\n".join(lines)
            + "\n\n일정이 다르면 *작업의뢰 발매1* 날짜를 수정해 주세요."
            + "\n수정된 일정은 시트와 이 글의 표에 자동 반영되고, 댓글로 알려드려요."
            + f"\n{link}")


def tables(wk: dict[str, dict]) -> list[list[list[str]]]:
    """상품 표 — 품번 한 줄에 컬러를 모은다. 슬랙 표 한 개 = 100행·글자 1만 자 한도라 넘치면 나눈다(둘째부터 댓글)."""
    by = collections.defaultdict(list)
    for k, x in wk.items():
        by[(x["d"], x["t"], x["s"], x["n"])].append(k)
    hdr = ["발매", "품번", "제품명", "컬러", "SKU", "입고 예정", "예약"]
    out, size = [], 0
    for (d, t, s, n), ks in sorted(by.items()):
        inb = max(wk[k]["inb"] for k in ks)
        pre = next((wk[k]["pre"] for k in ks if wk[k]["pre"]), "")
        row = [f"{md(d)} {t}".strip(), s, n or "-", colors(sorted(ks), s) or "-", str(len(ks)), md(inb) if inb else "-", pre or "-"]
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


def diff_list(old: dict[str, dict], items: dict[str, dict], now: dict[str, dict]) -> list[str]:
    """올린 목록(old) vs 지금(now = 같은 기간의 현재 목록) → 댓글 줄. 같은 품번의 같은 변경은 한 줄로 묶는다. 순수 함수(시험용)."""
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
    return lines


def _client():
    from slack_sdk import WebClient
    return WebClient(token=os.environ["SLACK_MDP_BOT_TOKEN"])


def _blocks(text: str, table: list[list[str]] | None) -> list[dict]:
    b = [{"type": "section", "text": {"type": "mrkdwn", "text": text[:2990]}}]
    return b + ([table_block(table)] if table else [])


def _post(wk: dict[str, dict], mon: _dt.date, g: str, to: str, tag: str = "") -> tuple[str, str]:
    """본문(요약 + 표) 발송 → (채널, ts). DM 스레드는 응답의 D… 채널로 이어야 한다."""
    text = head_text(wk, mon, g, tag)
    r = _client().chat_postMessage(channel=to, text=text, blocks=_blocks(text, next(iter(tables(wk)), None)), unfurl_links=False)
    return r["channel"], r["ts"]


def _post_rest(wk: dict[str, dict], ch: str, ts: str) -> None:
    """표가 한 개를 넘으면 나머지는 댓글로."""
    for t in tables(wk)[1:]:
        _client().chat_postMessage(channel=ch, thread_ts=ts, text="이어지는 목록", blocks=_blocks("이어지는 목록", t))


def _refresh(wk: dict[str, dict], mon: _dt.date, g: str, ch: str, ts: str, stamp: str) -> None:
    """올린 글의 요약·표를 지금 값으로 고친다."""
    text = f"_({stamp[5:]} 기준으로 수정)_\n" + head_text(wk, mon, g)
    _client().chat_update(channel=ch, ts=ts, text=text, blocks=_blocks(text, next(iter(tables(wk)), None)))


def _notify(lines: list[str], ch: str, ts: str) -> None:
    """변경 댓글 — 채널에도 보이게. 길면 나눠 단다(슬랙 섹션 3,000자)."""
    for i in range(0, len(lines), 20):
        _client().chat_postMessage(channel=ch, thread_ts=ts, reply_broadcast=(i == 0), unfurl_links=False,
                                   text=("발매 일정이 바뀌었어요!\n" if i == 0 else "") + "\n".join(lines[i:i + 20]))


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
    if a.apply and not POST_LIVE:
        print("[week] 발송 보류 중(POST_LIVE=False)")
        return
    from soo.hero_ops import launch_plan
    now = launch_plan._kst_now()
    sheets = build_services(get_credentials(HERO / "credentials.json", HERO / "token.json"))["sheets"]
    items = read_items(sheets)
    nxt = now.date() + _dt.timedelta(days=7 - now.weekday())
    if not a.apply:
        wk = week_of(items, nxt)
        for g in groups_of(wk):
            w = of_group(wk, g)
            print(head_text(w, nxt, g))
            for t in tables(w):
                print(*t, sep="\n  ")
            if a.preview:
                ch, ts = _post(w, nxt, g, PREVIEW_TO, "[미리보기] ")
                _post_rest(w, ch, ts)
                print("[week] 미리보기 발송", g, ch, ts)
        return
    if not os.environ.get("SLACK_MDP_BOT_TOKEN", "").strip():
        raise RuntimeError("SLACK_MDP_BOT_TOKEN 없음 — 차주 발매 리스트를 보낼 수 없다")
    rows = launch_plan._ensure(sheets, LEDGER, LEDGER_HEADER)
    stamp = now.strftime("%Y-%m-%d %H:%M")

    def save(i: int, row: list) -> None:
        sheets.spreadsheets().values().update(spreadsheetId=APP_SHEET_ID, range=f"'{LEDGER}'!A{i + 2}", valueInputOption="RAW",
                                              body={"values": [row]}).execute()

    # ② 올린 글의 변경 — 원장 키 = 월요일|받는 곳|구분 (옛 'day|…' 줄은 건너뛴다)
    td = now.date()
    for i, r in enumerate(rows):
        r = (r + [""] * len(LEDGER_HEADER))[:len(LEDGER_HEADER)]
        kp = r[0].split("|")
        if len(kp) != 3 or kp[0] == "day" or not r[5] or r[2] != TARGET or not 8 <= now.hour < 20:
            continue
        mon, g = _dt.date.fromisoformat(r[1]), kp[2]
        if td > mon + _dt.timedelta(days=6):
            continue
        old, cur = json.loads(r[5]), of_group(week_of(items, mon), g)
        if cur == old:
            continue
        lines = diff_list(old, items, cur)
        if len(lines) > max(30, len(old) // 2):
            raise RuntimeError(f"{r[0]} 변경 {len(lines)}건 — 시트를 반쯤 읽은 것으로 보고 댓글을 달지 않는다")
        ch, ts = r[3].split("|")
        if lines:
            _notify(lines, ch, ts)
            print(f"[week] {r[0]} 변경 {len(lines)}건 댓글")
        # 댓글이 나간 뒤 바로 상태를 넘긴다 — 본문 고치기가 실패해도 같은 댓글이 매시 반복되지 않게
        save(i, r[:5] + [json.dumps(cur, ensure_ascii=False, separators=(",", ":")), stamp])
        _refresh(cur, mon, g, ch, ts, stamp)
    # ① 새 글 — 다음 주(목 09시부터) + 이미 올린 이번 주에 나중에 생긴 구분(홈 등)
    done = {r[0] for r in rows if r}
    this = td - _dt.timedelta(days=now.weekday())
    mons = [due_week(now)] + ([this] if 8 <= now.hour < 20 and any(k.startswith(f"{this}|{TARGET}|") for k in done) else [])
    if not any(mons):
        print("[week] 올릴 차례 아님")
    for mon in filter(None, mons):
        wk = week_of(items, mon)
        for g in groups_of(wk):
            key = f"{mon}|{TARGET}|{g}"
            if key in done:
                continue
            w = of_group(wk, g)
            ch, ts = _post(w, mon, g, TARGET)
            # 본문이 나간 즉시 원장 — 나머지 표 발송이 실패해도 본문을 두 번 올리지 않는다
            row = [key, mon.isoformat(), TARGET, f"{ch}|{ts}", stamp, json.dumps(w, ensure_ascii=False, separators=(",", ":")), stamp]
            save(len(rows), row)
            rows.append(row)
            _post_rest(w, ch, ts)
            print(f"[week] {mon} 주 {g} {len(w)}sku 발송")


if __name__ == "__main__":
    main()
