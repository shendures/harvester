import os
import re
import sys
import json
import time
import logging
import multiprocessing
import subprocess
from datetime import datetime
from harvest.core import utility
from harvest.crawler import engine
from harvest.core import customized_settings
from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings
from PyQt6.QtCore import QThread, pyqtSignal
from harvest.core.conf import DataStore, get_spider_mode
import queue as _queue

logger = logging.getLogger(__name__)

TASKKILL_TIMEOUT_SECONDS = 5


def _kill_process_tree(pid: int) -> None:
    """Windows의 terminate()는 그 프로세스만 끝내 chromedriver·Chrome이 남으므로 하위 프로세스까지 종료한다."""
    if sys.platform != "win32":
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
            timeout=TASKKILL_TIMEOUT_SECONDS, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("[_kill_process_tree] 하위 프로세스 종료 실패: %s", e)


class QueueWriter:
    """
    자식 프로세스의 sys.stdout / sys.stderr 를 multiprocessing.Queue 로
    리다이렉트하기 위한 파일-유사(file-like) 객체.
    """
    def __init__(self, queue: multiprocessing.Queue):
        self.queue = queue

    def write(self, msg: str) -> None:
        if msg and msg.strip():
            try:
                self.queue.put_nowait(msg.strip())
            except Exception:
                pass  # 큐가 닫혔거나 가득 찬 경우 조용히 무시

    def flush(self) -> None:
        pass  # CrawlerProcess 내부에서 flush()를 호출할 수 있으므로 빈 구현 유지


class MultiprocessWorker(QThread):
    """
    별도의 서브 프로세스를 실행하고 모니터링하여 Scrapy를 구동하는 작업 스레드.

    [주의] DataStore는 메인 프로세스(UI)에서만 유효합니다.
    자식 프로세스(run_spider)는 Queue를 통해서만 데이터를 전달하며,
    DataStore를 직접 참조하지 않습니다.
    """

    new_row      = pyqtSignal(dict)
    log_message  = pyqtSignal(str, str)   # (level: str, message: str)
    finished     = pyqtSignal(dict, dict) # (task, summary)

    def __init__(self, task: dict, job_name: str = "수동 실행"):
        super().__init__()
        self.task      = task
        self.job_name  = job_name
        self.process   = None
        self.queue     = multiprocessing.Queue()
        self._running  = True
        self._aborted  = False   # Scrapy 실행 자체 실패(EXECUTOR_STATUS: FAILED) — 사용자 중단과 구분
        self._abort_reason = ""
        self._run_error    = ""  # 시작 실패·비정상 종료 이유 — 응답이 0건이면 실행 실패, 있으면 일부 누락으로 판정
        self._errors   = 0
        self._extract_warnings = 0   # 200 응답인데 추출 0건이거나 추출 규칙 오류인 응답 수
        self._notices  = 0           # 자식 프로세스가 보고한 경고·오류 수
        self._done     = 0
        self._skipped  = 0   # URL 불일치로 skip된 응답 수 (중복 응답 skip은 미포함)
        self._resp_times: list[float] = []
        self._request_results: dict[str, dict] = {}   # 요청 URL → 응답 결과(세션 이력의 요청 상세용)
        # 페이지 규칙 URL은 미리 알 수 없어, 응답 URL을 이 정규식과 대조해 대상에 추가한다
        self._page_patterns: list = []
        self._paged_urls: list[str] = []
        self.total        = None
        self._started_at: datetime | None = None
        self.store     = DataStore()

    def stop(self) -> None:
        """
        수집 중단 요청.
        _running 플래그를 False 로 세팅하면 run() 루프가 다음
        queue.get(timeout=0.5) 만료 시점에 중단 분기로 진입합니다.
        """
        self._running = False

    def run(self) -> None:

        # [수정] _started_at을 run() 진입 즉시 초기화
        #        기존: stop()이 run() 시작 전에 호출되면 finally에서 TypeError 발생
        self._started_at = datetime.now()

        # 설정 키가 빠져도 finished가 나와야 메인 창이 대기 큐를 이어 간다
        self.task = {"callback_url": "", "threads": 4, "delay": 1.0, **self.task}
        callback_url = self.task["callback_url"]
        threads      = self.task["threads"]
        delay        = self.task["delay"]

        # ── URL 리스트 생성 ───────────────────────────
        method       = (self.task.get("conditions") or {}).get("method") or "GET"
        requested_urls: list[str] = []
        try:
            callback_url = utility.apply_keywords(callback_url, self.task)
            self.task = {**self.task, "callback_url": callback_url}  # 자식 스파이더도 같은 URL을 쓴다
            generated_urls = utility.generate_combined_urls(callback_url)
            is_detail = get_spider_mode(self.task) == "detail"
            if is_detail or utility.has_page_rule(callback_url):
                # 페이지·상세 URL은 미리 알 수 없으므로 total=0(미정)으로 둔다.
                # 상세 수집의 목록 URL은 성공하면 결과가 없어 대상에 미리 넣지 않는다(실패만 기록).
                self._page_patterns = [
                    utility.page_url_regex(u) if utility.has_page_rule(u) else re.compile(re.escape(u))
                    for u in generated_urls
                ]
                if is_detail:
                    self._page_patterns.append(
                        _detail_url_regex((self.task.get("conditions") or {}).get("mainUrl") or ""))
                url_list       = set()
                requested_urls = self._paged_urls
                total          = 0
            else:
                url_list       = set(generated_urls)
                requested_urls = list(dict.fromkeys(generated_urls))  # 생성 순서 유지 + 중복 제거
                total          = len(url_list)

            if is_detail:
                self.log_message.emit("info", "수집 준비 — 목록에서 찾은 상세 페이지 요청")
            elif self._page_patterns:
                self.log_message.emit("info", "수집 준비 — 데이터가 없을 때까지 페이지 요청")
            elif total == 0:
                logger.warning("[DEBUG][run] generate_combined_urls() 반환값이 비어 있음 — callback_url: %s", callback_url)
                self._run_error = f"수집 대상 URL 없음 — URL 설정 확인 필요 (대상: {callback_url})"
            else:
                logger.debug("[DEBUG][run] url_list 생성 완료 — 총 %d개", total)
                self.log_message.emit("info", f"수집 준비 — URL {total}개")
                for u in list(url_list)[:5]:   # 최대 5개만 출력 (로그 과부하 방지)
                    logger.debug("[DEBUG][run] url_list 샘플: %s", u)

        except Exception as e:
            # [수정] 기존: bare except로 예외 원인을 로그에 남기지 않아 디버깅 불가
            logger.error("[MultiprocessWorker] URL 생성 실패: %s", e)
            self._run_error = f"URL 생성 오류: {e}"
            url_list = set()
            total    = 0

        if self._run_error:
            self._emit_finished(callback_url, total, method, requested_urls)
            return

        self.log_message.emit("info", self._settings_log_line())

        processed_urls = set()

        try:
            self.process = multiprocessing.Process(
                target=run_spider,
                args=(self.task, self.queue),
                daemon=True,   # 메인 프로세스 종료 시 자식도 자동 종료
            )
            self.process.start()

            # ── 실시간 수신 루프 ──────────────────────
            # [수정] queue.empty()는 멀티프로세스 환경에서 신뢰할 수 없으므로
            #        프로세스 종료 후 드레인(drain) 단계를 별도로 처리합니다.
            while True:
                # ── 중단 요청 처리 ────────────────────
                if not self._running:
                    self._terminate_process()
                    if self._aborted:
                        # 실행 실패 직전까지 큐에 도착해 있던 정상 결과는 버리지 않고
                        # 처리한다 — 사용자 의도적 중단과 달리 가능한 만큼은 살린다.
                        self._drain_queue_and_process(
                            url_list, processed_urls, total, delay, threads
                        )
                    else:
                        self._drain_queue()
                    break

                # ── 큐에서 메시지 읽기 ────────────────
                try:
                    line = self.queue.get(timeout=0.5)

                except Exception:
                    # [수정] proc_alive를 queue.get() 타임아웃 직후 재평가
                    #        기존: 루프 최상단에서 캡처한 값을 사용 → 0.5초 블로킹 사이에
                    #        자식 프로세스가 종료되면 True로 고정된 채 continue → 마지막
                    #        배치 결과 유실 가능
                    proc_alive = self.process is not None and self.process.is_alive()
                    if not proc_alive:
                        # 프로세스 종료 후 잔여 메시지 드레인
                        logger.debug(
                            "[DEBUG][run] 자식 프로세스 종료 감지 — drain 시작 "
                            "(현재 _done=%d, processed=%d)",
                            self._done, len(processed_urls),
                        )
                        pre_drain_done = self._done
                        self._drain_queue_and_process(
                            url_list, processed_urls, total, delay, threads
                        )
                        logger.debug(
                            "[DEBUG][run] drain 완료 — drain 전 _done=%d, drain 후 _done=%d, 추가 수집=%d",
                            pre_drain_done, self._done, self._done - pre_drain_done,
                        )
                        exit_code = self.process.exitcode
                        if exit_code and not self._run_error:
                            self._run_error = f"수집 프로세스 비정상 종료 (코드 {exit_code})"
                        break
                    continue

                self._handle_line(
                    line, url_list, processed_urls, total, delay, threads
                )

        except Exception as e:
            # [수정] 기존: emit("err", e) — e가 Exception 객체라 str 시그널 타입 불일치 → TypeError
            err_msg = str(e)
            logger.error("[MultiprocessWorker] run() 예외: %s", err_msg)
            self._run_error = err_msg
            self._terminate_process()

        finally:
            url_count = total
            if self._page_patterns:
                url_count = len(url_list)
            self._emit_finished(callback_url, url_count, method, requested_urls)

    def _settings_log_line(self) -> str:
        """수집 설정 카드의 값(Delay/Threads/Timeout/Retry/Auto Save/저장 대상)을 한 줄로 만듭니다."""
        extract = self.task.get("extract") or {}
        auto_save = "설정" if extract.get("auto_save") else "해제"
        save_source = "정제" if extract.get("auto_save_source") == "refined" else "Raw"
        return (
            f"Delay(s) : {self.task['delay']} / Threads : {self.task['threads']} / "
            f"Timeout(s) : {self.task.get('timeout')} / Retry : {self.task.get('retry')} / "
            f"Auto Save {auto_save} / {save_source}"
        )

    def _handle_line(
        self,
        line: str,
        url_list: set,
        processed_urls: set,
        total: int,
        delay: float,
        threads: int,
    ) -> None:
        """큐에서 읽은 한 줄을 파싱하여 시그널을 emit합니다."""
        clean_line = line.strip()

        if clean_line.startswith("EXECUTOR_STATUS: FAILED"):
            reason = clean_line.replace("EXECUTOR_STATUS: FAILED", "").strip()
            logger.error("[MultiprocessWorker] Scrapy 실행 실패: %s", reason)
            self._aborted = True
            self._abort_reason = reason
            self._running = False  # 루프 종료 유도
            return

        # 시작 실패 — 브라우저를 닫는 자식 프로세스의 정리 작업이 끝나도록 강제 종료하지 않는다
        if clean_line.startswith(engine.NOT_STARTED_PREFIX):
            self._run_error = clean_line.removeprefix(engine.NOT_STARTED_PREFIX).strip().splitlines()[0]
            return

        if clean_line.startswith("EXECUTOR_LOG:"):
            level, _, message = clean_line.removeprefix("EXECUTOR_LOG:").partition(":")
            if level in ("warn", "err"):
                self._notices += 1
            self.log_message.emit(level, message)
            return

        if not clean_line.startswith("RESULT_INFO:"):
            return
        try:
            result_info = json.loads(clean_line.replace("RESULT_INFO:", "", 1).strip())
        except json.JSONDecodeError as e:
            logger.warning("[MultiprocessWorker] RESULT_INFO JSON 파싱 실패: %s | 원본: %s", e, clean_line[:120])
            return

        resp_info = result_info.get("resp_info")
        if not isinstance(resp_info, dict):
            logger.warning(
                "[DEBUG][_handle_line] resp_info 키 없음 또는 잘못된 타입 — "
                "실제 타입: %s, result_info 최상위 키: %s",
                type(resp_info).__name__,
                list(result_info.keys()),
            )
            return

        result_info["resp_info"]["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result_info["job_name"] = self.job_name

        # [수정] 기존: resp_info["url"](리다이렉트 후 최종 URL)로 url_list를 대조
        #        → redirect가 발생하는 사이트는 최종 URL ≠ 요청 URL이라
        #          모든 결과가 "URL 불일치"로 skip되어 total=0이 되는 문제
        #        → 리다이렉트 전 최초 요청 URL(req_url)로 대조 (없으면 기존 url로 fallback)
        res_url     = resp_info.get("req_url") or resp_info.get("url", "")
        status_code = resp_info.get("status")
        resp_time   = resp_info.get("pure_latency", 0.0)
        reason      = resp_info.get("reason", "")

        # [수정] 기존: 중복 판정이 url_map 집계·_done 카운트만 보호하고,
        #        log_message·store.add_row·new_row.emit·_resp_times·stats_update는
        #        조건 블록 바깥에 있어 중복 응답 시에도 무조건 실행됨.
        #        → Scrapy 비동기 중복 요청으로 동일 URL의 RESULT_INFO가 2회 수신될 때
        #          두 번째 응답의 data가 비어 있으면 UI 테이블에 표출되지 않으면서
        #          로그는 정상처럼 갱신되는 불일치 현상 발생.
        #        → 중복 URL이면 모든 처리를 skip하여 첫 번째 응답만 유효하게 처리.
        if res_url not in url_list and any(p.fullmatch(res_url) for p in self._page_patterns):
            url_list.add(res_url)
            self._paged_urls.append(res_url)

        if res_url not in url_list or res_url in processed_urls:
            if res_url in processed_urls:
                # 중복 응답 — 정상적인 skip
                logger.debug("[DEBUG][_handle_line] 중복 URL skip: %s", res_url)
            else:
                # url_list 불일치 — total=0 원인의 핵심 후보
                self._skipped += 1
                sample = list(url_list)[:3]
                logger.warning(
                    "[DEBUG][_handle_line] ★ URL 불일치 skip ★\n"
                    "  res_url               : %s\n"
                    "  url_list 샘플(최대 3개): %s\n"
                    "  url_list 총 %d개",
                    res_url, sample, len(url_list),
                )
            return

        # 이하 모든 처리는 대상 URL의 최초 응답에 대해서만 실행됨
        processed_urls.add(res_url)

        # 200 응답인데 예외 없이 추출 0건인지 판정 — 아래 로그 분기와 url_map이 같은
        # 값을 공유한다. 통계 페이지가 이 응답을 "데이터 누락"으로 따로 세려면 url_map에도
        # 남아야 하는데, 기존에는 로그로만 흘러가 통계에서는 성공으로 집계됐다.
        extracted     = resp_info.get("data") or []
        extract_error = resp_info.get("extract_error")
        empty_extract = status_code == 200 and not extracted and not extract_error
        _, _, non_empty_rows = utility.count_field_fill(extracted)

        self.store.add_url_map({
            "req_url":       res_url,
            "status_code":   status_code,
            "pure_latency":  resp_time,
            "timestamp":     result_info["resp_info"]["timestamp"],
            "empty_extract": empty_extract,
            "extract_error": bool(extract_error),
            "item_count":    len(extracted),
            "non_empty_rows": non_empty_rows,
            "seq_no":        self.task.get("seq_no"),
        })
        self._done += 1

        # 200이면 성공, 그 외(비정상 상태코드 + engine.handle_request_failure()가 보고하는
        # 커넥션 실패 유형 문자열 포함)는 전부 실패로 집계.
        # 200인데 예외 없이 추출 데이터가 0건인 경우("warn")는 응답 자체는 정상이므로
        # errors에는 포함하지 않되, resp_info에 empty_extract를 남겨 대시보드/Raw 탭이
        # 동일한 기준으로 표시할 수 있게 한다(각 화면이 서로 다른 조건을 재구현하지 않도록).
        if empty_extract:
            resp_info["empty_extract"] = True
            level = "warn"
            log_text = f"200 응답이지만 추출 데이터 0건 ( {res_url} )"
        elif extract_error:
            level = "warn"
            log_text = f"200 응답이지만 추출 규칙 오류 ( {res_url} ): {extract_error}"
        elif status_code == 200:
            level = "ok"
            log_text = f"{resp_info.get('method')} {res_url}"
        else:
            self._errors += 1
            level = "err"
            log_text = f"{reason or status_code} ( {res_url} )"

        if level == "warn":
            self._extract_warnings += 1

        # 요청 1건의 성공은 진행 정보라 INFO로 표시하되, 통계용 outcome(level)은 "ok"로 유지
        log_level = "info" if level == "ok" else level
        self.log_message.emit(log_level, log_text)
        self._request_results[res_url] = {
            "status_code": status_code, "latency": resp_time,
            "timestamp": result_info["resp_info"]["timestamp"], "outcome": level,
        }

        self.store.add_row(result_info)
        self.new_row.emit(result_info)

        if isinstance(resp_time, (int, float)):
            self._resp_times.append(float(resp_time))

        # [수정] delay / threads — threads 검증은 run() 진입 시 완료됨
        sleep_sec = max(0.05, delay / threads)
        time.sleep(sleep_sec)

    def _drain_queue_and_process(
        self,
        url_list: set,
        processed_urls: set,
        total: int,
        delay: float,
        threads: int,
    ) -> None:
        """
        프로세스 종료 후 Queue에 남은 메시지를 모두 소비합니다.

        [수정] 기존: queue.empty()가 신뢰할 수 없어 프로세스 종료 직후
               잔여 메시지가 처리되지 않을 수 있었음.
               프로세스 종료가 확인된 이후에 get_nowait()로 안전하게 드레인합니다.
        """
        while True:
            try:
                line = self.queue.get_nowait()
                self._handle_line(line, url_list, processed_urls, total, delay, threads)
            except _queue.Empty:
                break
            except Exception as e:
                # [수정] 기존 break → continue
                #        _handle_line() 내부 예외(JSONDecodeError 등) 하나에 드레인 전체가
                #        중단되어 뒤에 남은 정상 메시지까지 버려지던 문제 수정
                logger.warning("[MultiprocessWorker] 드레인 중 오류: %s", e)
                continue

    def _drain_queue(self) -> None:
        """중단 요청 후 Queue에 남은 메시지를 버립니다."""
        while True:
            try:
                self.queue.get_nowait()
            except _queue.Empty:
                break
            except Exception:
                break

    def _terminate_process(self) -> None:
        """서브 프로세스를 단계적으로 종료합니다 (SIGTERM → SIGKILL → close)."""
        if self.process is None:
            return
        try:
            if self.process.is_alive():
                _kill_process_tree(self.process.pid)   # 부모가 살아 있을 때 해야 하위를 찾는다
                self.process.terminate()
                self.process.join(timeout=0.5)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(timeout=0.3)
        except Exception as e:
            logger.warning("[MultiprocessWorker] 프로세스 종료 중 오류: %s", e)
        finally:
            try:
                self.process.close()
            except Exception:
                pass

    def _build_request_record(self, url: str, method: str) -> dict:
        """요청 1건의 {url, body}에 응답 결과를 합친다. 응답을 받지 못한 요청은 결과 필드가 None."""
        result = self._request_results.get(url, {})
        return {
            **_to_request_record(url, method),
            "status_code": result.get("status_code"), "latency": result.get("latency"),
            "timestamp": result.get("timestamp"), "outcome": result.get("outcome"),
        }

    def _emit_finished(
        self, callback_url: str, url_count: int, method: str, requested_urls: list[str],
    ) -> None:
        """
        finally 블록에서 호출 — 세션 요약을 DataStore에 기록하고
        finished 시그널을 emit합니다.

        [수정] 기존: _started_at이 None이면 elapsed 계산에서 TypeError 발생
               → _started_at이 None인 경우 경과 시간을 0으로 처리
        """
        if self._run_error and self._done == 0 and self._running:
            self._aborted = True
            self._abort_reason = self._run_error
        elif self._run_error and self._running:
            self._notices += 1
            self.log_message.emit("err", f"수집 도중 오류 — 일부 데이터 누락 가능: {self._run_error}")

        now     = datetime.now()
        elapsed = (now - self._started_at).total_seconds() if self._started_at else 0.0
        avg_t   = sum(self._resp_times) / len(self._resp_times) if self._resp_times else 0.0

        # [DEBUG] summary 생성 직전 최종 카운터 상태 출력
        #         total=0 인데 이 로그가 찍히면 → _handle_line 단계에서 전량 skip된 것
        #         이 로그 자체가 안 찍히면 → _emit_finished 호출 전에 프로세스가 비정상 종료
        logger.warning(
            "[DEBUG][_emit_finished] 최종 카운터 — _done=%d, _errors=%d, "
            "_resp_times 개수=%d, elapsed=%.1fs",
            self._done, self._errors, len(self._resp_times), elapsed,
        )

        summary = {
            "job":         self.job_name,
            "title":       self.task.get("title", ""),
            "seq_no":      self.task.get("seq_no"),
            "url":         callback_url,
            "method":      method,
            "requests":    [self._build_request_record(u, method) for u in requested_urls],
            "total":       self._done,
            "errors":      self._errors,
            "success":     self._done - self._errors,
            "avg_time":    round(avg_t, 3),
            "elapsed":     round(elapsed, 1),
            "started":     self._started_at.strftime("%Y-%m-%d %H:%M:%S") if self._started_at else "—",
            "interrupted": (not self._running) and not self._aborted,
            "aborted":     self._aborted,
            "abort_reason": self._abort_reason,
            "finished":    now.strftime("%Y-%m-%d %H:%M:%S"),
            "url_count":   url_count,
            "skipped":     self._skipped,
            "extract_warnings": self._extract_warnings,
            "notices":     self._notices,
        }

        self.store.add_session(summary)
        self.store.save_stats_history()
        self.finished.emit(self.task, summary)


def _detail_url_regex(main_url: str) -> re.Pattern:
    """상세 URL 틀(mainUrl)에서 만들어질 수 있는 URL과 일치하는 정규식을 만든다.
    format()은 틀이 잘못되면 예외를 내 스파이더의 실패 기록까지 막으므로 쓰지 않는다."""
    parts = [part.replace("{{", "{").replace("}}", "}") for part in main_url.split("{detail_kwd}")]
    head, *rest = map(re.escape, parts)
    # 자리가 여러 번이면 format()처럼 모두 같은 값이어야 한다.
    pattern = head + "".join(("(.*)" if i == 0 else r"\1") + part for i, part in enumerate(rest))
    return re.compile(pattern, re.DOTALL)


def _to_request_record(url: str, method: str) -> dict:
    """요청 URL을 {url, body}로 분리한다. POST는 '<엔드포인트>?<JSON 바디>'를 나누고, 그 외·파싱 실패는 body=None."""
    if method == "POST":
        try:
            endpoint, body = engine.get_json_form(url)
            return {"url": endpoint, "body": body}
        except ValueError:  # JSONDecodeError 포함 — 요청 생성 단계에서 어차피 실패하는 URL
            pass
    return {"url": url, "body": None}


def set_scrapy_settings(settings_dict: dict):
    """
    Scrapy 프로젝트 설정에 수집 파라미터를 적용하고 반환합니다.

    [수정] settings_dict가 None이거나 필수 키가 없을 때 KeyError / TypeError 방지.
           필수 키 누락 시 로그를 남기고 기본값으로 대체합니다.
    """
    # get_project_settings()는 기본적으로 scrapy.cfg를 os.getcwd() 기준으로
    # 탐색해 찾는데(closest_scrapy_cfg), PyInstaller onefile exe는 CWD가
    # 실행 위치(바탕화면 등)라 번들된 scrapy.cfg(_MEIPASS)를 못 찾는다.
    # 그러면 커스텀 settings.py가 조용히 무시되고 Scrapy 기본값으로만
    # 동작한다 — 파일 탐색 대신 환경변수/sys.path를 직접 설정해 우회.
    if utility.resource_path() not in sys.path:
        sys.path.insert(0, utility.resource_path())
    os.environ.setdefault("SCRAPY_SETTINGS_MODULE", "harvest.crawler.scraper.settings")

    settings = get_project_settings()
    settings.set("LOG_ENABLED", True, priority="cmdline")

    if not settings_dict:
        logger.warning("[set_scrapy_settings] settings_dict가 비어 있습니다. 기본 설정으로 진행합니다.")
        return settings

    # [수정] 필수 키별 기본값 정의 — 누락 시 KeyError 대신 기본값 사용
    DEFAULTS = {"threads": 4, "delay": 1.0, "timeout": 10, "retry": 2}
    for key, default in DEFAULTS.items():
        if key not in settings_dict:
            logger.warning("[set_scrapy_settings] 키 '%s' 없음, 기본값 %s 사용", key, default)
            settings_dict[key] = default

    try:
        # 실패해도 진행 가능(프록시 없이 크롤링 계속) — 이 블록만 예외 흡수
        proxy_req_info = customized_settings.set_ip_settings(settings_dict)
        if proxy_req_info:
            settings.set("ip_list",       proxy_req_info["ip_list"])
            settings.set("allow_ip_cnts", proxy_req_info["allow_ip_cnts"])
            settings.set("rotate",        proxy_req_info["rotate"])
    except Exception as e:
        logger.error("[set_scrapy_settings] 프록시 설정 적용 중 오류(프록시 없이 진행): %s", e)

    # 핵심 설정 — 실패 시 크롤링이 무의미해지므로 흡수하지 않고 그대로 전파
    settings.set("DOWNLOADER_MIDDLEWARES", customized_settings.set_downloader_middlewares(settings_dict))
    settings.set("ITEM_PIPELINES",        {"harvest.crawler.scraper.pipelines.LoadItemPipeline": 100})
    settings.set("CONCURRENT_REQUESTS",   settings_dict["threads"])
    settings.set("DOWNLOAD_DELAY",        settings_dict["delay"])
    settings.set("DOWNLOAD_TIMEOUT",      settings_dict.get("timeout", 10))
    settings.set("RETRY_TIMES",           settings_dict["retry"])
    # 렌더링(html_render) 스파이더만 읽는다.
    settings.set("SELENIUM_HEADLESS",     not settings_dict.get("show_browser", True))

    return settings


def run_spider(request_info: dict, queue: multiprocessing.Queue) -> bool:
    """
    multiprocessing.Process의 target으로 호출되는 Scrapy 실행 진입점.

    stdout / stderr 를 QueueWriter 로 리다이렉트하여
    수집 로그와 RESULT_INFO 메시지를 부모 프로세스로 전달합니다.

    [수정]
    - docstring을 코드 앞으로 이동 (기존: stdout 리다이렉트 이후에 위치해 무의미)
    - sys.stdout.flush 재할당 제거 (QueueWriter에 flush()가 이미 정의되어 있음)
    - ReactorNotRestartable 등 Scrapy 내부 예외를 별도 catch하여
      부모 프로세스가 FAILED 상태를 인지할 수 있도록 Queue에 기록
    - request_info 유효성 검증 강화
    """
    # stdout/stderr 리다이렉트 (자식 프로세스이므로 원본 복원 불필요)
    writer      = QueueWriter(queue)
    sys.stdout  = writer
    sys.stderr  = writer

    if not request_info or not isinstance(request_info, dict):
        engine.report_not_started("실행 데이터 없음 또는 형식 오류")
        return False

    # ── 스파이더 등록 ─────────────────────────────────
    try:
        settings = set_scrapy_settings(request_info)
        process  = CrawlerProcess(settings)
        spider = engine.get_spider(request_info)
        process.crawl(spider, request_info=request_info)
        print(f"EXECUTOR_LOG:info:수집 시작: {request_info.get('title', '(제목 없음)')}")
    except Exception as e:
        engine.report_not_started(f"수집 예약 실패: {e}")
        # 스파이더 등록 실패 시 크롤링 시작 불가 → 즉시 종료
        return False

    # ── Scrapy 실행 (블로킹) ──────────────────────────
    try:
        process.start()
        print("EXECUTOR_STATUS: SUCCESS")
        return True
    except Exception as e:
        # [수정] ReactorNotRestartable 등 Scrapy 내부 예외도 Queue로 전달
        #        부모 프로세스가 FAILED를 인지하고 UI를 복원할 수 있게 함
        print(f"EXECUTOR_STATUS: FAILED Scrapy 실행 오류: {e}")
        logger.error("[run_spider] Scrapy 실행 오류: %s", e)
        return False
