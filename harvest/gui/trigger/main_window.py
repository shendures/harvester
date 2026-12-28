# trigger/main_window.py
# 트레이 이벤트(TrayManagerTriggers)와 메인 윈도우 오케스트레이션
# (MainWindowTriggersSingle, MainWindowTriggersMulti — 단일/다중 수집 공용).

import logging
from copy import deepcopy
from datetime import datetime

from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

from harvest.crawler.worker import MultiprocessWorker
from harvest.core.conf import BlueprintStorage

from .common import (
    store, TEXT_SECONDARY, LOG_LEVEL_COLORS, SCHEDULED_REFINE_RULES,
    _apply_task_settings, _reset_pages, _show_no_data_dialog, _show_aborted_dialog, _stop_worker_if_running,
    _after_delay_unless_cancelled, _modal_allowed,
    NAV_REFINE, NAV_STATS,
)

logger = logging.getLogger(__name__)

class TrayManagerTriggers:
    """TrayManager의 트레이 이벤트 메서드"""

    def on_tray_icon_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.restore_window()

    def restore_window(self):
        if self.main_window.isMinimized() or not self.main_window.isVisible():
            self.main_window.showNormal()
            self.main_window.show()
        self.main_window.activateWindow()
        self.main_window.raise_()


class MainWindowTriggersSingle:
    """MainWindowSingle의 페이지 전환·워커·종료 메서드"""

    # 워커를 띄운 뒤 완료 후처리(모달 포함)가 끝날 때까지 True — QThread.isRunning()은
    # finished 슬롯·모달 시점을 구분하지 못한다
    _busy = False

    def _reload_stats_if_needed(self, stack_idx: int) -> None:
        if stack_idx == NAV_STATS:
            self.stats_page.reload()

    def _switch_page(self, idx):
        self.stack.setCurrentIndex(idx)
        self._reload_stats_if_needed(idx)

    def _activate_nav_page(self, stack_idx: int) -> None:
        """표시 순서가 아닌 실제 스택 인덱스 기준으로 페이지를 전환하고 사이드바 체크를 동기화한다."""
        self.stack.setCurrentIndex(stack_idx)
        for btn, idx in self.sidebar._nav_idx_by_btn.items():
            btn.setChecked(idx == stack_idx)
        self._reload_stats_if_needed(stack_idx)

    def _mark_schedule_done(self, task: dict, *, total: int | None) -> datetime | None:
        """task가 스케줄 실행(task_nm 보유)이면 schedule_page에 종료 표시하고 다음 실행 시각을 반환한다."""
        job_name = task.get("task_nm")
        if job_name:
            return self.schedule_page.mark_done(job_name, total=total, reg_id=task.get("reg_id"))
        return None

    def _rearm_stopped_schedule(self, task: dict) -> None:
        """중지된 스케줄 작업(실행 중이던 것·큐에서 취소된 것)의 다음 실행을 예약한다.

        중지는 정상 종료와 같은 규칙으로 재무장하되, 부분 수집량은 결과로 남기지 않는다(total=None).
        """
        job_name = task.get("task_nm")
        if not job_name:
            return
        next_run = self._mark_schedule_done(task, total=None)
        outcome = f"다음 실행 {next_run:%Y-%m-%d %H:%M}으로 예약" if next_run else "다음 실행 예약 없음"
        self.log_manager.append_log("info", f"[스케줄] '{job_name}' 중지됨 — {outcome}")

    def _drop_queued_schedule(self, name: str) -> None:
        """삭제·수정한 스케줄의 옛 내용이 대기 큐에서 실행되지 않게 뺀다."""
        kept = [cfg for cfg in self._pending_queue if cfg.get("task_nm") != name]
        if len(kept) < len(self._pending_queue):
            self._pending_queue[:] = kept
            self.log_manager.append_log("info", f"[스케줄] '{name}' 대기 중인 실행 취소")

    def _reset_all_pages(self):
        _reset_pages(self.dashboard, self.monitor_page)

    def _start_crawl(self, cfg: dict):
        self._launch_worker(cfg, job_name=cfg.get("job", "수동 실행"))

    def _start_crawl_from_schedule(self, cfg: dict):
        # schedule 키는 워커에 전달할 필요가 없으므로 제거 후 대기 큐 경유
        cfg = dict(cfg)   # 원본 dict 보호 (호출자의 sched_task 변형 방지)
        schedule_meta = cfg.pop("schedule", None) or {}
        # schedule_save_type은 위에서 제거되는 "schedule" 서브딕트 안에 있지만
        # _on_finished()의 자동 저장 단계에서 필요하다. extract는 그대로 task로
        # 살아남으므로 여기 얹어 함께 흘려보낸다. extract는 store에 저장된
        # 스케줄 dict와 같은 객체이므로 얕은 복사 후 추가해 원본을 오염시키지 않는다.
        if schedule_meta.get("schedule_save_type"):
            cfg["extract"] = dict(cfg.get("extract", {}))
            cfg["extract"]["schedule_save_type"] = schedule_meta["schedule_save_type"]
        cfg.setdefault("job", "스케줄 실행")

        if self._busy:
            self._pending_queue.append(cfg)
            queue_pos = len(self._pending_queue)
            self.log_manager.append_log(
                "info",
                f"[스케줄] '{cfg.get('task_nm', cfg['job'])}' 대기 등록 "
                f"(대기 순번: {queue_pos}번)"
            )
            return

        # 수동 실행과 동일하게 대시보드·모니터링 페이지 리셋 후 실행
        self._reset_for_schedule(cfg)
        self._launch_worker(cfg, job_name=cfg["job"])

    def _reset_for_schedule(self, cfg: dict) -> None:
        """스케줄 실행 시작 전 페이지 리셋 — MainWindowTriggersMulti가 번들 단위로 오버라이드한다."""
        self._reset_all_pages()

    def _log_task_defined(self, task: dict) -> None:
        """수집 작업 정의 로그 — 1건이면 한 줄, 순차 실행이면 첫 작업에 헤더를 붙여 'i/N번째 제목'을 남긴다."""
        meta = task.get("batch_meta") or {"index": 0, "total": 1}
        label = task.get("title") or task.get("task_nm") or task.get("seq_no")
        if meta["total"] <= 1:
            self.log_manager.append_log("info", f"[{task.get('job')}] '{label}' 실행")
            return
        if meta["index"] == 0:
            self.log_manager.append_log(
                "info", f"[{task.get('job')}] 총 {meta['total']}건 순차 실행 시작")
        self.log_manager.append_log("info", f"{meta['index'] + 1}/{meta['total']}번째 '{label}'")

    def _log_collection_done(self, problems: list | None = None) -> None:
        """대기 큐의 모든 작업이 끝났을 때만, 그동안 쌓인 작업별 플래그로 마무리 로그를 남긴다.

        problems: 방금 끝난 작업에서 생긴 문제 이름 — 1건 실행이면 마무리 로그에 그대로 적는다.
        """
        if self._pending_queue:
            return
        levels, self._run_levels = self._run_levels, []
        issue_count = sum(level != "ok" for level in levels)
        if not issue_count:
            self.log_manager.append_log("ok", "수집 완료")
        elif len(levels) == 1:
            # 1건이 실패로 끝났으면 실패 로그가 이미 마지막 결과이므로 반복하지 않는다
            if levels[0] == "warn":
                self.log_manager.append_log("warn", f"수집 완료 — 확인 필요: {', '.join(problems or [])}")
        elif all(level == "err" for level in levels):
            self.log_manager.append_log("err", f"수집 실패 — 작업 {len(levels)}건 모두 실패")
        else:
            self.log_manager.append_log(
                "warn", f"수집 완료 — 작업 {len(levels)}건 중 {issue_count}건 확인 필요")

    def _log_interrupted(self, summary: dict) -> None:
        self._run_levels.clear()
        # 중지하면 화면 표를 먼저 비우므로 표의 행 수가 아니라 워커가 센 응답 수를 쓴다
        self.log_manager.append_log(
            "warn",
            f"수집 중지됨 — 응답 {summary.get('total', 0)}건 수집 후 중지 (소요: {summary['elapsed']}s)"
        )

    def _log_aborted(self, summary: dict) -> None:
        reason = summary.get("abort_reason") or "원인 미상"
        total  = summary.get("total", 0)
        result = f"응답 {total}건 수집 후 종료" if total else "처리 결과 없이 종료"
        self.log_manager.append_log(
            "err", f"수집 실행 실패 — {reason} ({result}, 소요: {summary.get('elapsed', 0)}s)")

    def _finish_collected(self, task: dict, summary: dict, monitor_page, *,
                          use_fixed_rules: bool, silent: bool, open_save_path: bool = True) -> tuple:
        """응답을 받은 수집의 뒷처리(요청 결과 판정 → 자동 정제·저장)를 하고 결과를 판정한다.

        Returns:
            (플래그, 문제 이름 목록). 남은 데이터가 없으면 "err", 문제가 있으면 "warn", 없으면 "ok".
        """
        if not monitor_page._collected_data:
            self.log_manager.append_log(
                "err",
                f"수집 실패 — 수집 데이터 없음, 정제·저장 건너뜀 (응답 {summary['total']}건 · 오류 {summary.get('errors', 0)}건)"
            )
            return "err", ["수집 데이터 없음"]

        problems = []
        errors   = summary.get("errors", 0)
        warnings = summary.get("extract_warnings", 0)
        missing  = max(0, summary.get("url_count", 0) - summary["total"])
        if errors or warnings or missing:
            problems.append("요청 문제")
            self.log_manager.append_log(
                "warn",
                f"요청 결과 — 성공 {summary['total'] - errors - warnings} · 오류 {errors} · "
                f"미응답 {missing} · 추출 경고 {warnings}"
            )
        if summary.get("notices"):
            problems.append("수집 중 경고")

        problems += self._run_auto_save(
            task, monitor_page, use_fixed_rules=use_fixed_rules, silent=silent,
            open_save_path=open_save_path,
        )
        return ("warn" if problems else "ok"), problems

    def _log_post_process_error(self, error: Exception) -> tuple:
        """수집 후처리 실패를 남기고 _finish_collected()와 같은 형태의 판정을 돌려준다."""
        logger.error("[main_window] 수집 후처리 실패", exc_info=error)
        self.log_manager.append_log("err", f"수집 후처리 실패 — 정제·저장이 빠졌을 수 있음: {error}")
        return "err", ["후처리 실패"]

    def _run_auto_save(self, task: dict, monitor_page, *, use_fixed_rules: bool,
                       silent: bool, open_save_path: bool) -> list:
        """자동 저장이 켜져 있으면 (필요 시 정제 후) 저장하고, 생긴 문제 이름 목록을 반환한다.

        use_fixed_rules: True면 화면 체크박스가 아닌 스케줄별 정제 규칙(없으면 SCHEDULED_REFINE_RULES)을 쓴다.
        silent: 모달이 금지된 실행이면 True — 저장 대상이 겹쳐도 확인창 없이 task의 extract 설정
            (schedule_save_type, 없으면 새로 만들기)으로 저장한다. task["extract"]는 제출 시점
            값이라 화면 설정이 나중에 바뀌어도 영향받지 않는다.
        """
        extract_cfg = task.get("extract", {})
        if not extract_cfg.get("auto_save"):
            return []
        problems = []
        try:
            source = extract_cfg.get("auto_save_source", "raw")
            if source == "refined":
                overrides = {
                    "rules_override": extract_cfg.get("refine_rules", SCHEDULED_REFINE_RULES),
                    "fill_value_override": extract_cfg.get("fill_null_value", ""),
                } if use_fixed_rules else {}
                refine_level = monitor_page._run_refine(skip_ui_update=True, **overrides)
                if refine_level == "err":
                    self.log_manager.append_log("warn", "자동 저장 건너뜀 — 정제 실패로 저장할 데이터 없음")
                    return ["정제 실패", "저장 안 함"]
                if not monitor_page._refined_data:
                    self.log_manager.append_log("warn", "자동 저장 건너뜀 — 정제 결과 0행")
                    return ["정제 결과 0행", "저장 안 함"]
                if refine_level != "ok":
                    problems.append("정제 부분 완료")
            save_level = monitor_page._extract_result_table(
                source=source,
                silent=silent,
                extract_override=extract_cfg if silent else None,
                open_save_path=open_save_path,
                notify_empty=False,
            )
            if save_level == "err":
                problems.append("저장 실패")
            elif save_level == "warn":
                problems.append("저장 문제")
        except Exception as e:
            logger.error("[main_window] 자동 저장 실패: %s", e)
            self.log_manager.append_log("err", "자동 저장 실패 — 결과 파일/DB 미생성 가능")
            problems.append("저장 실패")
        return problems

    def _queue_if_busy(self, cfg: dict) -> bool:
        """앞선 수집이 끝나지 않았으면 cfg를 대기 큐 맨 앞에 넣고 True — 실행 중인 워커를 교체하지 않는다."""
        if not self._busy:
            return False
        # 맨 앞에 넣어야 순차 실행의 첫 작업이 나머지보다 먼저 돈다
        self._pending_queue.insert(0, deepcopy(cfg))
        label = cfg.get("task_nm") or cfg.get("title") or cfg.get("seq_no")
        self.log_manager.append_log("info", f"[{cfg.get('job')}] '{label}' 대기 등록 — 실행 중인 작업 뒤에 시작")
        return True

    def _launch_worker(self, cfg: dict, job_name="실행"):
        if self._queue_if_busy(cfg):
            return
        self._log_task_defined(cfg)
        # 수동 실행 경로는 기존과 동일하게 기존 워커를 중단하고 교체
        _stop_worker_if_running(self._worker)

        self._worker = MultiprocessWorker(cfg, job_name)
        self._worker.new_row.connect(self.dashboard.add_row)
        self._worker.new_row.connect(self.monitor_page._add_realtime_row)
        self._worker.log_message.connect(self.log_manager.append_log)
        self._worker.finished.connect(self._on_finished)
        self._busy = True
        self._worker.start()
        self.schedule_page.mark_running(cfg.get("task_nm"))
        self.global_toolbar.set_running(True)
        self.dashboard._update_step_ui(2)

    def _consume_pending_queue(self):
        """
        대기 큐에서 다음 스케줄 작업을 꺼내 실행합니다.
        큐가 비어 있으면 아무것도 하지 않습니다.
        _on_finished() 말미에서 호출됩니다.
        """
        if self._busy or not self._pending_queue:
            return
        next_cfg = self._pending_queue.pop(0)

        self._reset_all_pages()

        self._launch_worker(next_cfg, job_name=next_cfg.get("job", "스케줄 실행"))

    def _stop_crawl(self):
        self._batch_start_cancelled = True

        if self._worker and self._worker.isRunning():
            self.log_manager.append_log("info", "수집 중지 요청 — 진행 중인 수집을 정리하는 중")
            self._worker.stop()
        else:
            self._run_levels.clear()
            self.log_manager.append_log("warn", "수집 시작 전 취소 — 수집 대기 상태로 초기화")

        store.clear_rows()

        # 수동 중지 시 대기 큐도 함께 비워 후속 스케줄이 자동 실행되지 않도록 함
        if self._pending_queue:
            cleared = len(self._pending_queue)
            for queued_task in self._pending_queue:
                self._rearm_stopped_schedule(queued_task)
            self._pending_queue.clear()
            self.log_manager.append_log(
                "warn",
                f"수동 중지 — 대기 중인 작업 {cleared}건 취소됨"
            )
        self.dashboard.set_running(False)

    def _on_finished(self, task: dict, summary: dict):
        # 중지 직후 곧바로 재시작하면, 교체되기 전 워커의 finished 신호가
        # 새 워커 시작 이후에 뒤늦게 도착할 수 있음(QThread.wait()가 메인
        # 스레드 이벤트 루프를 막는 동안 큐잉되었다가 처리됨). 그 경우
        # 실제로 실행 중인 현재 워커의 상태를 건드리면 안 되므로 무시.
        if self.sender() is not self._worker:
            return

        try:
            self._handle_finished(task, summary)
        finally:
            # 후처리가 예외로 끊겨도 대기 큐는 이어 간다
            self._busy = False
            self._consume_pending_queue()

    def _handle_finished(self, task: dict, summary: dict):
        self.global_toolbar.set_running(False)
        self.dashboard.set_running(False)

        if summary.get("interrupted"):
            self._log_interrupted(summary)
            self._rearm_stopped_schedule(task)
            self.dashboard._update_step_ui(0)
            # _stop_crawl()이 큐를 비웠으므로 남은 작업은 중지 이후에 요청된 것이다
            return

        # 모달 허용 여부는 job 라벨이 아니라 실행 성격(task_nm/batch_meta.total)으로
        # 판정한다(docs/ARCHITECTURE.md §3.5).
        is_unattended = not _modal_allowed(task)

        if summary.get("aborted"):
            # 사용자 중단이 아니라 Scrapy 실행 자체가 실패한 경우 — 0건 분기와 동일하게
            # 스케줄 재무장·대기 큐 소비는 계속 진행해야 한다(그렇지 않으면 스케줄이
            # 영구 정지하고 배치 잔여 작업이 큐에 남아 나중에 엉뚱한 시점에 실행된다).
            elapsed = summary.get("elapsed", 0)
            self._log_aborted(summary)
            self.dashboard._update_step_ui(0)
            if is_unattended:
                self.tray_manager.show_message(
                    "⚠ 수집 실행 실패",
                    f"'{task.get('task_nm', '')}' 스케줄 실행 중 오류가 발생해 처리 결과 없이 "
                    "종료됐습니다.\n로그를 확인해 주세요.",
                    icon=QSystemTrayIcon.MessageIcon.Warning,
                )
                self.dashboard.set_status_banner(
                    "수집 실행 실패",
                    f"'{task.get('task_nm', '')}' ({datetime.now():%H:%M:%S} · 소요 {elapsed}s)"
                    + (f"\n오류 내용: {summary.get('abort_reason', '')}" if summary.get("abort_reason") else "")
                )
            else:
                _show_aborted_dialog(self, summary.get("abort_reason", ""), elapsed)
            self._run_levels.append("err")
            self._mark_schedule_done(task, total=summary.get("total", 0))
            self._log_collection_done()
            return

        if summary.get("total", 0) == 0:
            url_count = summary.get("url_count", 0)
            skipped   = summary.get("skipped", 0)
            elapsed   = summary.get("elapsed", 0)
            self.log_manager.append_log(
                "err",
                f"수집 실패 — 응답 없음 "
                f"(생성 URL {url_count}개 · URL 불일치 skip {skipped}건 · 소요 {elapsed}s)"
            )
            self.dashboard._update_step_ui(0)
            if is_unattended:
                # 무인(스케줄) 실행 — 모달은 아무도 없는 자리에서 프로세스를
                # 막아버리므로 띄우지 않고, 트레이 알림으로만 경고한다.
                self.tray_manager.show_message(
                    "⚠ 수집 결과 없음",
                    f"'{task.get('task_nm', '')}' 스케줄 실행이 완료됐지만 수집된 데이터가 0건입니다.\n"
                    "사이트 구조 변경 여부를 확인해 주세요.",
                    icon=QSystemTrayIcon.MessageIcon.Warning,
                )
                self.dashboard.set_status_banner(
                    "수집 결과 없음",
                    f"'{task.get('task_nm', '')}' ({datetime.now():%H:%M:%S})"
                )
            else:
                _show_no_data_dialog(self, url_count, skipped, elapsed)
                if task.get("job") == "수동 실행":
                    self._activate_nav_page(NAV_REFINE)
                    self.monitor_page.tab_widget.setCurrentIndex(0)
            # 0건이어도 스케줄은 재무장해야 함 — 그렇지 않으면 다음 회차가
            # 영영 예약되지 않고 스케줄이 조용히 멈춘다.
            self._run_levels.append("err")
            self._mark_schedule_done(task, total=0)
            # 결과 없어도 대기 큐 소비는 계속 진행
            self._log_collection_done()
            return

        self.dashboard.mark_result_displayed()

        # 정제 규칙 강제 적용 여부는 모달 판정과 무관한 별개 축이므로 is_unattended를
        # 재사용하지 않는다(단일 레이아웃은 job이 이 둘뿐이라 현재는 값이 같지만, 개념을
        # 명확히 분리해 둔다).
        try:
            self.monitor_page.preprocess(task)
            level, problems = self._finish_collected(
                task, summary, self.monitor_page,
                use_fixed_rules=task.get("job") == "스케줄 실행", silent=is_unattended,
            )
            self.stats_page.reload()
        except Exception as e:
            level, problems = self._log_post_process_error(e)
        self._run_levels.append(level)

        self.dashboard._update_step_ui(0)

        self._mark_schedule_done(task, total=summary.get("total", 0))

        if task.get("job") == "수동 실행":
            self._activate_nav_page(NAV_REFINE)
            self.monitor_page.tab_widget.setCurrentIndex(0)

        self._log_collection_done(problems)

    def closeEvent(self, event):
        # tray_icon.isVisible()만으로는 부족하다 — 트레이 데몬이 없는 환경(WSL 등)에서도
        # Qt는 show()가 호출됐다는 이유만으로 isVisible()이 True를 반환할 수 있어, 실제로는
        # 아무도 못 보는 트레이 아이콘을 "떠 있다"고 오판해 창을 숨긴 채 프로세스가 영원히
        # 종료되지 않는 좀비 상태가 된다. isSystemTrayAvailable()로 플랫폼에 트레이 자체가
        # 있는지부터 먼저 확인해야 한다.
        if QSystemTrayIcon.isSystemTrayAvailable() and self.tray_manager.tray_icon.isVisible():
            self.hide()
            event.ignore()
        else:
            event.accept()

    def exit_app(self):
        self._pending_queue.clear()   # 종료 시 대기 큐 비워 후속 실행 방지
        _stop_worker_if_running(self._worker)
        self.tray_manager.tray_icon.hide()
        QApplication.instance().quit()

    def _update_status_bar(self, level: str, message: str):
        """last_log 시그널 수신 — 하단 상태바에 최신 로그 한 줄 표시"""
        color = LOG_LEVEL_COLORS.get(level, TEXT_SECONDARY)
        tag   = f"[{level.upper()}]"
        self.status_level.setText(tag)
        self.status_level.setStyleSheet(
            f"color:{color}; font-size:11px; font-weight:bold;"
        )
        last_line = message.splitlines()[-1] if message else message
        self.status_msg.setText(last_line)
        self.status_msg.setStyleSheet(f"color:{TEXT_SECONDARY}; font-size:11px;")

    def _open_log_viewer(self):
        """상태바 버튼 클릭 — 이미 열려 있으면 앞으로 가져오고, 없으면 표시"""
        if self.log_manager.isVisible():
            self.log_manager.raise_()
            self.log_manager.activateWindow()
            return
        # 열릴 때 기존 이력을 뷰어에 일괄 렌더링 후 표시
        self.log_manager._viewer.clear()
        self.log_manager._load_history()
        self.log_manager.show()


# ══════════════════════════════════════════════════════
#  다중 수집 전용 트리거 — layout.multi.MainWindowMulti가 사용
# ══════════════════════════════════════════════════════
# MainWindowTriggersMulti는 MainWindowTriggersSingle를 상속해, 단일 블루프린트를
# 전제한 워커 기동/완료 처리를 "블루프린트 번들 라우팅" 방식으로 오버라이드합니다.
# _start_crawl_from_schedule도 스케줄이 지정한 seq_no의 번들을 리셋해야 하므로
# 함께 오버라이드합니다(§ 아래). 나머지 동작(_switch_page, _stop_crawl, exit_app
# 등)은 위 MainWindowTriggersSingle를 그대로 상속합니다 — 다중 수집 쪽에서
# self.dashboard/self.monitor_page가 항상 "활성 번들"의 페이지를 가리키도록
# MainWindowMulti._activate_blueprint()가 유지하므로 참조가 안전합니다.
#
# _build_task()/_handle_finished()는 위 MainWindowTriggersSingle의 단일 수집용
# 해당 로직(GlobalToolbarTriggers._actual_start()/_handle_finished())을
# seq_no 인자화해 옮긴 것이므로, 그쪽을 수정하면 여기도 함께 확인해야 합니다.

BATCH_JOB = "전체 수집"
SELECT_JOB = "선택 수집"
# 완료 즉시(대기 큐를 기다리지 않고) 모니터링 화면으로 전환하는 job 종류.
IMMEDIATE_MONITOR_JOBS = ("수동 실행", SELECT_JOB)


class MainWindowTriggersMulti(MainWindowTriggersSingle):
    """MainWindowMulti(다중 수집 레이아웃)의 순차 수집·번들 라우팅 메서드"""

    def _build_task(self, seq_no: str, job_name: str = BATCH_JOB) -> dict:
        """
        특정 블루프린트(seq_no)의 실행 태스크 dict를 구성합니다.
        (단일 GlobalToolbarTriggers._actual_start()와 공통 로직을 공유 —
        모듈 함수 _apply_task_settings() 참고)
        """
        bundle = self._get_or_create_bundle(seq_no)
        task = BlueprintStorage().get(seq_no)
        _apply_task_settings(
            task, collect=bundle.collect_settings, session_page=self.session_page,
            monitor_page=bundle.monitor_page, auth_page=bundle.auth_page,
            job_name=job_name,
        )
        # 순차 수집은 대기 큐에 여러 태스크가 동시에 존재하므로,
        # monitor_page.output_info["extract"] 참조를 그대로 두면 나중에 그
        # 페이지 설정이 바뀔 때 대기 중인 태스크까지 함께 바뀐다 — 제출
        # 시점 스냅샷으로 분리해 둔다.
        task["extract"] = deepcopy(task["extract"])
        return task

    def _start_batch(self, seq_no_list: list, is_batch_all: bool = False):
        """"수집 목록" 페이지에서 체크된 블루프린트들을 순서대로 순차 실행합니다.

        is_batch_all: "전체 수집" 버튼에서 온 요청이면 True, 행별 개별 실행/
        "선택 수집" 버튼에서 온 요청이면 False — job_name(및 완료 후 처리
        방식)을 "전체 수집" vs "선택 수집"으로 가른다.
        """
        job_name = BATCH_JOB if is_batch_all else SELECT_JOB
        if not seq_no_list:
            self.log_manager.append_log("warn", f"[{job_name}] 선택된 블루프린트 없음")
            return

        tasks = [self._build_task(s, job_name=job_name) for s in seq_no_list]
        for i, t in enumerate(tasks):
            t["batch_meta"] = {"index": i, "total": len(tasks)}

        if self._busy:
            # 실행 중 요청 — 진행 중 작업을 죽이지 않고 뒤에 순차 대기
            self._pending_queue.extend(tasks)
            self.log_manager.append_log(
                "info",
                f"[{job_name}] 실행 중인 작업 존재 — {len(tasks)}건 대기 큐 등록"
            )
            return

        first, rest = tasks[0], tasks[1:]
        self._pending_queue.extend(rest)
        store.clear_rows()
        self._reset_bundle_pages(first.get("seq_no"))

        # 단일 레이아웃의 _toggle_run→_step_to_setting과 동일한 "수집 대기(0, 위
        # _reset_bundle_pages가 이미 표시함)→수집 세팅(1)→데이터 수집(2)" 연출을
        # 재현한다 — _after_delay_unless_cancelled는 두 레이아웃이 공유하는 헬퍼.
        self._batch_start_cancelled = False
        dash = self._get_or_create_bundle(first.get("seq_no")).dashboard

        def _to_setting():
            dash._update_step_ui(1)
            _after_delay_unless_cancelled(
                lambda: self._batch_start_cancelled,
                lambda: self._launch_worker(first, job_name=job_name),
            )

        _after_delay_unless_cancelled(lambda: self._batch_start_cancelled, _to_setting)

    def _reset_bundle_pages(self, seq_no) -> None:
        """실행 직전 해당 번들의 대시보드/모니터링 페이지를 초기화합니다."""
        bundle = self._get_or_create_bundle(seq_no)
        _reset_pages(bundle.dashboard, bundle.monitor_page)

    def _reset_for_schedule(self, cfg: dict) -> None:
        """단일 버전과 동일하되, 리셋 대상을 "현재 활성 번들"이 아니라
        cfg가 지정한 seq_no의 번들로 고정합니다 — 스케줄 발동 시점에
        사용자가 다른 블루프린트를 보고 있어도 엉뚱한 번들이 리셋되지 않도록."""
        self._reset_bundle_pages(cfg.get("seq_no"))

    # ── 워커 기동 (번들 라우팅) ────────────────────────
    def _launch_worker(self, cfg: dict, job_name="실행"):
        if self._queue_if_busy(cfg):
            return
        self._log_task_defined(cfg)
        _stop_worker_if_running(self._worker)

        # 실행 대상 블루프린트로 화면 자동 포커스 — 이후 시그널은 아래에서
        # 캡처한 "그 번들"에 정적으로 연결되므로, 사용자가 다른 블루프린트로
        # 전환해도 진행 중 작업의 갱신은 원래 번들에 계속 반영된다.
        seq_no = cfg.get("seq_no")
        self._activate_blueprint(seq_no)
        bundle = self._get_or_create_bundle(seq_no)
        dash, mon = bundle.dashboard, bundle.monitor_page

        self._worker = MultiprocessWorker(cfg, job_name)
        self._worker.new_row.connect(dash.add_row)
        self._worker.new_row.connect(mon._add_realtime_row)
        self._worker.log_message.connect(self.log_manager.append_log)
        self._worker.finished.connect(self._on_finished)
        self._busy = True
        self._worker.start()
        self.schedule_page.mark_running(cfg.get("task_nm"))

        self._broadcast_blueprint_status(seq_no, "running")
        self.global_toolbar.set_running(True)
        dash._update_step_ui(2)

    # ── 대기 큐 소비 (전체 수집/스케줄 공용) ────────────
    def _consume_pending_queue(self):
        if self._busy or not self._pending_queue:
            return
        next_cfg = self._pending_queue.pop(0)

        self._reset_bundle_pages(next_cfg.get("seq_no"))
        self._launch_worker(next_cfg, job_name=next_cfg.get("job", "스케줄 실행"))

    def _record_batch_outcome(self, task: dict, outcome: str) -> None:
        """선택/전체 수집(N건 순차 실행)의 건별 결과를 누적하다가, 마지막 건이 끝나면
        요약 로그 한 줄을 남긴다(원칙 4 — 건별 통보 대신 배치 종료 요약). batch_meta가
        없는 task(수동 실행/스케줄)는 대상이 아니다."""
        batch_meta = task.get("batch_meta")
        if not batch_meta:
            return
        index, total = batch_meta.get("index", 0), batch_meta.get("total", 1)
        if index == 0 or self._batch_outcome_counts is None:
            self._batch_outcome_counts = {"success": 0, "warned": 0, "empty": 0, "aborted": 0}
        self._batch_outcome_counts[outcome] = self._batch_outcome_counts.get(outcome, 0) + 1
        if index == total - 1:
            c = self._batch_outcome_counts
            if c["success"] == total:
                level = "ok"
            elif c["success"] or c["warned"]:
                level = "warn"
            else:
                level = "err"
            self.log_manager.append_log(
                level,
                f"[{task.get('job')}] 순차 실행 종료 — 총 {total}건 중 성공 {c['success']}건 · "
                f"경고 {c['warned']}건 · 0건 {c['empty']}건 · 실패 {c['aborted']}건"
            )
            self._batch_outcome_counts = None

    # ── 완료 처리 (번들 라우팅) ────────────────────────
    def _handle_finished(self, task: dict, summary: dict):
        seq_no = task.get("seq_no")
        bundle = self._get_or_create_bundle(seq_no)
        dash, mon = bundle.dashboard, bundle.monitor_page

        self.global_toolbar.set_running(False)
        dash.set_running(False)
        self._broadcast_blueprint_status(seq_no, "done")

        if summary.get("interrupted"):
            self._log_interrupted(summary)
            self._rearm_stopped_schedule(task)
            dash._update_step_ui(0)
            self._broadcast_blueprint_status(seq_no, "idle")
            # _stop_crawl()이 큐를 비웠으므로 남은 작업은 중지 이후에 요청된 것이다
            return

        # 모달 허용 여부는 job 라벨이 아니라 실행 성격(task_nm/batch_meta.total)으로
        # 판정한다(docs/ARCHITECTURE.md §3.5). 전체
        # 수집·스케줄·N>1 선택 수집은 모두 차단되어 트레이+배너로, 단건은 모달로 간다.
        is_unattended = not _modal_allowed(task)
        # 정제 규칙 강제 적용 여부는 모달 판정과 무관한 별개 축이다 — SELECT_JOB은
        # N>1이라도 각 블루프린트 화면(bundle.monitor_page)의 실시간 체크박스 상태를
        # 신뢰할 수 있으므로 여기서 제외해야 한다(포함하면 방금 설정한 화면 정제
        # 규칙을 무시하고 스케줄 고정 규칙을 강제하는 회귀가 생김).
        use_fixed_refine_rules = task.get("job") in ("스케줄 실행", BATCH_JOB)

        if summary.get("aborted"):
            # 사용자 중단이 아니라 Scrapy 실행 자체가 실패한 경우 — 0건 분기와 동일하게
            # 스케줄 재무장·대기 큐 소비는 계속 진행해야 한다.
            elapsed = summary.get("elapsed", 0)
            self._log_aborted(summary)
            dash._update_step_ui(0)
            self._broadcast_blueprint_status(seq_no, "failed")
            if is_unattended:
                job_label = task.get("task_nm") or task.get("title") or seq_no
                self.tray_manager.show_message(
                    "⚠ 수집 실행 실패",
                    f"'{job_label}' 실행 중 오류가 발생해 처리 결과 없이 종료됐습니다.\n"
                    "로그를 확인해 주세요.",
                    icon=QSystemTrayIcon.MessageIcon.Warning,
                )
                dash.set_status_banner(
                    "수집 실행 실패",
                    f"'{job_label}' ({datetime.now():%H:%M:%S} · 소요 {elapsed}s)"
                    + (f"\n오류 내용: {summary.get('abort_reason', '')}" if summary.get("abort_reason") else "")
                )
            else:
                _show_aborted_dialog(self, summary.get("abort_reason", ""), elapsed)
            self._record_batch_outcome(task, "aborted")
            self._run_levels.append("err")
            self._mark_schedule_done(task, total=summary.get("total", 0))
            self._log_collection_done()
            return

        if summary.get("total", 0) == 0:
            url_count = summary.get("url_count", 0)
            skipped   = summary.get("skipped", 0)
            elapsed   = summary.get("elapsed", 0)
            self.log_manager.append_log(
                "err",
                f"수집 실패 — 응답 없음 "
                f"(생성 URL {url_count}개 · URL 불일치 skip {skipped}건 · 소요 {elapsed}s)"
            )
            dash._update_step_ui(0)
            self._broadcast_blueprint_status(seq_no, "failed")
            if is_unattended:
                job_label = task.get("task_nm") or task.get("title") or seq_no
                self.tray_manager.show_message(
                    "⚠ 수집 결과 없음",
                    f"'{job_label}' 실행이 완료됐지만 수집된 데이터가 0건입니다.\n"
                    "사이트 구조 변경 여부를 확인해 주세요.",
                    icon=QSystemTrayIcon.MessageIcon.Warning,
                )
                dash.set_status_banner(
                    "수집 결과 없음",
                    f"'{job_label}' ({datetime.now():%H:%M:%S})"
                )
            else:
                _show_no_data_dialog(self, url_count, skipped, elapsed)
                if task.get("job") in IMMEDIATE_MONITOR_JOBS:
                    self._show_monitor_for(seq_no)
            # 0건이어도 스케줄 재무장·대기 큐 소비는 계속 진행 (단일과 동일)
            self._record_batch_outcome(task, "empty")
            self._run_levels.append("err")
            self._mark_schedule_done(task, total=0)
            self._log_collection_done()
            return

        dash.mark_result_displayed()
        try:
            mon.preprocess(task)
            level, problems = self._finish_collected(
                task, summary, mon,
                use_fixed_rules=use_fixed_refine_rules, silent=is_unattended,
                open_save_path=task.get("job") != SELECT_JOB,
            )
            self.stats_page.reload()
        except Exception as e:
            level, problems = self._log_post_process_error(e)
        self._run_levels.append(level)
        if level == "err":
            self._broadcast_blueprint_status(seq_no, "failed")

        dash._update_step_ui(0)

        self._record_batch_outcome(task, {"ok": "success", "warn": "warned", "err": "empty"}[level])
        self._mark_schedule_done(task, total=summary.get("total", 0))

        # 수동 실행·선택 수집: 완료되는 즉시 모니터링 화면으로. 전체 수집: 마지막
        # 순번이 끝난 뒤에만(대기 큐가 비었을 때) 마지막 블루프린트의 모니터링
        # 화면으로 전환.
        if task.get("job") in IMMEDIATE_MONITOR_JOBS:
            self._show_monitor_for(seq_no)
        elif task.get("job") == BATCH_JOB and not self._pending_queue:
            # 전체 수집은 마지막으로 끝난 블루프린트가 아니라 목록상 첫 번째
            # 수집 대상의 정제 화면에서 시작한다.
            self._show_monitor_for(BlueprintStorage().list_seq_nos()[0])

        self._log_collection_done(problems)

    def _show_monitor_for(self, seq_no) -> None:
        """해당 블루프린트를 활성화하고 데이터 정제(nav 1) 화면을 표시합니다."""
        self._activate_blueprint(seq_no)
        self._activate_nav_page(NAV_REFINE)
        self._get_or_create_bundle(seq_no).monitor_page.tab_widget.setCurrentIndex(0)
