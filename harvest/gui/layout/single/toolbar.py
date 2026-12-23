# layout/single/toolbar.py

from PyQt6.QtWidgets import QWidget, QHBoxLayout, QLineEdit, QPushButton
from PyQt6.QtCore import Qt, pyqtSignal

from harvest.core import utility
from harvest.core.conf import BlueprintStorage
from harvest.gui.trigger import GlobalToolbarTriggers
from harvest.gui.trigger.common import _build_keyword_edit, _FOCUS_BORDER_QSS
from ..common import parts, BG_SECONDARY, ACCENT_LIGHT, BORDER, TEXT_SECONDARY, TEXT_PRIMARY, BG_HOVER, BORDER_LIGHT
from .common import request_info


class GlobalToolbarSingle(QWidget, GlobalToolbarTriggers):
    """
    SidebarSingle 오른쪽 콘텐츠 영역 최상단에 고정 표시되는 공통 툴바.
    - URL 라벨 / URL 입력창 / URL 복사 버튼 / 수집 실행·중지 버튼
    - start_requested : 수집 실행 버튼 클릭 시 emit (request_info dict)
    - stop_requested  : 중지 버튼 클릭 시 emit
    """
    start_requested = pyqtSignal(dict)
    stop_requested = pyqtSignal()
    running_changed = pyqtSignal(bool)   # set_running() 호출 시 emit — 통계 패널 등이 수집 중 여부를 받는다

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = False
        self._start_cancelled = False   # 중지 시 QTimer 예약 콜백을 막는 플래그
        # 실제 페이지 인스턴스는 MainWindowSingle._build()에서 set_pages()로 주입됩니다.
        self.dashboard = None
        self.monitor_page = None
        self.session_page = None
        self.auth_page = None
        self._build()
        self.task = {}

    def _build(self):
        self.setFixedHeight(49)
        self.setStyleSheet(
            f"background:{BG_SECONDARY}; border-bottom:1px solid {BORDER};"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(10)

        method, url = self._toolbar_display_info()
        self._method_label = parts.make_label(method, ACCENT_LIGHT, 12, True)
        self._configure_method_label(self._method_label)
        lay.addWidget(self._method_label)

        self.url_input = QLineEdit(url)
        self.url_input.setCursorPosition(0)
        self.url_input.setStyleSheet(_FOCUS_BORDER_QSS)
        lay.addWidget(self.url_input, 1)

        self._build_inline_keyword(lay)

        self._copy_btn = parts.outline_btn("URL 복사")
        self._copy_btn.clicked.connect(self._copy_url)
        lay.addWidget(self._copy_btn)

        self._build_run_controls(lay)

    def _build_inline_keyword(self, lay):
        """키워드 자리가 1개면 URL 옆에 입력칸을 둔다 — 2개 이상은 "키워드 설정" 다이얼로그.
        GlobalToolbarMulti가 비워 오버라이드한다."""
        self._keyword_edits = {}
        if not request_info.get("use_keyword"):
            return
        blueprint = BlueprintStorage().read()
        slots = utility.keyword_slots(blueprint.get("callback_url"))
        if len(slots) != 1:
            return
        edit = _build_keyword_edit(blueprint, slots[0])
        edit.setFixedWidth(200)
        edit.editingFinished.connect(self._save_inline_keyword)
        self._keyword_edits = {slots[0]: edit}
        # 저장값이 채워지면 placeholder가 가려지므로 설명은 입력칸 안 왼쪽에 항상 보여준다.
        label = utility.keyword_labels(blueprint.get("callback_url")).get(slots[0])
        if label:
            self._add_inline_label(edit, label)
        lay.addWidget(edit)

    def _add_inline_label(self, edit, label: str) -> None:
        """설명 라벨을 입력칸 안에 넣어 하나의 필드로 보이게 한다."""
        # 입력 영역과 구별되게 배경·구분선을 가진 칸으로 만든다
        text = parts.make_label(label, TEXT_PRIMARY, 12, True)
        text.setStyleSheet(text.styleSheet() + f"""
            background:{BG_HOVER}; border-right:1px solid {BORDER_LIGHT};
            border-top-left-radius:5px; border-bottom-left-radius:5px; padding:0 10px;
        """)
        text.setContentsMargins(0, 0, 0, 0)
        text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)   # 클릭은 입력칸으로
        inner = QHBoxLayout(edit)
        inner.setContentsMargins(1, 1, 0, 1)   # 입력칸 테두리를 가리지 않는다
        inner.addWidget(text, alignment=Qt.AlignmentFlag.AlignLeft)
        text.ensurePolished()   # 스타일시트 글꼴을 반영한 폭을 재야 한다
        width = text.sizeHint().width()
        edit.setTextMargins(width, 0, 0, 0)
        edit.setFixedWidth(200 + width)
        edit.setPlaceholderText("키워드를 입력하세요")

    def _build_run_controls(self, lay):
        """시작/중지 버튼 + 추출 설정 버튼 — GlobalToolbarMulti가 오버라이드해
        생략한다(다중 레이아웃은 이 두 기능을 "수집 목록" 테이블의 항목별
        ▶/⚙ 버튼으로 옮겼다)."""
        if request_info.get("use_keyword") and not self._keyword_edits:
            self._keyword_btn = parts.outline_btn("키워드 설정")
            self._keyword_btn.clicked.connect(self._open_keyword_settings)
            lay.addWidget(self._keyword_btn)

        self.run_btn = QPushButton("▶  수집 실행")
        self.run_btn.setFixedWidth(112)
        self.run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_btn.clicked.connect(self._toggle_run)
        self._style_run_btn(False)
        lay.addWidget(self.run_btn)

        # 추출 설정 버튼 (Raw/정제 탭에 각각 있던 동일 다이얼로그 진입점을 통합)
        self._output_settings_btn = parts.settings_btn("⚙  추출 설정")
        self._output_settings_btn.clicked.connect(self._open_output_settings)
        lay.addWidget(self._output_settings_btn)

    def _toolbar_display_info(self):
        """(수집 방식 라벨 텍스트, URL 입력창 초기값) — GlobalToolbarMulti가 오버라이드.

        request_info에 conditions.method가 없는 손상된 데이터에서는 KeyError로
        즉시 실패해야 하며, Multi처럼 .get()으로 조용히 통과시키면 안 된다.
        """
        return request_info["conditions"]["method"], (request_info["url"] if request_info else "")

    def _configure_method_label(self, label):
        """method 라벨 위젯 후처리 훅 — Single은 폭 고정을 하지 않던 기존 동작을 유지한다."""
        pass
