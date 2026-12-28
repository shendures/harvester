# layout/multi/toolbar.py

from harvest.core.conf import BlueprintStorage
from ..common import parts
from ..single import GlobalToolbarSingle


class GlobalToolbarMulti(GlobalToolbarSingle):
    """
    단일과 동일한 구성이지만, method 라벨을 인스턴스 속성으로 보관해
    activate_blueprint()로 활성 블루프린트 전환 시 갱신할 수 있게 합니다.
    (_build() 본체는 GlobalToolbarSingle에서 그대로 상속받고, 이 클래스는
    라벨/URL 값 계산과 라벨 위젯 후처리 훅 2개만 오버라이드합니다.)
    """

    def _toolbar_display_info(self):
        info = BlueprintStorage().read()
        return (info.get("conditions") or {}).get("method") or "", info.get("url") or ""

    def _configure_method_label(self, label):
        # 2개 이상 선택 시 빈 값으로 바뀌는데, 폭을 고정해두지 않으면 라벨이
        # 줄어들면서 옆 URL 입력창이 왼쪽으로 밀려온다 — 최장 메서드
        # 문자열("OPTIONS") 기준으로 폭을 고정해 빈 값이어도 자리를 유지한다.
        label.setFixedWidth(60)

    def _build_inline_keyword(self, lay):
        """다중의 키워드 입력은 행의 "⚙" 다이얼로그가 맡는다."""
        self._keyword_edits = {}

    def _build_run_controls(self, lay):
        """시작/중지·추출 설정 버튼은 만들지 않는다 — "수집 목록" 테이블의 항목별
        ▶/⚙ 버튼으로 옮겨갔다(run_btn/_output_settings_btn 자체가 생성되지 않음).
        대신 'URL 복사' 오른쪽에 "수집 실행"/"전체 수집" 버튼을 둔다 — 실행 로직은
        BlueprintListPage.attach_run_buttons로 주입돼 그쪽이 담당한다."""
        self.collect_btn = parts.action_btn("수집 실행")
        lay.addWidget(self.collect_btn)
        self.batch_btn = parts.action_btn("전체 수집")
        lay.addWidget(self.batch_btn)

    def _style_run_btn(self, running: bool):
        """run_btn이 없으므로 GlobalToolbarTriggers.set_running()이 호출해도
        아무 것도 하지 않는다 — 오버라이드하지 않으면 AttributeError로 크래시한다."""
        pass

    def activate_blueprint(self, blueprint_info: dict) -> None:
        """활성 블루프린트 전환 시 상단 method 라벨/URL 입력창만 갱신합니다."""
        self._method_label.setText(
            (blueprint_info.get("conditions") or {}).get("method") or "")
        self.url_input.setText(blueprint_info.get("url") or "")
        self.url_input.setCursorPosition(0)
