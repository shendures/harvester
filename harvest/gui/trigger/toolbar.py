# trigger/toolbar.py
# GlobalToolbarSingle의 버튼·시그널 콜백 메서드(GlobalToolbarTriggers).

from copy import deepcopy

from PyQt6.QtWidgets import QApplication, QMainWindow

from harvest.core.conf import BlueprintStorage

from .common import (
    store, ACCENT, ACCENT_HOVER, _apply_task_settings, _reset_pages,
    _after_delay_unless_cancelled, _log as _log_common, _stop_btn_qss,
    parts, TEXT_PRIMARY, _build_modal_dialog, _build_dialog_button_row,
    _build_keyword_field, _read_keywords,
    _warn_empty_keyword_fields, _warn_missing_keyword,
)


class GlobalToolbarTriggers:
    """GlobalToolbarSingle의 버튼·시그널 콜백 메서드"""

    def _copy_url(self):
        """URL을 클립보드에 복사하고 입력창의 텍스트를 전체 선택합니다."""
        QApplication.clipboard().setText(self.url_input.text())
        self.url_input.setFocus()
        self.url_input.selectAll()

    def _open_output_settings(self):
        """추출 설정 버튼 클릭 시 호출 — 활성 블루프린트의 모니터링 페이지가 가진 저장 설정 다이얼로그를 연다"""
        if self.monitor_page is None:
            return
        self.monitor_page._open_output_settings_dialog()

    def _open_keyword_settings(self):
        """키워드 설정 버튼 클릭 — 입력한 키워드를 활성 블루프린트에 저장한다."""
        blueprint = BlueprintStorage().read()
        dlg, vl = _build_modal_dialog(self, "키워드 설정", 500, spacing=10)
        vl.addWidget(parts.make_label("키워드 설정", TEXT_PRIMARY, 13, True))
        field, edits = _build_keyword_field(blueprint)
        vl.addWidget(field)

        def _apply():
            if _warn_empty_keyword_fields(dlg, blueprint.get("callback_url"), edits):
                return
            BlueprintStorage().update_settings(blueprint.get("seq_no"), keywords=_read_keywords(edits))
            dlg.accept()

        apply_btn = parts.action_btn("적용")
        apply_btn.clicked.connect(_apply)
        cancel_btn = parts.outline_btn("취소")
        cancel_btn.clicked.connect(dlg.reject)
        vl.addLayout(_build_dialog_button_row(apply_btn, cancel_btn))
        dlg.adjustSize()
        dlg.exec()

    def _save_inline_keyword(self):
        """URL 옆 키워드 입력칸의 값을 활성 블루프린트에 저장한다."""
        if self._keyword_edits:
            BlueprintStorage().update_settings(
                BlueprintStorage().read().get("seq_no"), keywords=_read_keywords(self._keyword_edits))

    def _toggle_run(self):
        """시작/중지 버튼 클릭 시 호출"""
        if not self._running:
            # 이전 수집 결과를 지우기 전에 검사한다.
            self._save_inline_keyword()
            if _warn_missing_keyword(self, [BlueprintStorage().read()]):
                return
            self._start_cancelled = False

            self._set_step_ui(0)

            store.clear_rows()
            _reset_pages(self.dashboard, self.monitor_page)

            self.set_running(True)
            QApplication.processEvents()
            _after_delay_unless_cancelled(lambda: self._start_cancelled, self._step_to_setting)
        else:
            self._start_cancelled = True
            self.stop_requested.emit()
            self.set_running(False)
            self._set_step_ui(0)
            self._full_reset()

    def _step_to_setting(self):
        """[단계 1: 수집 세팅] 처리"""
        if self._start_cancelled:
            return

        if self.dashboard is None or self.session_page is None or self.monitor_page is None:
            self._log("err", "페이지 초기화 미완료 — 잠시 후 재시도 필요")
            self._set_step_ui(0)
            self.set_running(False)
            return

        self._set_step_ui(1)

        QApplication.processEvents()

        _after_delay_unless_cancelled(lambda: self._start_cancelled, self._actual_start)

    def _actual_start(self):
        """[단계 2: 데이터 수집] 실제 시작"""
        if self._start_cancelled:
            return

        try:
            dashboard_page = self.dashboard
            session_page   = self.session_page
            monitor_page   = self.monitor_page

            if dashboard_page is None or session_page is None or monitor_page is None:
                raise RuntimeError("페이지 인스턴스가 주입되지 않았습니다.")

            request_info = BlueprintStorage().read()

            collect = {
                "delay": dashboard_page.delay_spin.value(),
                "threads": dashboard_page.thread_spin.value(),
                "timeout": dashboard_page.timeout_spin.value(),
                "retry": dashboard_page.retry_spin.value(),
                "auto_save": dashboard_page.auto_save_chk.isChecked(),
                "auto_save_source": (
                    "refined" if dashboard_page.auto_src_ref_btn.isChecked() else "raw"
                ),
            }
            if dashboard_page.show_browser_chk is not None:
                collect["show_browser"] = dashboard_page.show_browser_chk.isChecked()
            # 단일 레이아웃은 다중처럼 별도 "적용" 버튼이 없으므로, 수집 설정 카드의
            # 값을 실제로 확정 짓는 "시작" 클릭 시점에 블루프린트에 영속화한다 —
            # 실행 중에는 마지막으로 수집에 쓰인 값이 유지된다(다음 시작 때 초기화).
            BlueprintStorage().update_settings(request_info.get("seq_no"), collect_settings=collect)

            self.task.update(deepcopy(request_info))
            _apply_task_settings(
                self.task, collect=collect, session_page=session_page,
                monitor_page=monitor_page, auth_page=self.auth_page,
                job_name="수동 실행",
            )
            self.start_requested.emit(self.task)

        except Exception as e:
            self._log("err", f"설정 로드 실패: {e}")
            self.set_running(False)
            self._set_step_ui(0)

    def _full_reset(self):
        """중지 버튼 클릭 시 호출 — 수집 데이터와 대시보드·모니터링 UI를 초기화합니다. 통계 이력은 유지합니다."""

        store.clear_rows()

        _reset_pages(self.dashboard, self.monitor_page)

    def set_running(self, v: bool):
        self._running = v
        self._style_run_btn(v)
        self.running_changed.emit(v)

    def _style_run_btn(self, running: bool):
        if running:
            self.run_btn.setText("⬛  중지")
            self.run_btn.setStyleSheet(_stop_btn_qss())
        else:
            self.run_btn.setText("▶  수집 실행")
            self.run_btn.setStyleSheet(f"""
                QPushButton{{background:{ACCENT};color:white;border:none;border-radius:6px;
                padding:6px 14px;font-size:13px;font-weight:bold;}}
                QPushButton:hover{{background:{ACCENT_HOVER};}}""")

    def _log(self, level: str, message: str) -> None:
        """log_manager가 준비된 경우에만 로그를 출력합니다."""
        _log_common(self, level, message)

    def _main_window(self):
        """부모 위젯을 순회하여 MainWindowSingle 인스턴스를 반환합니다. 없으면 None."""

        w = self.parent()
        while w is not None:
            if isinstance(w, QMainWindow):
                return w
            w = w.parent()
        return None

    def _set_step_ui(self, step: int) -> None:
        mw = self._main_window()
        if mw is not None:
            mw.dashboard._update_step_ui(step)

    def set_pages(self, dashboard=None, monitor_page=None,
                  session_page=None, auth_page=None) -> None:
        """MainWindowSingle 초기화 후 실제 페이지 인스턴스를 주입합니다."""
        if dashboard    is not None:
            self.dashboard    = dashboard
        if monitor_page is not None:
            self.monitor_page = monitor_page
        if session_page is not None:
            self.session_page = session_page
        if auth_page    is not None:
            self.auth_page    = auth_page
