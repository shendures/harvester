# crawler/scraper/exceptions.py
# 수집 자식 프로세스에서 미들웨어와 errback이 함께 쓰는 예외.

from scrapy.exceptions import IgnoreRequest


class RequeuedRequest(IgnoreRequest):
    """나중에 다시 보내려고 지금 요청만 취소한다 — 실패가 아니므로 errback은 보고하지 않는다."""
