import json
import hashlib
from dataclasses import dataclass, field

import scrapy
from harvest.core import utility

_PAGE_STATE_KEY = "page_state"


@dataclass
class _PageState:
    """페이지 규칙 URL 하나의 순차 요청(연쇄) 진행 상태."""
    url_template: str
    index: int = 0
    empty_streak: int = 0
    seen_signatures: set = field(default_factory=set)


def _has_data(rows) -> bool:
    """값이 하나라도 있는 행이 있으면 True. dict가 아닌 행(detail 파라미터 등)은 None·빈 문자열만 빈 값."""
    # json/xml에서 items 지정이 없으면 결과가 dict 하나일 수 있다
    if isinstance(rows, dict):
        rows = [rows]
    return any(
        utility.count_field_fill([row])[2] if isinstance(row, dict) else row not in (None, "")
        for row in rows or []
    )


class BaseExtractorSpider(scrapy.Spider):
    """request_info 검증(__init__)과 기본 URL 예약 루프(start_requests)를 공통 제공하는 베이스.

    parse()로 콜백하는 스파이더(spihtml/spijson/spixml)는 이 클래스를 그대로 상속해
    __init__/start_requests를 재사용한다. 콜백 대상이 다르거나(spidetail) 로그인
    게이트/브라우저 세션이 필요한(spirenderer) 스파이더는 start_requests를 오버라이드한다.
    name 속성이 없어 Scrapy SpiderLoader가 실행 대상 스파이더로 인식하지 않는다.
    """

    def __init__(self, request_info=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # main.py에서 전달받은 수집 목록 리스트 (딕셔너리 리스트 형태)
        if request_info is None:
            self.request_info = {}
            self.logger.error("❌ 수집 목록 리스트가 main.py로부터 전달되지 않았습니다.")
        else:
            self.request_info = request_info

    def start_requests(self):
        """모든 수집 목록의 URL을 예약한다."""
        # glean은 여기서 지연 import — engine.py와의 순환 임포트 방지
        from harvest.crawler import engine, glean
        try:
            url_list = glean.get_grains(self.request_info)
            for url in url_list:
                yield self.build_start_request(url, callback=self.parse)
                self.logger.info(f'➡️ 요청 예약 완료: URL {url}')

        except Exception as e:
            self.logger.error('Exception during start_requests: %s', e)
            engine.report_not_started(f"요청 생성 오류: {e}")

    def build_start_request(self, url: str, callback):
        """URL 하나의 첫 요청을 만든다. 페이지 규칙이 있으면 첫 페이지 요청에 진행 상태를 싣는다."""
        if utility.has_page_rule(url):
            return self._page_request(_PageState(url), callback)
        return self._make_request(url, callback)

    def _make_request(self, url: str, callback):
        # engine.py가 모듈 최상단에서 각 스파이더를 import하므로 여기서 지연 import
        from harvest.crawler import engine
        return engine.get_scrapy_request(url, self.request_info["conditions"], callback=callback)

    def _page_request(self, state: _PageState, callback):
        url = utility.build_page_url(state.url_template, state.index)
        request = self._make_request(url, callback)
        request.meta[_PAGE_STATE_KEY] = state
        return request

    def is_later_page(self, response) -> bool:
        """페이지 연쇄의 2번째 이후 요청에 대한 응답인지 확인한다."""
        state = response.meta.get(_PAGE_STATE_KEY)
        return state is not None and state.index > 0

    def extract_rows(self, response, target, items):
        """json/xml 공통 추출. 2번째 이후 페이지에 root가 없으면 오류가 아닌 빈 페이지로 본다."""
        from harvest.crawler import engine
        if target is None and self.is_later_page(response):
            return []
        return engine.get_result(self.request_info, target, items)

    def advance_page(self, response, rows, callback):
        """현재 페이지를 상태에 반영하고 다음 페이지 요청을 만든다.

        Returns:
            (현재 페이지 결과를 사용할지, 다음 페이지 Request 또는 None).
            페이지 규칙이 없는 응답은 (True, None).
        """
        state = response.meta.get(_PAGE_STATE_KEY)
        if state is None:
            return True, None

        url = response.meta.get("original_url", response.url)
        use_current, should_continue = self._record_page(state, rows, url)
        if not should_continue:
            return use_current, None

        if state.index + 1 >= utility.MAX_PAGES:
            print(f"EXECUTOR_LOG:warn:안전 상한 {utility.MAX_PAGES}페이지 도달 — 페이지 수집 중단 ( {url} )")
            return use_current, None

        state.index += 1
        return use_current, self._page_request(state, callback)

    def _record_page(self, state: _PageState, rows, url: str) -> tuple[bool, bool]:
        """중복·연속 빈 페이지를 판정해 (결과 사용 여부, 계속 요청 여부)를 반환한다."""
        if not _has_data(rows):
            state.empty_streak += 1
            # 첫 페이지가 빈 경우는 설정 오류일 수 있어 결과를 남겨 "데이터 0건" 경고를 유지한다
            use_current = state.index == 0
            print(f"EXECUTOR_LOG:info:데이터 없는 페이지 {state.empty_streak}/{utility.MAX_EMPTY_PAGES} ( {url} )")
            if state.empty_streak < utility.MAX_EMPTY_PAGES:
                return use_current, True
            print("EXECUTOR_LOG:info:데이터 없는 페이지가 연속되어 페이지 수집 중단")
            return use_current, False

        serialized = json.dumps(rows, sort_keys=True, ensure_ascii=False, default=str)
        signature = hashlib.sha256(serialized.encode("utf-8")).digest()
        if signature in state.seen_signatures:
            print(f"EXECUTOR_LOG:info:이전 페이지와 같은 데이터 — 페이지 수집 중단 ( {url} )")
            return False, False
        state.seen_signatures.add(signature)
        state.empty_streak = 0
        return True, True

    def emit_page(self, response, rows, item):
        """parse() 공통 마무리: 사용할 결과면 item을, 이어질 페이지가 있으면 다음 요청을 내보낸다."""
        use_current, next_request = self.advance_page(response, rows, callback=self.parse)
        if use_current:
            yield item
        if next_request is not None:
            yield next_request
