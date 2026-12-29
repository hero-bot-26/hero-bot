# -*- coding: utf-8 -*-
"""실적 직접 추출본 읽기 — 스프레드시트를 거치지 않는다(2026-12-29 사용자 지시).

GitHub 러너는 Databricks 에 직접 못 붙는다(워크스페이스 ingress 정책 403). 그래서 Databricks 잡이
쿼리 결과를 표마다 파일 하나(`<표이름>.json.gz`)로 비공개 Drive 폴더에 바로 내보내고, 여기서 그걸 읽는다.
  · 파일은 한 번에 통째로 교체된다 → '지우고 쓰는 도중'의 반쪽 데이터를 읽을 수 없다.
  · 파일 설명(description) = 기간 라벨. 내용과 같은 요청으로 바뀌므로 신선도 판정에 그대로 쓴다.
  · 행수를 파일 안에 적어 두고 읽을 때 대조한다.
★시트로 조용히 되돌아가지 않는다. 파일이 없거나 깨졌으면 예외 → 생성기가 직전값을 유지하고 경고한다.
"""
from __future__ import annotations

import gzip
import json
import time
from pathlib import Path

FOLDER_ID = "1QfbpMJYvBRJGKj9aGsTez8NEwjj9tc5j"      # [자동] 히어로 실적 직접추출 (DBX) — 비공개
SUFFIX = ".json.gz"
_ROOT = Path(__file__).resolve().parents[2]
_drive = None
_cache: dict[str, bytes] = {}      # 압축 원본만 들고 있는다(펼친 표를 다 쥐면 메모리 수백 MB)


def _retry(fn, n=4):
    for a in range(n):
        try:
            return fn()
        except Exception:
            if a == n - 1:
                raise
            time.sleep(5 * (a + 1))


def _svc():
    global _drive
    if _drive is None:
        from soo.auth import build_services, get_credentials
        _drive = build_services(get_credentials(_ROOT / "credentials.json", _ROOT / "token.json"))["drive"]
    return _drive


def index() -> dict[str, dict]:
    """{표이름: {id, label, modified}} — 내용을 받지 않고 라벨만 본다. 부를 때마다 새로 읽는다."""
    files = _retry(lambda: _svc().files().list(
        q=f"'{FOLDER_ID}' in parents and trashed=false", pageSize=200,
        fields="files(id,name,description,modifiedTime)").execute()).get("files", [])
    out = {}
    for f in files:
        if not f["name"].endswith(SUFFIX):
            continue
        name = f["name"][:-len(SUFFIX)]
        if name in out:
            raise RuntimeError(f"[직접추출] 같은 이름 파일이 둘이다: {name}")
        out[name] = {"id": f["id"], "label": f.get("description") or "", "modified": f["modifiedTime"]}
    return out


def table(name: str) -> dict:
    """{label, header, rows}. 같은 프로세스 안에서는 한 번만 받는다(표끼리 기준일이 섞이지 않게)."""
    first = name not in _cache
    if first:
        meta = index().get(name)
        if not meta:
            raise RuntimeError(f"[직접추출] '{name}' 파일이 없다")
        raw = _retry(lambda: _svc().files().get_media(fileId=meta["id"]).execute())
    else:
        raw = _cache[name]
    obj = json.loads(gzip.decompress(raw))
    if "rows" not in obj:
        raise RuntimeError(f"[직접추출] '{name}' 은 아직 한 번도 적재되지 않았다")
    if len(obj["rows"]) != obj["row_count"]:
        raise RuntimeError(f"[직접추출] '{name}' 행수 {len(obj['rows'])} ≠ 기록 {obj['row_count']}")
    if first:
        print(f"[직접추출] {name} · {obj['row_count']:,}행 · {obj['label']} · {obj['loaded_at']} 적재")
        _cache[name] = raw
    return obj


def _like_sheet(row: list) -> list:
    """시트 API 가 주던 모양 그대로 — 정수로 떨어지는 실수는 int, 행 끝 빈칸은 잘라 낸다.
    ★생성기엔 숫자를 문자열로 바꿔 '.0' 을 10배로 읽는 자리가 있다. 1000.0 을 그대로 넘기면 안 된다."""
    out = [int(v) if isinstance(v, float) and v.is_integer() else v for v in row]
    while out and out[-1] in ("", None):
        out.pop()
    return out


def values(name: str) -> list[list]:
    """시트 읽기와 같은 모양 — [헤더, 행, 행, …]."""
    t = table(name)
    rows = t["rows"]
    for i, r in enumerate(rows):
        rows[i] = _like_sheet(r)
    return [t["header"]] + rows
