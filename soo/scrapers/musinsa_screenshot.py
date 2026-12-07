"""무신사 랭킹 페이지 스크린샷.

Playwright(Chromium)로 https://www.musinsa.com/main/musinsa/ranking 페이지를
헤드리스로 띄워서 PNG 캡처. rank ≤ threshold 진입 검출 시에만 호출.

crop_to_rank가 지정되면 해당 순위까지만 보이도록 하단을 잘라서 반환 —
페이지 내 product 카드의 boundingBox를 측정해서 (rank N)번째 카드 bottom Y로 clip.
"""

from __future__ import annotations

from playwright.sync_api import sync_playwright


_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
)

_RANKING_URL_TEMPLATE = (
    "https://www.musinsa.com/main/musinsa/ranking"
    "?storeCode=musinsa&sectionId={section_id}&categoryCode=000&gf={gf}&ageBand=AGE_BAND_ALL"
    # skip_bf=Y: 무진장(블랙프라이데이) 행사 기간엔 랭킹 URL이 mujinjangIndex 인트로
    # 스플래쉬로 리다이렉트되어 랭킹 대신 행사 배너가 캡처됨. 이 파라미터는 무신사가
    # 스플래쉬 '닫기'에 쓰는 자체 우회 플래그라 행사 종료 후엔 무해하게 무시됨 (2026-06-18).
    "&skip_bf=Y"
)

# 혹시 skip_bf가 안 먹혀 스플래쉬가 그래도 뜨면, 무신사 자체 닫기 버튼을 눌러 제거하는 방어막.
_DISMISS_SPLASH_JS = r"""
() => {
    const splash = document.querySelector('[class*="mujinjangIndex-page__Container"]');
    if (!splash) return false;
    const close = document.querySelector('[class*="LocalAppBar__CloseButton"]');
    if (close) { close.click(); return true; }
    return false;
}
"""

# 무신사가 수시로 띄우는 안내 모달(radix dialog) 방어막 — 2026-08 "랭킹 아카이브 오픈"
# 튜토리얼 시트가 랭킹 상단을 통째로 덮어 1~6위가 안 보이는 캡처가 나갔다.
# 특정 모달 이름에 의존하지 않도록: ① 확인/닫기 버튼 클릭 → ② 남은 다이얼로그·전면
# 오버레이 강제 제거 → ③ radix가 걸어둔 스크롤 락 해제 (락이 남으면 lazy-load 스크롤과
# full_page 캡처가 같이 망가진다). 모달이 없으면 전부 no-op.
_DISMISS_MODAL_JS = r"""
() => {
    const done = [];
    const OK = ['확인', '닫기', '오늘 하루 보지 않기', '다시 보지 않기', '건너뛰기'];
    for (const dlg of document.querySelectorAll('[role="dialog"], [role="alertdialog"]')) {
        for (const btn of dlg.querySelectorAll('button, [role="button"]')) {
            const t = (btn.innerText || '').trim();
            if (OK.some(x => t === x || t.startsWith(x))) {
                btn.click();
                done.push('click:' + t);
                break;
            }
        }
    }
    return done;
}
"""

_PURGE_OVERLAY_JS = r"""
() => {
    const gone = [];
    for (const el of document.querySelectorAll('[role="dialog"], [role="alertdialog"]')) {
        const r = el.getBoundingClientRect();
        if (r.width > 200 && r.height > 100) {
            gone.push('dialog:' + (el.id || el.className || '?'));
            el.remove();
        }
    }
    // 전면 백드롭 — 뷰포트를 거의 다 덮는 fixed 요소 중 ① 높은 z-index 이거나 ② 반투명 딤
    // (배경 알파 0<a<1 · backdrop-filter). (GNB/플로팅 버튼은 높이 조건에 걸리지 않아 살아남는다.)
    // ②: 2026-12 'AI 랭킹 분석' 코치마크 딤막(검정 알파≈0.42, 뷰포트 크기)이 z<100 이라 ①만으로는
    // 안 걸려 캡처 전체가 회색으로 나갔다.
    const alphaOf = c => {
        const m = /rgba?\(([^)]+)\)/.exec(c || '');
        if (!m) return 0;
        const p = m[1].split(/[ ,\/]+/).filter(Boolean);
        return p.length >= 4 ? parseFloat(p[3]) : 1;
    };
    for (const el of Array.from(document.body.querySelectorAll('*'))) {
        if (!el.isConnected) continue;
        const cs = getComputedStyle(el);
        // 거대한 box-shadow 스포트라이트(대상 요소 주변을 그림자로 어둡게) — 그림자만 끈다
        if (/\b\d{4,}px/.test(cs.boxShadow || '')) {
            el.style.setProperty('box-shadow', 'none', 'important');
            gone.push('spotlight-shadow');
        }
        if (cs.position !== 'fixed') continue;
        const r = el.getBoundingClientRect();
        if (!(r.width >= window.innerWidth * 0.95 && r.height >= window.innerHeight * 0.95)) continue;
        const z = parseInt(cs.zIndex || '0', 10) || 0;
        const a = alphaOf(cs.backgroundColor);
        const dim = (a > 0 && a < 1) || (cs.backdropFilter && cs.backdropFilter !== 'none');
        if (z >= 100 || dim) {
            gone.push('overlay:z' + z + (dim ? ':dim' + a : ''));
            el.remove();
        }
    }
    // radix scroll lock 해제
    for (const node of [document.body, document.documentElement]) {
        node.style.overflow = '';
        node.style.paddingRight = '';
        node.style.pointerEvents = '';
        node.removeAttribute('data-scroll-locked');
    }
    return gone;
}
"""

# 화면 하단 고정 플로팅 바(성별 필터 전체/남성/여성 알약·공유·최근 본 상품 버튼)와 GNB 말풍선.
# position:fixed 라 full_page 캡처에서 뷰포트 하단 위치(y≈860)에 박혀 1~6위 가격·조회수를
# 가린다(2026-12 확인). 높이 0짜리 <aside> 래퍼라 _PURGE_OVERLAY_JS(95% 덮는 막만)에 안 걸림.
# "AI 랭킹 분석" 코치마크(파란 말풍선, role=dialog 200x90)는 무작위로 늦게 떠서 모달 제거 뒤에 나타남.
# 리렌더·지연 등장에도 살아남도록 요소 조작 대신 스타일 태그로 숨긴다.
# 코치마크는 말풍선만이 아니라 딤 배경막·스크롤 락까지 같이 건다(2026-12-04 CI 캡처: 상단 900px
# 회색 + 그 아래 공백). 그래서 코치마크 전체를 display:none 하고, 스크롤 락(react-remove-scroll 의
# body[data-scroll-locked]{overflow:hidden!important})을 더 강한 선택자로 되돌린다.
_HIDE_FLOATING_CSS = """
aside:has([class*="_fab"]), [class*="_fab"], [class*="_gnb__tooltip"] {
    visibility: hidden !important;
}
[class*="AiCommentaryCoachmark"], [class*="Coachmark__Overlay"], [class*="Coachmark__Dim"], [class*="Coachmark__Backdrop"] {
    display: none !important;
}
html body, html body[data-scroll-locked] {
    overflow: visible !important;
    overflow-y: visible !important;
    position: static !important;
    margin-right: 0 !important;
    padding-right: 0 !important;
}
"""

# lazy-load된 product 카드들이 모두 그려지도록 한 번 끝까지 스크롤 → 위로 → 이미지 onload 대기.
_TRIGGER_LAZY_LOAD_JS = r"""
async () => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    for (let y = 0; y <= 4000; y += 400) {
        window.scrollTo(0, y);
        await sleep(150);
    }
    window.scrollTo(0, 0);
    await sleep(400);
    await Promise.all(
        Array.from(document.images)
            .filter(img => !img.complete)
            .map(img => new Promise(r => {
                img.onload = img.onerror = () => r();
                setTimeout(r, 2500);
            }))
    );
}
"""

# rank N번째까지의 클립 height(px) 반환. 다음 행(N+1번째 카드)의 top Y 직전까지 자름 →
# N번째 카드 아래의 상품명·가격 텍스트가 자연스럽게 포함됨. N+1이 없으면 마지막 카드
# bottom + 여유 패딩(상품명 영역) 사용.
_FIND_RANK_BOTTOM_JS = r"""
(rankLimit) => {
    const seen = new Set();
    const cards = [];
    for (const a of document.querySelectorAll('a[href*="/products/"]')) {
        const href = a.href;
        if (seen.has(href)) continue;
        const r = a.getBoundingClientRect();
        if (r.width < 80 || r.height < 80) continue;
        seen.add(href);
        cards.push({ y: r.top + window.scrollY, height: r.height });
    }
    cards.sort((a, b) => a.y - b.y);
    if (cards.length < rankLimit) return null;
    if (cards.length > rankLimit) {
        return Math.ceil(cards[rankLimit].y - 4);
    }
    const last = cards[rankLimit - 1];
    return Math.ceil(last.y + last.height + 160);
}
"""


def _clear_late_overlays(page) -> list:
    """늦게 뜬 코치마크·딤막을 DOM 에서만 걷는다. 걷어낸 항목 목록 반환(없으면 빈 리스트).

    ★ 여기서는 버튼 클릭·Escape 를 하지 않는다(2026-12-07). 페이지가 다 그려진 뒤 숨겨 둔
    코치마크의 '닫기'를 누르면 랭킹 목록이 다시 불려 오다 실패해 무신사 에러 화면
    ("서비스 접속이 원활하지 않습니다")이 캡처됐다 — 12/4 15시~12/7 35장. 로그상 이 함수가
    '닫기'를 두 번 누른 캡처는 전부 에러, 한 번이면 전부 정상. 첫 로드 직후 모달 닫기는
    그대로 둔다(몇 달간 문제없던 경로).
    """
    gone: list = []
    try:
        gone += page.evaluate(_PURGE_OVERLAY_JS) or []
    except Exception:
        pass
    if gone:
        page.wait_for_timeout(400)
        print(f"[musinsa_screenshot] 늦게 뜬 오버레이 제거: {gone}")
    return gone


# 무신사가 랭킹 목록을 못 불러오면 본문 자리에 이 문구만 남긴 에러 화면을 그린다(헤더·푸터는 정상).
# 이걸 그대로 찍으면 슬랙에 빈 화면이 나가므로, 찍기 전에 확인하고 다시 불러온다.
_ERROR_PAGE_MARKERS = ("서비스 접속이 원활하지 않습니다",)
_IS_ERROR_PAGE_JS = r"""
(markers) => {
    const t = (document.body && document.body.innerText) || '';
    return markers.some(m => t.includes(m));
}
"""


class RankingErrorPage(RuntimeError):
    """재시도 후에도 무신사 에러 화면만 나올 때. 호출부는 캡처 실패로 처리(사진 없이 진행)."""


def _is_error_page(page) -> bool:
    try:
        return bool(page.evaluate(_IS_ERROR_PAGE_JS, list(_ERROR_PAGE_MARKERS)))
    except Exception:
        return False


def screenshot_ranking_full_page(
    section_id: int = 199,
    timeout_ms: int = 30000,
    viewport_width: int = 1280,
    crop_to_rank: int | None = 12,
    gf: str = "A",
    max_attempts: int = 3,
) -> bytes:
    """무신사 랭킹 페이지 PNG 바이트 반환.

    crop_to_rank: 해당 순위까지만 보이게 하단 자름. None/0이면 풀페이지.
                  카드를 N개 못 찾으면 풀페이지로 fallback.
    gf: "A"(전체) / "M"(남자) / "F"(여자). URL의 gf 파라미터로 들어감.
    max_attempts: 무신사 에러 화면이면 새 탭으로 다시 불러오는 횟수. 끝까지 에러면 RankingErrorPage.
    """
    url = _RANKING_URL_TEMPLATE.format(section_id=section_id, gf=gf)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                viewport={"width": viewport_width, "height": 900},
                user_agent=_USER_AGENT,
                locale="ko-KR",
            )
            last_err = ""
            for attempt in range(1, max_attempts + 1):
                page = context.new_page()
                try:
                    png = _capture_once(page, url, timeout_ms, viewport_width, crop_to_rank)
                finally:
                    page.close()
                if png is not None:
                    if attempt > 1:
                        print(f"[musinsa_screenshot] 에러 화면 재시도 {attempt}회차에 정상 캡처")
                    return png
                last_err = f"무신사 에러 화면({_ERROR_PAGE_MARKERS[0]}) — {attempt}/{max_attempts}회"
                print(f"[musinsa_screenshot] {last_err}")
                if attempt < max_attempts:
                    context.clear_cookies()
                    import time
                    time.sleep(3 * attempt)
            raise RankingErrorPage(last_err)
        finally:
            browser.close()


def _capture_once(page, url, timeout_ms, viewport_width, crop_to_rank):
    """한 번 불러와 찍는다. 찍기 직전 에러 화면이면 None."""
    page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
    # 동적 로드되는 상품 카드들이 그려질 시간 확보 (networkidle은 광고 등으로 안 끝날 때 있음)
    page.wait_for_timeout(2500)

    # 행사 스플래쉬가 (skip_bf 우회 실패로) 떠 있으면 닫고 랭킹 페이지 재안정화
    try:
        if page.evaluate(_DISMISS_SPLASH_JS):
            page.wait_for_timeout(2000)
    except Exception:
        pass

    # 안내 모달(랭킹 아카이브 튜토리얼 등) 닫기 → 남은 다이얼로그/백드롭 강제 제거
    try:
        if page.evaluate(_DISMISS_MODAL_JS):
            page.wait_for_timeout(800)
        page.evaluate(_PURGE_OVERLAY_JS)
    except Exception:
        pass

    # 하단 플로팅 바·말풍선 숨김 (카드 가림 방지)
    try:
        page.add_style_tag(content=_HIDE_FLOATING_CSS)
    except Exception:
        pass

    if not crop_to_rank or crop_to_rank <= 0:
        _clear_late_overlays(page)
        if _is_error_page(page):
            return None
        return page.screenshot(full_page=True, type="png")

    # lazy-load 카드 + 이미지 onload 안정화
    page.evaluate(_TRIGGER_LAZY_LOAD_JS)

    # 코치마크는 무작위로 늦게(lazy-load 스크롤 도중에도) 뜬다 → 찍기 직전에 한 번 더 걷는다.
    # 걷힌 게 있으면 스크롤 락 동안 안 그려진 카드가 있으니 lazy-load 를 다시 돈다.
    if _clear_late_overlays(page):
        page.evaluate(_TRIGGER_LAZY_LOAD_JS)
        _clear_late_overlays(page)

    if _is_error_page(page):
        return None

    clip_height = page.evaluate(_FIND_RANK_BOTTOM_JS, int(crop_to_rank))
    if not clip_height:
        return page.screenshot(full_page=True, type="png")

    return page.screenshot(
        full_page=True,
        clip={"x": 0, "y": 0, "width": viewport_width, "height": int(clip_height)},
        type="png",
    )
