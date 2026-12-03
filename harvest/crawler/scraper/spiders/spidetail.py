import json
from harvest.crawler import glean
from harvest.crawler import engine
from harvest.core import utility
from .base import BaseExtractorSpider

class DetailExtractorSpider(BaseExtractorSpider):

    name = "spider_detail"

    # start_requests: 콜백이 self.parse가 아닌 self.start_requests_detail이므로
    # BaseExtractorSpider의 기본 구현을 그대로 쓰지 않고 오버라이드한다.
    def start_requests(self):
        try:
            url_list = glean.get_grains(self.request_info)
            for url in url_list:
                yield self.build_start_request(url, callback=self.start_requests_detail)

                self.logger.info(f'➡️ 요청 예약 완료: URL {url}')

        except Exception as e:
            self.logger.error('Exception during start_requests: %s', e)
            engine.report_not_started(f"요청 생성 오류: {e}")

    def start_requests_detail(self, response):
        try:
            if response.status != 200:
                self.logger.warning(f'HTTP Status {response.status} for URL: {response.url}')
                yield engine.build_failure_item(response, self.request_info)
                return

            main_url = self.request_info["conditions"]["mainUrl"]
            detail_params = []

            if self.request_info["conditions"]["mainFormat"] == "html":
                detail = self.request_info["conditions"]["items"]["detail"]
                detail_params = [selector.get().strip() for selector in response.xpath(detail)]

            elif self.request_info["conditions"]["mainFormat"] == "json":

                root = self.request_info["conditions"]["items"]["detail_root"]
                detail_selectors = utility.get_target(json.loads(response.text), root)
                if detail_selectors is None and self.is_later_page(response):
                    detail_selectors = []

                detail_params = [
                    utility.get_target(selector, self.request_info["conditions"]["items"]["detail"])
                    for selector in detail_selectors
                ]

            use_current, next_request = self.advance_page(
                response, detail_params, callback=self.start_requests_detail)

            if use_current:
                for detail_param in detail_params:
                    detail_url = main_url.format(detail_kwd=str(detail_param))
                    yield engine.get_scrapy_request(detail_url, self.request_info["conditions"], callback=self.parse)

            if next_request is not None:
                yield next_request


        except IndexError as e:
            self.logger.error('IndexError : %s at %s', e, response.url)
            yield engine.build_failure_item(response, self.request_info, error=e)
        except Exception as e:
            self.logger.error('Exception : %s at %s', e, response.url)
            yield engine.build_failure_item(response, self.request_info, error=e)


    def parse(self, response):
        try:

            engine.get_response_status(response)

            if response.status != 200:
                self.logger.warning(f'HTTP Status {response.status} for URL: {response.url}')
                yield engine.build_failure_item(response, self.request_info)
                return

            excluded_keys = {'detail_root', 'detail', 'main_root', 'root'}
            _items = {key: value for key, value in self.request_info["conditions"]["items"].items() if key not in excluded_keys}

            if self.request_info["conditions"]["mainFormat"] == "html":
                selectors = response.xpath(".")
                result = engine.get_result(self.request_info, selectors, _items)
            elif self.request_info["conditions"]["mainFormat"] == "json":
                selectors = utility.get_target(json.loads(response.text), self.request_info["conditions"]["items"]["main_root"])
                result = engine.get_result(self.request_info, selectors, _items)

            loader = engine.set_item_loader(response, self.request_info, result)

            yield loader.load_item()


        except IndexError as e:
            self.logger.error('IndexError : %s at %s', e, response.url)
            yield engine.build_failure_item(response, self.request_info, error=e)
        except Exception as e:
            self.logger.error('Exception : %s at %s', e, response.url)
            yield engine.build_failure_item(response, self.request_info, error=e)



