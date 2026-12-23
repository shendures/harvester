# trigger/monitor.py
# MonitorPageSingle의 필터·상세·추출·다이얼로그 메서드(MonitorPageTriggers).

import io
import os
import csv
import json
import sys
import logging
import subprocess

from PyQt6.QtWidgets import (
    QMessageBox, QVBoxLayout, QHBoxLayout, QCheckBox, QWidget,
    QTableWidgetItem, QGridLayout, QStackedWidget, QSizePolicy, QScrollArea,
    QAbstractItemView, QSystemTrayIcon,
)
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor

from harvest.core import db_conn
from harvest.core import utility
from harvest.core import customized_settings
from harvest.core.conf import get_spider_mode, BlueprintStorage
from harvest.gui.style import TagButton, Divider, apply_render_safety_limits
from harvest.core.preprocess import DataRefiner, RefineStats, load_custom_rule, custom_rule_exists

from .common import (
    parts, ACCENT_LIGHT, TEXT_PRIMARY, TEXT_SECONDARY,
    TEXT_MUTED, GREEN, AMBER, RED, ROW_ORIGIN_ROLE,
    _normalize_save_type, _get_log_manager, _get_tray_manager, _boxed_panel_qss,
    _build_output_file_page, _build_output_db_page,
    _build_collect_settings_fields, _build_keyword_field, _read_keywords, _warn_empty_keyword_fields, _build_modal_dialog, _build_dialog_button_row, _wire_output_mode_toggle,
    _warn_custom_rule_missing as _common_warn_custom_rule_missing,
    _handle_custom_rule_toggle, _set_custom_rule_row_visible,
)

logger = logging.getLogger(__name__)


def _make_cell_item(val) -> QTableWidgetItem:
    """값이 숫자면 DisplayRole로, 아니면 텍스트로 QTableWidgetItem을 만든다
    (숫자는 정렬 시 문자열이 아닌 값으로 비교되도록 setData를 사용).
    전경색/배경색은 호출 측이 필요에 따라 이어서 설정한다."""
    item = QTableWidgetItem()
    if isinstance(val, (int, float)):
        item.setData(Qt.ItemDataRole.DisplayRole, val)
    else:
        item.setText(str(val) if val is not None else "—")
    return item


def _next_available_name(base_name: str, suffix_fmt: str, exists) -> str:
    """base_name이 이미 존재하면(exists) suffix_fmt(예: "{base} ({count})")로
    접미사를 붙여가며 존재하지 않는 이름을 찾을 때까지 반복합니다.
    CSV/JSON 파일명, DB 테이블명의 "새로 만들기(중복 회피)" 저장 경로가 공유합니다."""
    if not exists(base_name):
        return base_name
    count = 1
    while True:
        candidate = suffix_fmt.format(base=base_name, count=count)
        if not exists(candidate):
            return candidate
        count += 1


def _apply_table_search_filter(table, search_box, count_lbl) -> None:
    """search_box의 키워드로 각 행의 표시 여부를 정하고, 보이는 행 수를
    count_lbl에 반영한다. 수집 결과/정제 결과/비교 탭 검색 필터가 동일한
    패턴을 공유한다. 이 테이블들은 자체 검색창이 있어 컬럼별 필터(깔때기
    아이콘)를 꺼 뒀으므로(EqualSpacingTable.disable_column_filters) 키워드
    매칭만으로 표시 여부가 정해진다. table.columnFiltersChanged에 연결해
    두면(호출부 참고) 정렬 직후에도 이 함수가 다시 실행되어, 정렬로 인해
    검색 결과가 풀리지 않는다."""
    keyword = search_box.search_text().lower().strip()
    visible = 0
    for r in range(table.rowCount()):
        show = not keyword or any(
            table.item(r, c) and keyword in table.item(r, c).text().lower()
            for c in range(table.columnCount())
        )
        table.setRowHidden(r, not show)
        if show:
            visible += 1
    count_lbl.setText(f"{visible} rows")


def _header_columns(table) -> list:
    """NO 열을 뺀 테이블 헤더 이름 — 화면에 그려진 열 순서 그대로다."""
    return [table.horizontalHeaderItem(i).text() for i in range(1, table.columnCount())]


class MonitorPageTriggers:
    """MonitorPageSingle의 필터·상세·추출·다이얼로그 메서드"""

    def _result_columns(self, rows=None) -> list:
        """items에 컬럼 지정이 없으면(root만) 수집 데이터의 키를 컬럼으로 쓴다."""
        return self._get_result_columns() or list(dict.fromkeys(
            key for entry in (rows or self._collected_data) if isinstance(entry, dict) for key in entry))

    def _add_realtime_row(self, row: dict):
        self._all_rows.append(row)
        resp = row.get("resp_info", {})
        data = resp.get("data", [])
        if not isinstance(data, list) or not data:
            return
        # 뒤 응답에서 처음 나온 필드는 오른쪽에 열을 덧붙인다 — 기존 열 순서는 그대로다
        columns = list(dict.fromkeys(_header_columns(self.result_table) + self._result_columns(data)))
        if self.result_table.columnCount() != len(columns) + 1:
            self.result_table.setColumnCount(len(columns) + 1)
            self.result_table.setHorizontalHeaderLabels(["NO"] + columns)

        # 중복 감지용 키 집합은 self._existing_keys에 증분 유지(매 호출마다 재구축하지 않음)
        for entry in data:
            if not isinstance(entry, dict):
                continue
            # 없는 필드는 키에서 빼야, 열이 늘어난 뒤에도 앞서 본 행이 중복으로 잡힌다
            entry_key = str([(c, str(entry[c])) for c in columns if c in entry])
            is_dup = entry_key in self._existing_keys
            is_empty_row = all(
                entry.get(c) in (None, "", "null", "None")
                for c in columns
            )
            self._collected_data.append(entry)
            self._existing_keys.add(entry_key)
            if is_dup:
                self._dup_rows += 1
            if is_empty_row:
                self._empty_rows += 1

            current_row = self.result_table.rowCount()
            self.result_table.insertRow(current_row)

            if is_dup:
                row_bg = QColor(RED).darker(180)
            elif is_empty_row:
                row_bg = QColor(AMBER).darker(220)
            else:
                row_bg = QColor(0, 0, 0, 0)

            no_item = QTableWidgetItem()
            no_item.setData(Qt.ItemDataRole.DisplayRole, current_row)
            no_item.setForeground(QColor(TEXT_MUTED))
            if row_bg.alpha() > 0:
                no_item.setBackground(row_bg)
            self.result_table.setItem(current_row, 0, no_item)

            for col_idx, col_name in enumerate(columns, start=1):
                val = entry.get(col_name, "—")
                item = _make_cell_item(val)
                item.setForeground(QColor(TEXT_PRIMARY))
                if row_bg.alpha() > 0:
                    item.setBackground(row_bg)
                self.result_table.setItem(current_row, col_idx, item)

        self.count_lbl.setText(f"{self.result_table.rowCount()} rows")
        self._update_summary_cards()

    def _update_summary_cards(self):
        """Raw 탭 요약 카드: 전체 / 정상 / 전체 null / 중복 집계.

        중복·빈행 여부는 _add_realtime_row가 행 추가 시점에 이미 판정해
        self._dup_rows/self._empty_rows에 증분 반영해 두므로, 여기서는
        self._collected_data를 다시 훑지 않고 그 값을 그대로 반영한다."""
        total = len(self._collected_data)
        normal = total - self._empty_rows - self._dup_rows
        self.sum_total.update_value(total)
        self.sum_ok.update_value(max(normal, 0))
        self.sum_err.update_value(self._empty_rows)
        self.sum_warn.update_value(self._dup_rows)

    def _apply_filter(self):
        """수집 결과 탭 검색 필터. result_table.columnFiltersChanged에도 연결돼
        있어(layout/single/monitor.py) 정렬 직후에도 다시 실행된다."""
        _apply_table_search_filter(self.result_table, self.search_box, self.count_lbl)

    def _apply_refined_filter(self):
        """정제 결과 탭 검색 필터. refined_table.columnFiltersChanged에도
        연결돼 있어(layout/single/monitor.py) 정렬 직후에도 다시 실행된다."""
        _apply_table_search_filter(
            self.refined_table, self.refined_search_box, self.refined_count_lbl
        )

    def _apply_compare_filter(self):
        """Before/After 비교 탭 검색 필터. 두 테이블 모두 columnFiltersChanged에
        연결돼 있어(layout/single/monitor.py) 정렬 직후에도 다시 실행된다."""
        for table, count_lbl in (
            (self.cmp_raw_table, self.cmp_raw_count),
            (self.cmp_ref_table, self.cmp_ref_count),
        ):
            _apply_table_search_filter(table, self.cmp_search_box, count_lbl)

    def _on_monitor_tab_changed(self, index: int):
        """
        "② 정제 규칙 설정" 탭(index=1)에 들어올 때마다 needs_cleaning(블루프린트가
        DB에서 내려주는 "정제 필요" 플래그)과 refine/{seq_no}.py 존재 여부를
        함께 확인해 "커스텀 정제 규칙 적용" 체크박스를 무조건 재설정합니다
        (경고창은 띄우지 않고 조용히 맞춥니다):

        - needs_cleaning=True AND 스크립트 있음 → 체크(활성화).
        - needs_cleaning=False → 체크 해제(비활성화)
          (스크립트 존재 여부는 보지 않음 — pass/fail을 가르는 STEP 01).
        - needs_cleaning=True인데 스크립트 없음 → 체크 해제(비활성화)
          (STEP 01 통과 후 STEP 02에서 탈락).

        경고창("정제 규칙 없음")은 오직 사용자가 체크박스를 직접 켜려고
        시도할 때만(_on_custom_rule_toggled → _handle_custom_rule_toggle) 뜬다
        — 탭 진입/재진입은 그 조건과 무관하다.

        체크박스는 blockSignals로 감싸 setChecked한다 — 그냥 setChecked를
        부르면 stateChanged가 _on_custom_rule_toggled → _handle_custom_rule_toggle로
        이어지며 그 안에서 (스크립트 존재 여부만으로) 별도 경고를 다시 띄워
        중복 팝업이 뜬다.

        seq_no는 _current_task가 아니라 _active_blueprint_info()에서 읽는다 —
        수집을 아직 한 번도 안 돌린 시점에도(=_current_task가 비어 있어도)
        이 블루프린트 고유의 값을 즉시 알 수 있어야, 처음 탭을 열었을 때도
        정상적으로 동작한다.
        """
        if index != 1:
            return

        seq_no = self._active_blueprint_info().get("seq_no")
        # 정제 스크립트 파일이 있을 때만 "커스텀 정제 규칙 적용" 행을 보여 준다
        _set_custom_rule_row_visible(self._rule_checkboxes, bool(seq_no) and custom_rule_exists(seq_no))
        if not seq_no:
            return

        needs_cleaning = bool(self._active_blueprint_info().get("needs_cleaning"))
        exists = custom_rule_exists(seq_no) if needs_cleaning else False
        should_enable = needs_cleaning and exists

        cb = self._rule_checkboxes.get("custom_rule")
        if cb is not None:
            cb.blockSignals(True)
            cb.setChecked(should_enable)
            cb.blockSignals(False)

    def _warn_custom_rule_missing(self, seq_no) -> None:
        """"커스텀 정제 규칙 적용"에 필요한 refine/{seq_no}.py 정제 스크립트가
        없는 상태에서 사용자가 체크박스를 직접 켜려고 시도할 때
        (_on_custom_rule_toggled) 띄우는 경고. 문구 자체는 trigger/common.py에
        있다 — 스케줄 등록 다이얼로그(trigger/scheduler.py)도 그 함수를 그대로
        재사용한다(이 메서드는 self._active_blueprint_info()로 title을 얻어
        전달만 함)."""
        title = self._active_blueprint_info().get("title") or seq_no
        _common_warn_custom_rule_missing(self, title)

    def _on_custom_rule_toggled(self, state):
        """"커스텀 정제 규칙 적용"(②) 체크박스의 stateChanged 핸들러 — 실제
        검증/자동 연동 로직은 trigger/common.py의 _handle_custom_rule_toggle이
        전담하며(스케줄 등록 다이얼로그와 공유), 여기서는 seq_no와 경고 콜백만
        이 클래스의 컨텍스트(_active_blueprint_info/_rule_checkboxes)로
        채워 넘긴다. fill_null(⑥, 결측값 치환)은 자동 연동 대상에서 제외된다
        (2026-07-17, 사용자 요청 — 커스텀 규칙이 정규화한 데이터라도 결측값
        치환 여부는 별도로 판단해야 한다는 판단).
        """
        seq_no = self._active_blueprint_info().get("seq_no")
        _handle_custom_rule_toggle(
            state, seq_no, self._rule_checkboxes,
            lambda: self._warn_custom_rule_missing(seq_no),
        )

    def _run_refine(
        self,
        rules_override: dict[str, bool] | None = None,
        skip_ui_update: bool = False,
        fill_value_override: str | None = None,
    ):
        """
        규칙 탭의 체크박스 상태를 읽어 DataRefiner를 구성하고 정제를 실행합니다.
        preprocess.DataRefiner가 실제 정제 로직을 전담합니다.

        rules_override: 전달되면 체크박스 상태 대신 이 규칙 dict를 그대로 사용합니다
            (스케줄 자동 저장 등 — 실행 시점의 화면 상태에 의존하지 않도록 고정 규칙을
            적용할 때 사용. 체크박스·제외 컬럼 등 화면 상태는 전혀 읽지 않음).
        skip_ui_update: True면 정제 결과 테이블/요약/비교 탭 갱신과 탭 자동 전환을
            건너뜁니다 (무인 실행 중 화면을 건드리지 않기 위함).
        fill_value_override: rules_override와 함께 전달되는 null 치환값(⑥fill_null).
            None이면(rules_override 경로에서) 빈 값을 사용합니다. rules_override가
            None일 때는(수동 실행) 무시되고 화면 입력값(fill_null_input)이 사용됩니다.

        Returns:
            로그 플래그 — "ok"(계획대로 정제), "warn"(일부 미적용·0행·데이터 없음), "err"(정제 실패).
        """
        lm = _get_log_manager(self)

        if not self._collected_data:
            if skip_ui_update:
                # 무인 실행 중 블로킹 모달 방지 — 로그만 남기고 조용히 스킵 (이슈 ⑱)
                if lm:
                    lm.append_log("warn", "무인 실행 — 수집 데이터 없음, 정제 건너뜀")
            else:
                QMessageBox.warning(self, "정제 불가", "수집된 데이터가 없습니다.\n수집을 먼저 실행해 주세요.")
            return "warn"

        if rules_override is not None:
            active_rules  = dict(rules_override)
            drop_columns  = []
            fill_value    = fill_value_override if fill_value_override is not None else ""
        else:
            for key, cb in self._rule_checkboxes.items():
                self._refine_rules[key] = cb.isChecked()

            # 제외 컬럼 — "제외 필드 지정" 다이얼로그의 적용 시 self._drop_column_names에
            # 이미 반영되어 있으므로 여기서는 그대로 사용

            # null 치환값 파싱 (입력창 기본값은 빈 문자열 — 비워두면 빈 값으로 치환)
            raw_fill = getattr(self, 'fill_null_input', None)
            if raw_fill is not None:
                self._fill_null_value = raw_fill.text()

            active_rules = self._refine_rules
            drop_columns = self._drop_column_names
            fill_value   = self._fill_null_value

        # seq_no/needs_cleaning은 현재 수집(task)에 귀속된 값이라 수집마다 다름
        seq_no         = self._current_task.get("seq_no")
        needs_cleaning = self._current_task.get("needs_cleaning", False)
        custom_rule_fn = None
        custom_rule_missing = False

        if needs_cleaning and seq_no:
            custom_rule_fn, custom_rule_missing = self._prepare_custom_rule(
                seq_no, bool(active_rules.get("custom_rule")), lm)

        refiner = DataRefiner(
            rules        = active_rules,
            drop_columns = drop_columns,
            custom_rule  = custom_rule_fn,
            fill_value   = fill_value,
        )
        try:
            refined, stats = refiner.run(self._collected_data)
        except (TypeError, ValueError) as e:
            logger.error("[monitor] 정제 실행 실패: %s", e)
            if lm:
                lm.append_log("err", "정제 불가 데이터 존재 — 정제 미완료 (원본 데이터 유지)")
            if not skip_ui_update:
                QMessageBox.critical(self, "정제 오류", f"정제 중 오류가 발생했습니다.\n\n{e}")
            return "err"

        self._refined_data = refined

        custom_rule_note = ""
        if stats.custom_rule_applied:
            custom_rule_note = ", 사용자 정의 규칙 적용됨"
        elif stats.custom_rule_error:
            custom_rule_missing = True
            logger.error("[monitor] 사용자 정의 정제 규칙 실행 실패 (seq_no=%s): %s", seq_no, stats.custom_rule_error)
            if lm:
                lm.append_log(
                    "err",
                    f"이 수집 대상의 전용 정제 규칙 실행 오류({stats.custom_rule_error}) — "
                    "해당 규칙 제외 후 나머지 정제만 적용"
                )

        if not skip_ui_update:
            self._populate_refined_table(refined)
            self._update_refined_summary(stats)
            self._update_compare_tab(self._collected_data, refined, stats)

            self.tab_widget.setCurrentIndex(2)

        if custom_rule_missing:
            level, headline = "warn", "정제 부분 완료 (사용자 정의 규칙 미적용)"
        elif not refined:
            level, headline = "warn", "정제 결과 0행"
        else:
            level, headline = "ok", "정제 완료"
        if lm:
            lm.append_log(
                level,
                f"{headline} — Raw {stats.raw_count}행 → 정제 후 {stats.refined_count}행 "
                f"(제거 {stats.removed}행, 치환 {stats.filled}건, 정제율 {stats.refine_rate}"
                f"{custom_rule_note})"
            )
        return level

    def _prepare_custom_rule(self, seq_no, enabled: bool, lm) -> tuple:
        """전용 정제 규칙을 불러온다.

        Returns:
            (규칙 함수 또는 None, 적용했어야 하는데 못 했으면 True). 파일이 있는데 사용자가
            규칙을 꺼 둔 경우는 의도한 선택이므로 (None, False)다.
        """
        if not enabled and custom_rule_exists(seq_no):
            return None, False
        try:
            rule = load_custom_rule(seq_no)
        except Exception as e:
            logger.error("[monitor] 사용자 정의 정제 규칙 로드 실패 (seq_no=%s): %s", seq_no, e)
            if lm:
                lm.append_log("err", f"이 수집 대상의 전용 정제 규칙 로드 실패({type(e).__name__}: {e}) — 기본 규칙만 적용")
            return None, True
        if rule is None and lm:
            lm.append_log("warn", "이 수집 대상의 전용 정제 규칙 없음 — 기본 규칙만 적용")
        return rule, rule is None

    def _persist_refine_settings(self):
        """"정제 규칙 설정" 탭의 체크박스/입력값을 블루프린트에 영속화한다 —
        출력 설정(_open_output_settings_dialog)과 동일하게 BlueprintStorage에
        저장해 실행 중 이 수집 대상에 유지되게 한다(다음 시작 때 초기화).
        custom_rule은 탭 진입마다 needs_cleaning/스크립트 존재 여부로 항상
        재계산되므로(_on_monitor_tab_changed) 저장 대상에서 제외한다."""
        seq_no = self._active_blueprint_info().get("seq_no")
        if not seq_no:
            return
        refine_settings = {
            key: cb.isChecked()
            for key, cb in self._rule_checkboxes.items()
            if key != "custom_rule"
        }
        refine_settings["fill_null_value"] = self.fill_null_input.text()
        refine_settings["drop_column_names"] = self._drop_column_names
        BlueprintStorage().update_settings(seq_no, refine_settings=refine_settings)

    def _update_drop_columns_summary(self):
        n = len(self._drop_column_names)
        self.drop_columns_summary_lbl.setText(f"{n}개 필드 제외 중" if n else "제외 필드 없음")

    def _has_collected_data_or_warn(self) -> bool:
        """self._collected_data가 있으면 True, 없으면 경고를 띄우고 False를 반환합니다.

        "제외 필드 지정" 체크박스 활성화 시(layout/single/monitor.py)와 "⚙ 필드 선택" 버튼
        클릭 시(_open_drop_columns_dialog) 양쪽에서 공유하는 헬퍼입니다.
        """
        if self._collected_data:
            return True
        QMessageBox.warning(
            self, "필드 선택 불가",
            "수집된 데이터가 없습니다.\n수집을 먼저 진행한 후 필드를 선택해 주세요."
        )
        return False

    def _open_drop_columns_dialog(self):
        """제외할 필드를 선택하는 별도 Dialog — 필드 수십 개도 그리드+스크롤로 대응.

        체크 상태의 source of truth는 self._drop_column_names(list[str])이며,
        이 다이얼로그의 버튼은 열 때마다 새로 만들어 그 값으로 초기화하고
        [적용] 시에만 다시 self._drop_column_names에 반영합니다 — 다이얼로그를
        닫아도(취소) 값이 유지되도록.
        """
        if not self._has_collected_data_or_warn():
            return

        dlg, vl = _build_modal_dialog(self, "제외 필드 선택", 420)

        title_row = QHBoxLayout()
        title_row.addWidget(parts.make_label("제외 필드 선택", TEXT_PRIMARY, 14, True))
        title_row.addStretch()
        vl.addLayout(title_row)
        vl.addSpacing(10)
        vl.addWidget(Divider())
        vl.addSpacing(14)

        vl.addWidget(parts.make_label("추출 결과에서 제외할 필드를 선택하세요.", TEXT_MUTED, 11))
        vl.addSpacing(10)

        field_names = self._result_columns()
        field_buttons: dict[str, TagButton] = {}

        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(8, 8, 8, 8)
        grid.setSpacing(6)

        if field_names:
            cols = 4
            for i, field in enumerate(field_names):
                btn = TagButton(field)
                btn.setChecked(field in self._drop_column_names)
                field_buttons[field] = btn
                grid.addWidget(btn, i // cols, i % cols)
        else:
            grid.addWidget(parts.make_label("설정된 필드가 없습니다.", TEXT_MUTED, 11), 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(200)
        scroll.setStyleSheet(_boxed_panel_qss(selector="QScrollArea"))
        scroll.setWidget(container)
        vl.addWidget(scroll)
        vl.addSpacing(16)
        vl.addWidget(Divider())
        vl.addSpacing(12)

        def _apply():
            self._drop_column_names = [name for name, btn in field_buttons.items() if btn.isChecked()]
            self._update_drop_columns_summary()
            self._persist_refine_settings()
            dlg.accept()

        apply_btn = parts.action_btn("적용")
        apply_btn.clicked.connect(_apply)
        cancel_btn = parts.outline_btn("취소")
        cancel_btn.clicked.connect(dlg.reject)
        vl.addLayout(_build_dialog_button_row(apply_btn, cancel_btn))

        dlg.adjustSize()
        dlg.exec()

    def _populate_refined_table(self, data: list):
        """정제 결과 탭 테이블에 데이터 채우기"""
        columns = self._result_columns(data)
        if self._refine_rules.get("drop_columns") and self._drop_column_names:
            columns = [c for c in columns if c not in self._drop_column_names]
        self.refined_table.setRowCount(0)
        self.refined_table.setColumnCount(len(columns) + 1)
        self.refined_table.setHorizontalHeaderLabels(["NO"] + columns)
        for row_idx, entry in enumerate(data):
            self.refined_table.insertRow(row_idx)
            no_item = QTableWidgetItem()
            no_item.setData(Qt.ItemDataRole.DisplayRole, row_idx + 1)
            no_item.setForeground(QColor(TEXT_MUTED))
            self.refined_table.setItem(row_idx, 0, no_item)
            for col_idx, col_name in enumerate(columns, start=1):
                val = entry.get(col_name, "—")
                item = _make_cell_item(val)
                item.setForeground(QColor(TEXT_PRIMARY))
                self.refined_table.setItem(row_idx, col_idx, item)
        self.refined_count_lbl.setText(f"{len(data)} rows")

    def _update_refined_summary(self, stats: RefineStats):
        """정제 결과 탭 요약 카드 갱신 (RefineStats 객체 수신)"""
        self.ref_total.update_value(stats.refined_count)
        self.ref_removed.update_value(stats.removed)
        self.ref_filled.update_value(stats.filled)
        self.ref_rate.update_value(stats.refine_rate)

    def _update_compare_tab(self, raw_data: list, refined_data: list, stats=None):
        """비교 탭 Raw / Refined 테이블 및 요약 카드 갱신.

        stats(RefineStats)가 주어지면 삭제된 Raw 행은 빨간 음영,
        값이 변경된 Refined 행만 초록 음영으로 표시됩니다.
        """
        CLR_DEL_FG = QColor(RED)
        CLR_REF_FG = QColor(GREEN)

        deleted_set      = set(stats.deleted_indices) if stats else set()
        modified_rows_set = set(stats.modified_rows)  if stats else set()

        columns = self._result_columns(raw_data)
        ref_columns = (
            [c for c in columns if c not in self._drop_column_names]
            if self._refine_rules.get("drop_columns") and self._drop_column_names
            else columns
        )

        self.cmp_raw_table.setRowCount(0)
        self.cmp_raw_table.setColumnCount(len(columns) + 1)
        self.cmp_raw_table.setHorizontalHeaderLabels(["NO"] + columns)
        for row_idx, entry in enumerate(raw_data):
            self.cmp_raw_table.insertRow(row_idx)
            is_deleted = row_idx in deleted_set

            no_item = QTableWidgetItem()
            no_item.setData(Qt.ItemDataRole.DisplayRole, row_idx + 1)
            no_item.setForeground(QColor(TEXT_MUTED))
            no_item.setData(ROW_ORIGIN_ROLE, row_idx)  # raw_data를 그대로 enumerate하므로 row_idx가 곧 원본 인덱스
            self.cmp_raw_table.setItem(row_idx, 0, no_item)

            for col_idx, col_name in enumerate(columns, start=1):
                val  = entry.get(col_name, "—")
                item = _make_cell_item(val)
                if is_deleted:
                    item.setForeground(CLR_DEL_FG)
                else:
                    item.setForeground(QColor(TEXT_PRIMARY))
                self.cmp_raw_table.setItem(row_idx, col_idx, item)
        self.cmp_raw_count.setText(f"{len(raw_data)} rows")

        self.cmp_ref_table.setRowCount(0)
        self.cmp_ref_table.setColumnCount(len(ref_columns) + 1)
        self.cmp_ref_table.setHorizontalHeaderLabels(["NO"] + ref_columns)
        for row_idx, entry in enumerate(refined_data):
            self.cmp_ref_table.insertRow(row_idx)
            is_modified = row_idx in modified_rows_set
            # stats가 없거나 orig_indices가 비어 있으면(정제 전 등) row_idx를
            # 그대로 원본 인덱스로 취급 — 이 경우 Raw/정제 행 수가 같다는
            # 전제이므로 어차피 어긋날 상황이 아니다.
            orig_idx = (
                stats.orig_indices[row_idx]
                if stats and row_idx < len(stats.orig_indices)
                else row_idx
            )

            no_item = QTableWidgetItem()
            no_item.setData(Qt.ItemDataRole.DisplayRole, row_idx + 1)
            no_item.setForeground(QColor(TEXT_MUTED))
            # 팝업(layout/single/monitor.py의 _apply_refined_text_color)이 글자색을
            # 보고 "정제됨"을 역추론하지 않고 이 값을 그대로 읽도록 명시적으로
            # 저장해 둔다 — 화면 표시 방식(색)과 데이터(정제 여부)를 분리.
            no_item.setData(Qt.ItemDataRole.UserRole, is_modified)
            no_item.setData(ROW_ORIGIN_ROLE, orig_idx)
            self.cmp_ref_table.setItem(row_idx, 0, no_item)

            for col_idx, col_name in enumerate(ref_columns, start=1):
                val  = entry.get(col_name, "—")
                item = _make_cell_item(val)
                if is_modified:
                    item.setForeground(CLR_REF_FG)
                else:
                    item.setForeground(QColor(TEXT_PRIMARY))
                item.setData(Qt.ItemDataRole.UserRole, is_modified)
                self.cmp_ref_table.setItem(row_idx, col_idx, item)
        self.cmp_ref_count.setText(f"{len(refined_data)} rows")

        raw_total = len(raw_data)
        ref_total = len(refined_data)
        removed   = raw_total - ref_total
        rate = f"{ref_total / raw_total * 100:.1f}%" if raw_total else "—"
        self.cmp_raw_total.update_value(raw_total)
        self.cmp_ref_total.update_value(ref_total)
        self.cmp_removed.update_value(removed)
        self.cmp_rate.update_value(rate)

    def _sync_cmp_vscroll(self, target, value):
        """비교 탭 좌우 테이블의 세로 스크롤 위치를 동기화합니다 (이미 같은 값이면
        손대지 않아 피드백 루프를 방지)."""
        if target.verticalScrollBar().value() == value:
            return
        target.verticalScrollBar().setValue(value)

    def _link_vscroll_group(self, tables: list) -> None:
        """여러 테이블의 세로 스크롤을 하나의 그룹으로 묶어, 그중 하나를
        움직이면 나머지 전부가 같은 위치로 따라 움직이게 한다(원본 Raw/정제
        비교 카드 + 팝업 Raw/정제 테이블처럼 개수가 2개보다 많아져도 동작).
        _sync_cmp_vscroll의 "이미 같은 값이면 손대지 않는다" 가드를 그대로
        재사용하므로, 같은 쌍이 여러 번 연결돼도(예: 팝업을 열 때마다) 재귀나
        무한 루프 없이 안전하다."""
        for table in tables:
            others = [t for t in tables if t is not table]
            # targets를 기본 인자로 묶어야 한다 — 클로저로 그냥 참조하면 파이썬의
            # late binding 때문에 모든 람다가 루프의 마지막 table의 others를
            # 공유해버린다.
            table.verticalScrollBar().valueChanged.connect(
                lambda value, targets=others: [
                    self._sync_cmp_vscroll(t, value) for t in targets
                ]
            )

    def _sync_cmp_sort(self, source, target, logical_index, order):
        """비교 탭 좌우 테이블의 정렬을 같은 컬럼명·방향(정렬 해제 포함)으로
        동기화합니다.

        Raw/Refined는 행 수·컬럼 구성이 다를 수 있어(중복/null 행 제거,
        drop_columns) "같은 줄에 같은 원본 행"까지는 보장하지 않고, 같은
        컬럼명·정렬 방향만 맞춥니다. 대응 컬럼이 반대쪽에 없으면(예:
        drop_columns로 제외된 컬럼) 아무 것도 하지 않습니다.
        """
        header_item = source.horizontalHeaderItem(logical_index)
        if header_item is None:
            return
        col_name = header_item.text()

        target_sort_column, target_sort_order = target.current_sort()
        if target_sort_column is not None:
            target_item = target.horizontalHeaderItem(target_sort_column)
            if (target_item is not None and target_item.text() == col_name
                    and target_sort_order == order):
                return  # 이미 동일 상태 — 상호 연결로 인한 재귀 호출 종료

        for i in range(target.columnCount()):
            item = target.horizontalHeaderItem(i)
            if item is not None and item.text() == col_name:
                target.apply_sort(i, order)
                return

    def _sync_cmp_row_selection(self, source, target) -> None:
        """source에서 현재 선택된 행의 ROW_ORIGIN_ROLE(원본 raw_data 인덱스)과
        같은 행을 target에서 찾아 선택·스크롤합니다. 이 값은 정렬 상태와
        무관하게 각 QTableWidgetItem에 그대로 붙어 다니므로, 두 테이블이
        서로 다르게 정렬돼 있어도 정확히 매칭됩니다. 대응 행이 없으면(Raw
        쪽에서 정제 중 삭제된 행을 클릭한 경우) target의 선택을 해제합니다.

        target.selectRow()/clearSelection()도 itemSelectionChanged를 emit해
        반대 방향 핸들러를 다시 불러들이므로(무한 재귀), 플래그로 막습니다.
        clearSelection()은 currentRow()를 초기화하지 않아 "target이 이미
        source와 같은 행을 가리키는지" 비교만으로는 재귀를 막을 수 없어
        (target의 stale currentRow가 다시 source를 엉뚱한 행으로 되돌림)
        이 방식을 씁니다.
        """
        if getattr(self, "_cmp_row_selection_syncing", False):
            return
        row = source.currentRow()
        if row < 0:
            return
        source_item = source.item(row, 0)
        if source_item is None:
            return
        origin_id = source_item.data(ROW_ORIGIN_ROLE)

        self._cmp_row_selection_syncing = True
        try:
            for r in range(target.rowCount()):
                item = target.item(r, 0)
                if item is not None and item.data(ROW_ORIGIN_ROLE) == origin_id:
                    target.selectRow(r)
                    target.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
                    return
            target.clearSelection()  # 정제 중 삭제된 Raw 행 — 대응하는 정제 행 없음
        finally:
            self._cmp_row_selection_syncing = False

    def _link_row_selection(self, table_a, table_b) -> None:
        """table_a/table_b의 NO 컬럼에 저장된 ROW_ORIGIN_ROLE을 이용해, 한쪽의
        선택 행이 바뀌면 반대쪽에서 같은 원본 행을 찾아 선택·스크롤합니다.
        Before/After 비교 탭 본체와 "새 창에서 함께 보기" 팝업이 공용으로
        호출합니다.
        """
        table_a.itemSelectionChanged.connect(lambda: self._sync_cmp_row_selection(table_a, table_b))
        table_b.itemSelectionChanged.connect(lambda: self._sync_cmp_row_selection(table_b, table_a))

    def _render_detail(self, table, label, row):
        """행 상세 정보를 컬럼별로 렌더링해 label에 표시한다 (_show_detail/_show_refined_detail 공용)."""
        detail_parts = []
        for col_idx, col_name in enumerate(_header_columns(table)):
            cell = table.item(row, col_idx + 1)
            val = cell.text() if cell else "—"
            detail_parts.append(
                f"<b style='color:{ACCENT_LIGHT};'>{col_name}:</b> "
                f"<span style='color:{TEXT_PRIMARY};'>{val}</span>"
            )
        label.setText("<br>".join(detail_parts))
        label.setTextFormat(Qt.TextFormat.RichText)

    def _show_refined_detail(self, item):
        """정제 결과 탭 행 클릭 — 상세 표시"""
        self._render_detail(self.refined_table, self.refined_detail_lbl, item.row())

    def _on_current_item_changed(self, current, previous):
        if current is not None:
            self._show_detail(current)

    def _on_refined_current_item_changed(self, current, previous):
        """정제 결과 탭 — 키보드 방향키·클릭으로 currentItemChanged 수신 시 상세 표시"""
        if current is not None:
            self._show_refined_detail(current)

    def _show_detail(self, item):
        self._render_detail(self.result_table, self.detail_lbl, item.row())

    def _open_output_settings_dialog(self, *, collect: dict = None, auth_page=None):
        """출력 대상 / 상세 설정(인라인) / AUTO SAVE Dialog.

        collect: 지정하면(다중 레이아웃 전용) "수집 설정"(Delay/Threads/Timeout/
            Retry/Auto Save) 섹션을 상단에 추가하고, 다이얼로그 제목도 "수집
            설정"으로 바뀐다. None이면(단일 레이아웃의 기존 호출) 이 섹션 없이
            기존과 완전히 동일하게 "추출 설정"만 노출한다.
        auth_page: 지정하면(다중 레이아웃에서 인증이 필요한 블루프린트) 그
            AuthManagerPage 위젯을 다이얼로그 하단에 통째로 얹는다 — 열려있는
            동안만 잠깐 reparent했다가 닫히면 다시 떼어낸다(캐시된 위젯이므로
            다이얼로그가 파괴될 때 함께 파괴되면 안 된다).
        """
        if collect is not None:
            target_title = self._active_blueprint_info().get("title")
            title = f"수집 설정 - {target_title}" if target_title else "수집 설정"
        else:
            title = "추출 설정"
        # "인증 관리" 섹션(전역 인증 옵션 체크박스 3개 + 상태 라벨)은 단일 레이아웃의
        # 전체 화면 폭을 기준으로 만들어져 있어, 기존 500px 폭에서는 라벨이 잘린다.
        # "수집 설정" 섹션도 Delay(s)/Threads/Timeout(s)/Retry 4개 라벨+스핀박스를
        # 한 줄로 배치하므로(_build_collect_settings_fields single_row=True) 더 넓은
        # 폭이 필요하다 — 특히 가장 긴 라벨인 "Timeout(s)"가 680px에서는 잘렸다.
        # collect 또는 auth_page 중 하나라도 있으면(=다중 레이아웃 호출) 폭을 넓힌다 —
        # 단일 레이아웃 호출(collect=auth_page=None)은 계속 500px 그대로.
        dlg, vl = _build_modal_dialog(
            self, title, 760 if (collect is not None or auth_page is not None) else 500,
        )

        def _boxed(content: QWidget, margins: int = 14) -> QWidget:
            """"상세 설정" 박스(아래 QStackedWidget#extractStack)와 동일한 프레임
            (배경/테두리/라운드)으로 다른 섹션의 내용물을 감싼다 — 다이얼로그 안
            섹션들의 시각적 통일감을 맞추기 위함. objectName으로 선택자를 좁혀서
            바레 QWidget 선택자가 스타일시트 없는 자식(체크박스 등)까지 테두리를
            상속시키는 문제를 피한다(아래 #extractStack, blueprint_list.py의
            체크박스 래퍼와 동일한 관례)."""
            box = QWidget()
            box.setObjectName("settingsBox")
            box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            box.setStyleSheet(_boxed_panel_qss("settingsBox"))
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(margins, margins, margins, margins)
            box_layout.addWidget(content)
            return box

        collect_widgets = None
        if collect is not None:
            collect_title = parts.make_label("수집 설정", TEXT_MUTED, 12)
            collect_title.setStyleSheet(collect_title.styleSheet() + " letter-spacing:1px;")
            vl.addWidget(collect_title)
            vl.addSpacing(10)

            is_render = get_spider_mode(self._active_blueprint_info()) == "html_render"
            collect_content, collect_widgets = _build_collect_settings_fields(
                collect, single_row=True, with_show_browser=is_render,
            )
            if is_render:
                apply_render_safety_limits(
                    collect_widgets["thread_spin"], collect_widgets["delay_spin"],
                    customized_settings.get_render_safety_limits(),
                )
            # "수집 설정" 위젯 자체는 여백 0(단일 대시보드의 parts.card_widget() 카드
            # 안에 들어갈 때를 기준으로 설계됨) — 박스가 14px 안쪽 여백을 대신 공급한다.
            vl.addWidget(_boxed(collect_content))
            vl.addSpacing(14)
            vl.addWidget(Divider())
            vl.addSpacing(14)

        keyword_edits = None
        if collect is not None and self._active_blueprint_info().get("use_keyword"):
            keyword_title = parts.make_label("키워드 설정", TEXT_MUTED, 12)
            keyword_title.setStyleSheet(keyword_title.styleSheet() + " letter-spacing:1px;")
            vl.addWidget(keyword_title)
            vl.addSpacing(10)
            # 페이지가 가진 블루프린트는 생성 시점 사본이라 저장소에서 다시 읽는다.
            keyword_field, keyword_edits = _build_keyword_field(
                BlueprintStorage().get(self._active_blueprint_info().get("seq_no")) or {})
            vl.addWidget(_boxed(keyword_field))
            vl.addSpacing(14)
            vl.addWidget(Divider())
            vl.addSpacing(14)

        out_file_btn = TagButton("FILE")
        out_db_btn   = TagButton("DB")

        self._out_mode = "FILE" if self.output_info["extract"]["file"]["enabled"] else "DB"
        out_file_btn.setChecked(self._out_mode == "FILE")
        out_db_btn.setChecked(self._out_mode == "DB")

        is_file_mode = out_file_btn.isChecked()

        out_mode_lbl = parts.make_label(
            "로컬 파일 저장 모드" if is_file_mode else "DB 서버 전송 모드",
            TEXT_MUTED, 10
        )
        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        out_row.addWidget(parts.make_label("출력 대상", TEXT_SECONDARY, 12))
        out_row.addSpacing(6)
        out_row.addWidget(out_file_btn)
        out_row.addWidget(out_db_btn)
        out_row.addSpacing(10)
        out_row.addWidget(out_mode_lbl)
        out_row.addStretch()
        vl.addLayout(out_row)
        vl.addSpacing(14)
        vl.addWidget(Divider())
        vl.addSpacing(14)

        detail_title = parts.make_label("상세 설정", TEXT_MUTED, 12)
        detail_title.setStyleSheet(detail_title.styleSheet() + " letter-spacing:1px;")
        vl.addWidget(detail_title)
        vl.addSpacing(10)

        stack = QStackedWidget()
        stack.setObjectName("extractStack")
        stack.setStyleSheet(_boxed_panel_qss("extractStack", selector="QStackedWidget", stack_children=True))
        stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        file_page, _file_widgets, _toggle_csv_fields = _build_output_file_page(
            self.output_info["extract"]["file"], dlg
        )
        path_edit, file_nm, fmt_combo = (
            _file_widgets["path_edit"], _file_widgets["file_nm"], _file_widgets["fmt_combo"]
        )
        enc_combo, csv_delimeter = _file_widgets["enc_combo"], _file_widgets["csv_delimeter"]

        open_path_chk = QCheckBox("저장 완료 후 폴더 열기")
        open_path_chk.setChecked(self.output_info["extract"]["file"]["is_open_save_path"])
        file_page.layout().addWidget(open_path_chk)
        stack.addWidget(file_page)  # index 0

        db_page, db_widgets = _build_output_db_page(self.output_info["extract"]["db"], dlg)
        _db_type, _db_host, _db_port  = db_widgets["db_type"], db_widgets["host"], db_widgets["port"]
        _db_name, _db_schema          = db_widgets["name"], db_widgets["schema"]
        _db_user, _db_pw, _db_data    = db_widgets["user"], db_widgets["password"], db_widgets["save_data_nm"]
        stack.addWidget(db_page)  # index 1

        stack.setCurrentIndex(0 if is_file_mode else 1)

        update_dialog_size = _wire_output_mode_toggle(
            dlg=dlg, stack=stack, file_btn=out_file_btn, db_btn=out_db_btn,
            mode_lbl=out_mode_lbl, fmt_combo=fmt_combo,
            db_type_combo=_db_type,
            set_mode=lambda m: setattr(self, "_out_mode", m),
            on_fmt_changed=_toggle_csv_fields,
        )

        vl.addWidget(stack)

        auth_scroll = None
        auth_body = None
        if auth_page is not None:
            vl.addSpacing(16)
            vl.addWidget(Divider())
            vl.addSpacing(14)
            auth_title = parts.make_label("인증 관리", TEXT_MUTED, 12)
            auth_title.setStyleSheet(auth_title.styleSheet() + " letter-spacing:1px;")
            vl.addWidget(auth_title)
            vl.addSpacing(10)
            # auth_page(AuthManagerPage)는 자체 QScrollArea로 감싸져 있는데(단일
            # 레이아웃에서 전체 화면 페이지로 쓰일 때를 기준으로 설계됨), 그 QScrollArea를
            # 통째로 이 다이얼로그의 QVBoxLayout 안에 넣으면 뷰포트가 세로로 충분히
            # 늘어나지 못해 내용이 작은 창에 스크롤바로 눌려 보인다. QScrollArea 안의
            # 실제 콘텐츠(body)만 꺼내(takeWidget) 박스에 직접 넣어 "수집 설정"/"상세
            # 설정"과 동일하게 내용 크기에 맞춰 자연스럽게 펼쳐지도록 한다 — dlg.exec()
            # 이후 finally에서 auth_scroll.setWidget(auth_body)로 반드시 되돌려 놓아야
            # AuthManagerPage 내부 구조가 다음 번 열람 때도 온전하다.
            auth_scroll = auth_page.layout().itemAt(0).widget()
            auth_body = auth_scroll.takeWidget()
            vl.addWidget(_boxed(auth_body, margins=0))

        vl.addSpacing(16)
        vl.addWidget(Divider())
        vl.addSpacing(12)

        def _apply_file():
            try:
                # output_info를 바꾸기 전에 검사한다.
                if keyword_edits is not None and _warn_empty_keyword_fields(
                        dlg, (BlueprintStorage().get(self._active_blueprint_info().get("seq_no")) or {}).get("callback_url"),
                        keyword_edits):
                    return

                if self._out_mode == "FILE":
                    file_path      = utility.to_forward_slash(os.path.normpath(path_edit.text()))
                    file_name      = utility.update_empty_value(file_nm.text())
                    file_format    = utility.update_empty_value(fmt_combo.currentText())
                    file_encoding  = utility.update_empty_value(enc_combo.currentText())
                    file_delimeter = utility.update_empty_value(csv_delimeter.text())
                    is_open_save_path = open_path_chk.isChecked()
                    self.output_info["extract"]["db"] = customized_settings.get_output_settings()["extract"]["db"]
                    self.output_info["extract"]["file"]["enabled"]           = True
                    self.output_info["extract"]["file"]["file_path"]         = file_path
                    self.output_info["extract"]["file"]["file_name"]         = file_name
                    self.output_info["extract"]["file"]["file_format"]       = file_format
                    self.output_info["extract"]["file"]["file_encoding"]     = file_encoding
                    self.output_info["extract"]["file"]["file_delimiter"]    = file_delimeter
                    self.output_info["extract"]["file"]["is_open_save_path"] = is_open_save_path
                elif self._out_mode == "DB":
                    db_env      = utility.update_empty_value(_db_type.currentText())
                    db_host     = utility.update_empty_value(_db_host.text())
                    db_port     = utility.update_empty_value(_db_port.text())
                    db_schema   = utility.update_empty_value(_db_schema.text())
                    db_name     = utility.update_empty_value(_db_name.text())
                    db_user     = utility.update_empty_value(_db_user.text())
                    db_pass     = utility.update_empty_value(_db_pw.text())
                    save_data_nm = utility.update_empty_value(_db_data.text())
                    self.output_info["extract"]["file"] = customized_settings.get_output_settings()["extract"]["file"]
                    self.output_info["extract"]["file"]["enabled"]          = False
                    self.output_info["extract"]["db"]["enabled"]            = True
                    self.output_info["extract"]["db"]["db_env"]             = db_env
                    self.output_info["extract"]["db"]["host"]               = db_host
                    self.output_info["extract"]["db"]["port"]               = db_port
                    self.output_info["extract"]["db"]["schema"]             = db_schema
                    self.output_info["extract"]["db"]["database"]           = db_name
                    self.output_info["extract"]["db"]["user"]               = db_user
                    self.output_info["extract"]["db"]["password"]           = db_pass
                    self.output_info["extract"]["db"]["save_data_nm"]       = save_data_nm

                if collect_widgets is not None:
                    collect["delay"]      = collect_widgets["delay_spin"].value()
                    collect["threads"]    = collect_widgets["thread_spin"].value()
                    collect["timeout"]    = collect_widgets["timeout_spin"].value()
                    collect["retry"]      = collect_widgets["retry_spin"].value()
                    collect["auto_save"]  = collect_widgets["auto_save_chk"].isChecked()
                    collect["auto_save_source"] = (
                        "refined" if collect_widgets["auto_src_ref_btn"].isChecked() else "raw"
                    )
                    if "show_browser_chk" in collect_widgets:
                        collect["show_browser"] = collect_widgets["show_browser_chk"].isChecked()

                # 실행 중 방금 적용한 값이 유지되도록 블루프린트에
                # 저장한다(단일/다중 레이아웃이 이 다이얼로그를 공유하므로 두 곳
                # 모두 여기서 함께 저장된다). collect_widgets가 없으면(단일의 "⚙
                # 추출 설정" 버튼처럼 collect 인자 없이 열린 경우) 추출 설정만 저장한다.
                settings_patch = {"output_settings": self.output_info}
                if collect_widgets is not None:
                    settings_patch["collect_settings"] = collect
                if keyword_edits is not None:
                    settings_patch["keywords"] = _read_keywords(keyword_edits)
                BlueprintStorage().update_settings(
                    self._active_blueprint_info().get("seq_no"), **settings_patch
                )

                dlg.accept()
            except Exception as e:
                QMessageBox.critical(dlg, "설정 저장 오류", f"{title} 저장 중 오류가 발생했습니다.\n\n{e}")

        apply_btn  = parts.action_btn("적용")
        apply_btn.clicked.connect(_apply_file)
        cancel_btn = parts.outline_btn("취소")
        cancel_btn.clicked.connect(dlg.reject)
        vl.addLayout(_build_dialog_button_row(apply_btn, cancel_btn))

        update_dialog_size()
        dlg.adjustSize()
        try:
            dlg.exec()
        finally:
            if auth_page is not None:
                # dlg는 이 함수를 벗어나면 곧 파괴되는 임시 객체 — auth_body는
                # BlueprintPageBundle(auth_page)에 캐시된 채 계속 살아있어야 하므로,
                # dlg가 파괴되면서 함께 파괴되지 않도록 원래의 auth_scroll로
                # 되돌려 놓는다(takeWidget()의 짝 — QScrollArea의 내부 참조도
                # 함께 정리되어 다음 번 열람 때도 온전하다).
                auth_scroll.setWidget(auth_body)

    def _extract_result_table(self, source: str, silent: bool = False, extract_override: dict = None,
                              open_save_path: bool = True, notify_empty: bool = True):
        """
        source: "raw"(_collected_data) 또는 "refined"(_refined_data) — 추출 대상을
        호출부에서 명시적으로 지정합니다. "refined"인데 아직 정제를 실행하지
        않았다면 먼저 _run_refine()을 실행한 뒤 그 결과를 추출합니다.
        silent: True면 데이터가 없을 때 모달 대신 로그만 남기고 조용히 스킵합니다
            (스케줄 자동 저장 등 무인 실행 경로 전용, 이슈 ⑱). 이 경우 "refined"여도
            _run_refine() 폴백을 호출하지 않습니다 — 호출부가 이미 알맞은 고정
            규칙으로 _run_refine()을 실행한 뒤이므로, 여기서 화면 상태 기반으로
            다시 실행하면 무인 실행 취지에 어긋납니다.
        extract_override: 전달되면 self.output_info["extract"] 대신 이 dict를 저장
            목적지/DB 접속정보 소스로 사용합니다(스케줄 자신의 저장 설정 — 대시보드의
            실시간 output_info와는 무관). 이 경우 "schedule_save_type"(새로 만들기/
            덮어쓰기/추가하기)에 따라 모달 없이 결정론적으로 저장합니다. None이면
            (수동 추출 버튼 등) 기존과 동일하게 self.output_info와 확인 모달을 사용합니다.
        open_save_path: False면 "저장 후 폴더 열기" 설정과 무관하게 폴더를 열지 않습니다
            (silent와 달리 모달/로그 동작은 바꾸지 않음 — "선택 수집" 자동 저장용).
        notify_empty: False면 데이터가 없을 때도 모달 대신 로그만 남깁니다(EXTRACT
            버튼이 아닌 수집 완료 후 자동 저장 호출 전용 — "추출 불가" 팝업은 사용자가
            EXTRACT 버튼을 직접 눌렀을 때만 떠야 합니다).

        Returns:
            로그 플래그 — "ok"(저장함), "info"(사용자가 취소), "warn"(저장할 것·곳이 없거나
            기존 내용을 대체), "err"(저장 실패).
        """
        lm = _get_log_manager(self)
        should_notify = notify_empty and not silent

        if source == "refined":
            if not self._refined_data and not silent and (self._collected_data or should_notify):
                # notify_empty=False(자동 저장 등 EXTRACT 버튼 아닌 호출)면 이 폴백도
                # 팝업 대신 로그만 남기도록 전파한다 — 그렇지 않으면 "정제 불가"/"정제
                # 오류" 팝업이 여기서 우회 없이 그대로 뜬다.
                self._run_refine(skip_ui_update=not notify_empty)
            data = self._refined_data
            if not data:
                if not should_notify:
                    if lm:
                        prefix = "무인 실행" if silent else "자동 저장"
                        lm.append_log("warn", f"{prefix} — 정제 결과 없음, 파일/DB 추출 건너뜀")
                # else: _run_refine()이 이미 "정제 불가" 경고를 띄웠음
                return "warn"
        else:
            data = self._collected_data
            if not data:
                if should_notify:
                    QMessageBox.warning(self, "추출 불가", "메모리에 수집된 데이터가 없습니다.\n수집을 먼저 실행해 주세요.")
                elif lm:
                    prefix = "무인 실행" if silent else "자동 저장"
                    lm.append_log("warn", f"{prefix} — 수집 데이터 없음, 파일/DB 추출 건너뜀")
                return "warn"
        headers = list(dict.fromkeys(k for row in data for k in row))   # 뒤 행에만 있는 열도 저장

        extract_cfg = extract_override if extract_override is not None else self.output_info["extract"]
        save_type = _normalize_save_type(extract_cfg.get("schedule_save_type")) if extract_override is not None else None

        level = "ok"
        try:
            if extract_cfg["file"]["enabled"] is True:
                file_path   = extract_cfg["file"]["file_path"]
                file_name   = extract_cfg["file"]["file_name"]
                file_format = extract_cfg["file"]["file_format"]

                if file_format == "CSV":
                    delimiter = extract_cfg["file"]["file_delimiter"]
                    encoding = utility.resolve_csv_encoding(extract_cfg["file"].get("file_encoding"))
                    if save_type is None:
                        final_file_name = self._new_file_name(file_path, file_name, "csv")
                        with utility.atomic_open(os.path.join(file_path, f"{final_file_name}.csv"),
                                                 encoding=encoding, newline='') as f:
                            writer = csv.DictWriter(f, fieldnames=headers, delimiter=delimiter)
                            writer.writeheader()
                            writer.writerows(data)
                        if lm:
                            lm.append_log("ok", f"CSV 저장 완료 — {len(data)}건을 '{final_file_name}.csv'에 저장")
                    else:
                        self._write_csv_unattended(file_path, file_name, delimiter, headers, data, save_type, lm, encoding)

                elif file_format == "JSON":
                    if save_type is None:
                        if os.path.exists(os.path.join(file_path, f"{file_name}.json")):
                            reply = QMessageBox.question(
                                self, '덮어쓰기 확인',
                                f"'{file_name}.json' 파일이 이미 존재합니다.\n덮어쓰시겠습니까?",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No
                            )
                            if reply == QMessageBox.StandardButton.No:
                                return self._log_save_cancelled(lm)
                        with utility.atomic_open(os.path.join(file_path, f"{file_name}.json"), encoding='utf-8') as f:
                            json.dump(data, f, ensure_ascii=False, indent=4)
                        if lm:
                            lm.append_log("ok", f"JSON 저장 완료 — {len(data)}건을 '{file_name}.json'에 저장")
                    else:
                        level = self._write_json_unattended(file_path, file_name, data, save_type, lm)
                else:
                    raise ValueError(f"지원하지 않는 파일 형식: {file_format} — CSV 또는 JSON으로 다시 설정해 주세요.")

                # 스케줄(무인) 실행은 저장 폴더를 여는 사람이 없으므로 설정값과
                # 무관하게 항상 열지 않는다 — 고정값으로 강제. 스케줄 자체 저장
                # 설정(extract_override)에는 이 키가 애초에 없으므로(대시보드
                # output_info에만 존재) get()으로 안전하게 조회한다.
                is_open_save_path = extract_cfg["file"].get("is_open_save_path", False)
                if file_path and is_open_save_path and open_save_path and not silent:
                    self._open_save_folder(file_path, lm)

            elif extract_cfg["db"]["enabled"] is True:
                db_info = extract_cfg["db"]
                try:
                    if save_type is None:
                        is_exist  = db_conn._check_db_table_exists(db_info)
                        save_mode = 'append'
                        if is_exist:
                            msg_box = QMessageBox(self)
                            msg_box.setWindowTitle("DB 데이터 처리 선택")
                            msg_box.setText(
                                f"'{db_info['save_data_nm']}' 테이블이 이미 존재합니다.\n어떻게 처리하시겠습니까?")
                            msg_box.setIcon(QMessageBox.Icon.Question)
                            btn_overwrite = msg_box.addButton("덮어쓰기(새로 생성)",
                                                              QMessageBox.ButtonRole.DestructiveRole)
                            btn_append    = msg_box.addButton("추가 적재(이어 쓰기)",
                                                              QMessageBox.ButtonRole.AcceptRole)
                            msg_box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
                            msg_box.setDefaultButton(btn_append)
                            msg_box.exec()
                            clicked = msg_box.clickedButton()
                            if clicked == btn_overwrite:
                                save_mode = 'overwrite'
                            elif clicked == btn_append:
                                save_mode = 'append'
                            else:
                                return self._log_save_cancelled(lm)
                        self._save_db_unattended(db_info, data, save_mode, lm)
                    else:
                        self._save_db_unattended(db_info, data, save_type, lm)
                except Exception as e:
                    logger.error("[monitor] DB 저장 실패: %s", e)
                    level = "err"
                    if isinstance(e, db_conn.DBConnectionError):
                        log_text   = "DB 연결 오류 — 저장 중단 (재시도하지 않음, 연결 상태 확인 필요)"
                        tray_text  = "DB 연결이 끊겨 저장을 중단했습니다. 연결 상태를 확인해주세요."
                        dialog_text = "DB 연결이 끊겨 저장을 중단했습니다.\n연결 상태를 확인한 뒤 다시 시도해 주세요."
                    else:
                        log_text   = "DB 저장 실패 — 접속 정보 또는 테이블 구조 확인 필요"
                        tray_text  = "DB 접속 정보를 확인해주세요."
                        dialog_text = "DB 접속 및 로그인 정보가 올바르지 않습니다."
                    if lm:
                        lm.append_log("err", log_text)
                    if silent:
                        tray = _get_tray_manager(self)
                        if tray:
                            tray.show_message(
                                "⚠ DB 저장 실패", tray_text,
                                icon=QSystemTrayIcon.MessageIcon.Warning,
                            )
                    else:
                        QMessageBox.critical(
                            self, "DB 저장 실패",
                            f"{dialog_text}\n\n[시스템 에러 내용]\n{str(e)}")

            else:
                level = "warn"
                if lm:
                    lm.append_log("warn", "저장 위치 없음 — 파일·DB 저장이 모두 꺼져 있어 저장 안 함")
        except Exception as e:
            logger.error("[monitor] 추출 실패: %s", e)
            level = "err"
            if lm:
                lm.append_log("err", "파일/DB 저장 오류 — 추출 미완료")
            if silent:
                tray = _get_tray_manager(self)
                if tray:
                    tray.show_message(
                        "⚠ 저장 실패", "파일/DB 저장 중 오류가 발생해 추출을 완료하지 못했습니다.",
                        icon=QSystemTrayIcon.MessageIcon.Warning,
                    )
            else:
                QMessageBox.critical(self, "추출 오류", str(e))
        return level

    @staticmethod
    def _log_save_cancelled(lm) -> str:
        if lm:
            lm.append_log("info", "저장 취소 — 사용자가 저장하지 않음을 선택")
        return "info"

    @staticmethod
    def _open_save_folder(file_path, lm) -> None:
        """저장 폴더를 연다. 실패해도 저장 자체는 끝난 뒤이므로 경고만 남긴다."""
        try:
            if sys.platform == 'win32':
                os.startfile(file_path)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', file_path])
            else:
                subprocess.Popen(['xdg-open', file_path])
        except OSError as e:
            logger.error("[monitor] 저장 폴더 열기 실패: %s", e)
            if lm:
                lm.append_log("warn", "저장 폴더 열기 실패 — 저장은 완료됨")

    @staticmethod
    def _new_file_name(file_path, file_name, ext) -> str:
        """이미 있는 파일을 피해 '이름 (n)'을 고른다."""
        return _next_available_name(
            file_name, "{base} ({count})",
            lambda name: os.path.exists(os.path.join(file_path, f"{name}.{ext}")),
        )

    def _write_csv_unattended(self, file_path, file_name, delimiter, headers, data, save_type, lm=None, encoding='utf-8-sig'):
        """무인(스케줄) 실행 전용 — save_type("new"/"overwrite"/"append")에 따라 CSV를 모달 없이 저장합니다."""
        full_path = os.path.join(file_path, f"{file_name}.csv")
        if save_type == "append" and os.path.exists(full_path):
            try:
                with open(full_path, encoding=encoding, newline='') as f:
                    text = f.read()
                existing = next(csv.reader(io.StringIO(text), delimiter=delimiter), None)
            except (OSError, UnicodeError, csv.Error) as e:
                logger.error("[monitor] CSV 무인 저장 — 기존 파일 읽기 실패 (%s): %s", file_name, e)
                existing = []
            if existing is None or sorted(existing) == sorted(headers):
                if existing and not text.endswith(("\r", "\n")):
                    text += "\r\n"   # 마지막 줄에 새 행이 붙지 않게 한다
                # 기존 내용까지 임시 파일에 다시 써서, 도중에 실패해도 원본이 남게 한다
                with utility.atomic_open(full_path, encoding=encoding, newline='') as f:
                    f.write(text if existing else "")
                    writer = csv.DictWriter(f, fieldnames=existing or headers, delimiter=delimiter)
                    if existing is None:
                        writer.writeheader()
                    writer.writerows(data)
                if lm:
                    lm.append_log("ok", f"CSV 저장 완료 — {len(data)}건을 '{file_name}.csv'에 저장")
                return
            if lm:
                lm.append_log("warn", f"'{file_name}.csv' 열 구성이 달라 이어 쓰지 않고 새 파일로 저장")
        if save_type != "overwrite":
            final_file_name = self._new_file_name(file_path, file_name, "csv")
            if final_file_name != file_name and lm:
                lm.append_log("info", f"'{file_name}.csv' 파일 이미 존재 — '{final_file_name}.csv'(으)로 새로 저장")
            full_path = os.path.join(file_path, f"{final_file_name}.csv")
        with utility.atomic_open(full_path, encoding=encoding, newline='') as f:
            writer = csv.DictWriter(f, fieldnames=headers, delimiter=delimiter)
            writer.writeheader()
            writer.writerows(data)
        if lm:
            lm.append_log("ok", f"CSV 저장 완료 — {len(data)}건을 '{os.path.basename(full_path)}'에 저장")

    def _write_json_unattended(self, file_path, file_name, data, save_type, lm):
        """무인(스케줄) 실행 전용 — save_type("new"/"overwrite"/"append")에 따라 JSON을 모달 없이 저장하고
        로그 플래그를 반환합니다 — 이어쓰기를 못 해 새 파일로 저장했으면 "warn", 아니면 "ok"."""
        level = "ok"
        full_path = os.path.join(file_path, f"{file_name}.json")
        out_data = data
        use_new_name = save_type == "new"
        if save_type == "append" and os.path.exists(full_path):
            try:
                with open(full_path, 'r', encoding='utf-8') as f:
                    existing = json.load(f)
                if not isinstance(existing, list):
                    raise ValueError("기존 내용이 배열이 아님")
                out_data = existing + data
            except (OSError, ValueError) as e:
                level, use_new_name = "warn", True
                logger.error("[monitor] JSON 무인 저장 — 기존 파일에 이어쓰기 실패 (%s): %s", file_name, e)
                if lm:
                    lm.append_log("warn", f"'{file_name}.json'에 이어 쓸 수 없어 새 파일로 저장 — 기존 파일 유지")
        if use_new_name:
            final_file_name = self._new_file_name(file_path, file_name, "json")
            if final_file_name != file_name and lm:
                lm.append_log("info", f"'{file_name}.json' 파일 이미 존재 — '{final_file_name}.json'(으)로 새로 저장")
            full_path = os.path.join(file_path, f"{final_file_name}.json")
        with utility.atomic_open(full_path, encoding='utf-8') as f:
            json.dump(out_data, f, ensure_ascii=False, indent=4)
        if lm:
            lm.append_log(level, f"JSON 저장 완료 — {len(data)}건을 '{os.path.basename(full_path)}'에 저장")
        return level

    def _save_db_unattended(self, db_info, data, save_type, lm):
        """save_type("new"/"overwrite"/"append")에 따라 DB에 모달 없이 저장합니다(수동 저장도 확인창 뒤에 사용)."""
        if save_type == "append":
            missing = db_conn.find_missing_columns(db_info, data)
            if missing:
                save_type = "new"   # CSV 이어 쓰기와 같은 규칙 — 열이 다르면 새로 만든다
                if lm:
                    lm.append_log(
                        "warn",
                        f"DB 테이블 '{db_info['save_data_nm']}'에 없는 열({', '.join(missing)})이 있어 "
                        "이어 쓰지 않고 새 테이블로 저장")

        if save_type == "overwrite":
            db_conn.save_db(db_info, data, mode='overwrite')
            table_name = db_info["save_data_nm"]
        elif save_type == "append":
            db_conn.save_db(db_info, data, mode='append')
            table_name = db_info["save_data_nm"]
        else:  # "new" — 기존 테이블은 건드리지 않고 이름에 접미사를 붙여 새로 생성
            base_name = db_info["save_data_nm"]
            final_name = _next_available_name(
                base_name, "{base}_{count}",
                lambda name: db_conn._check_db_table_exists({**db_info, "save_data_nm": name}),
            )
            target = dict(db_info)
            target["save_data_nm"] = final_name
            if final_name != base_name and lm:
                lm.append_log("info", f"DB 테이블 '{base_name}' 이미 존재 — '{final_name}'(으)로 새로 생성")
            db_conn.save_db(target, data, mode='overwrite')
            table_name = final_name

        if lm:
            lm.append_log("ok", f"DB 저장 완료 — {len(data)}건을 '{table_name}' 테이블에 저장")
