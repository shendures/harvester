# Harvest — 모듈 기능서 (Module Functional Specification)

> 이 문서는 Harvest 크롤링 프로그램의 핵심 모듈이 각각 어떤 기능을 담당하며 서로
> 어떻게 상호작용하는지를 정리한 기능서입니다. 전체 아키텍처(프로세스 경계·계층
> 구조·핵심 설계 원칙)는 [ARCHITECTURE.md](ARCHITECTURE.md), 프로젝트 개요는
> [README.md](README.md)에서 별도 관리되므로 중복 없이 모듈 단위 책임과 모듈 간
> 의존·연동 관계에 집중합니다.

---

## 1. 문서 개요

**목적**: 특정 기능을 수정하려는 개발자가 어떤 모듈을 건드려야 하는지, 그 수정이
어떤 다른 모듈에 영향을 줄 수 있는지 빠르게 파악하도록 돕습니다.

**범위**: `main.py`와 `harvest/` 패키지 전체(`app.py`, `core/`, `crawler/`, `gui/`, `assets/`, `config/`)

**폴더 구조**

```
Harvest/
├─ README.md                # 프로젝트 소개 링크와 현재 버전
├─ AGENTS.md, CLAUDE.md     # 에이전트 작업 지침
├─ requirements.txt         # 의존성 목록
├─ main.py                  # 실행 진입점(freeze_support + harvest.app.main). PyInstaller 진입 스크립트 겸용
├─ harvest/
│  ├─ __init__.py           # 버전(`__version__`)의 단일 기준
│  ├─ app.py                # QApplication 구성, 단일 실행 감지, 레이아웃 선택
│  ├─ core/                 # 공용·데이터 계층: conf, customized_settings, utility, preprocess, db_conn
│  ├─ crawler/              # 크롤링: engine, glean, worker, scraper/(scrapy.cfg·settings·items·middlewares·pipelines·spiders/)
│  ├─ gui/                  # GUI: style.py, layout/(single·multi), trigger/
│  ├─ assets/               # combine-harvester.ico, icon/, generator_conditions.html
│  └─ config/               # 수집 설정(git 미추적 데이터 + create_request_info.py 도구): request_info.json, render/ login/ refine/ env/(database.ini, config.py, create_ini.py)
├─ scripts/                 # build-exe.ps1(exe 빌드 단일 진입점, 매니페스트 산출 Python 내장), create-request-info.ps1/.sh(request_info.json 재생성 래퍼)
├─ docs/                    # 프로젝트 문서 (Manual/: 사용자 매뉴얼 PDF, study/: 개인 학습 노트·git 미추적)
```

**표기 안내**: 아래 표의 모듈명에서 `harvest.core.`·`harvest.crawler.`·`harvest.gui.` 접두는 생략한 약칭입니다(예: `conf` = `harvest/core/conf.py`, `engine` = `harvest/crawler/engine.py`, `layout`·`trigger`·`style` = `harvest/gui/` 아래).  `items.py`·`middlewares.py`·`pipelines.py`는 저장소 루트가 아니라 `harvest/crawler/scraper/` 내부 파일입니다(2.7절).

---

## 2. 모듈별 상세 기능

### 2.1 진입점 — `main.py`, `harvest/app.py`

루트 `main.py`는 `multiprocessing.freeze_support()`를 호출하고 `harvest.app.main()`을 실행하는 얇은 진입점입니다(PyInstaller 진입 스크립트 겸용, 자식 프로세스가 재import해도 GUI가 뜨지 않도록 `__main__` 가드 안에서만 실행).

`harvest/app.py`의 `main()`: `QApplication` 생성 → 테마/아이콘 적용 → `QLocalServer`로 중복 실행 방지 →
`conf.BlueprintStorage().list_seq_nos()`로 블루프린트 개수 확인해 `layout.MainWindowSingle`(1개) 또는
`layout.multi.MainWindowMulti`(2개 이상) 생성 → `install_excepthook()`으로 미포착 예외를 로그 뷰어에 연결(PyQt6의 앱 강제 종료 방지) → 표시. `--multi`/`--single`은 개수에 맞을 때만 레이아웃을 강제하고 어긋나면 종료합니다.

**의존**: `layout`, `layout.multi`, `conf`, `style`, `utility` · **피의존**: 없음(엔트리포인트).

### 2.2 GUI 레이아웃 — `harvest/gui/layout/` 패키지

QWidget 트리 구성만 담당(동작 로직 없음), 같은 이름의 `harvest/gui/trigger/*` Mixin과
다중상속되어 동작을 위임받습니다. 블루프린트 1개면 `single/*`, 2개 이상이면
`multi/*`(대부분 `single`을 상속해 훅만 오버라이드)를 사용합니다.

| 구분 | 파일 | 클래스 | 기능 |
|---|---|---|---|
| 공용 | `common.py` | — | single/multi 공유 테마·헬퍼 허브(인증 필요 여부 판정 등), 실패 배너 빌더 `build_status_banner()` |
| 공용 | `auth.py` | `AuthManagerPage` | 인증 관리 화면 |
| 공용 | `session.py` | `SessionSettingsPage` | 세션/프록시 설정 화면 |
| 공용 | `scheduler.py` | `SchedulerPage` | 스케줄 목록 + 카운트다운 카드 |
| 공용 | `statistics.py`/`charts.py` | `StatisticsPanel`/`StatisticsPageBase` 등 | 통계 대시보드 본문(KPI 카드 7개, 수집 상태 평가 배너, 종합 평가 팝업, 커스텀 차트 `RankedBarChart`/`GroupedBarChart`). 독립 패널 위젯이며 `seq_no`로 블루프린트별 범위를 지정한다. `StatisticsPageBase`는 single/multi 페이지가 공유하는 골격(`reload()`/`set_status()`/`set_collecting()` 계약) |
| 공용 | `tray.py` | `TrayManager` | 시스템 트레이 아이콘/메뉴 |
| 공용 | `window_base.py` | `MainWindowBase` | single/multi 메인 윈도우 공통 골격 — 창 기본 설정, 최초 1회 중앙 정렬, "사이드바 \| (툴바/스택/상태바)" 조립(`_assemble_shell`)과 공통 시그널 연결 |
| single | `main_window.py` | `MainWindowSingle(MainWindowBase)` | 단일 블루프린트용 페이지 생성·스택 등록 |
| single | `sidebar.py`/`toolbar.py` | `SidebarSingle`/`GlobalToolbarSingle` | 내비게이션 / 상단 툴바(시작·중지) / 하단 수집 상태(대기/수집 중) |
| single | `common.py` | `ActiveBlueprintMixin` | 활성 블루프린트 조회(Multi 확장 지점) |
| single | `dashboard.py` | `DashboardPageSingle` | 작업 진행 단계 카드 + 수집설정 + 세션 현황 + 실시간 모니터링 + 실패 배너(`set_status_banner`/`clear_status_banner`, 다음 수집 시작 시 해제) |
| single | `monitor.py` | `MonitorPageSingle` | 원본/정제규칙/정제결과/비교 4탭 |
| single | `statistics.py` | `StatisticsPageSingle(StatisticsPageBase)` | 전체 합산 통계 패널 1개를 감싼 통계 분석 페이지 |
| multi | `main_window.py` | `MainWindowMulti(MainWindowBase)` | 블루프린트별 페이지 번들 지연 생성·관리 |
| multi | `sidebar.py`/`toolbar.py` | `*Multi(*Single)` | 표시 항목 재정의(인증관리 제거 등) |
| multi | `dashboard.py`/`monitor.py` | `*Multi(*Single)` | single 상속, 슬롯 배치만 조정 |
| multi | `statistics.py` | `StatisticsPageMulti(StatisticsPageBase)` | 좌측 수집 대상 목록 + 우측 블루프린트별 `StatisticsPanel`(지연 생성) |
| multi | `monitor_target_list.py` | `MonitorTargetListPage` | 경량 블루프린트 목록(정제 화면용) |
| multi | `blueprint_list.py` | `BlueprintListPage`, `BlueprintPageBundle` | 수집 목록 테이블(컬럼 NO·Title·URL·Status·Run/Manage·Select, 행별 실행/설정/선택, Select 헤더 체크박스로 전체 선택·해제). 행 더블클릭 시 Title·URL·Method·Format·Auth·Render·Status 상세 다이얼로그를 띄운다. Status는 대기·수집 중·실패(빨간 글씨) 표시. 번들은 블루프린트별 Dashboard/Monitor/Auth 페이지 묶음 |

**의존**: `harvest/gui/trigger/*`, `harvest/gui/style.py`, `harvest/core/conf.py` · **피의존**: `harvest/app.py`만 최상위 import.
**주의**: `harvest/crawler/scraper/*`·`harvest/crawler/engine.py`·`harvest/crawler/worker.py`는 직접 참조하지 않습니다(`harvest/gui/trigger/main_window.py` 뒤에 캡슐화).

### 2.3 GUI 이벤트/트리거 — `harvest/gui/trigger/` 패키지

각 화면의 "동작 메서드"만 모은 Mixin 패키지로, GUI와 `conf`/`worker`/`engine`/
`db_conn`/`preprocess` 등 백엔드를 잇는 접점 역할도 겸합니다.

| 파일 | 클래스 | 기능 |
|---|---|---|
| `common.py` | (다수 함수) | 공용 허브 — task 설정 적용, 추출/DB 설정 UI 빌더, 모달 다이얼로그 골격·버튼 행(`_build_modal_dialog`/`_build_dialog_button_row`), 모달 허용 판정 `_modal_allowed(task)`(`task_nm` 없음 + `batch_meta.total<=1`일 때만 허용), 실행 실패 안내 `_show_aborted_dialog()`, 트레이 접근 `_get_tray_manager()` |
| `auth.py` | `AuthManagerPageTriggers` | 자격증명 추가/삭제/내보내기 |
| `dashboard.py` | `DashboardPageTriggers` | 실시간 행 추가, 세션 현황, CSV 내보내기 |
| `log_viewer.py` | `LogViewerDialog` | 로그 뷰어(레벨 필터 ALL/INFO/OK/WARN/ERR + 키워드 검색). 플래그의 뜻은 [ARCHITECTURE.md](ARCHITECTURE.md) 3.5절 |
| `main_window.py` | `MainWindowTriggersSingle/Multi` | **오케스트레이션 핵심** — 워커 실행, 완료 후 정제·저장·스케줄 재무장 총괄. `_handle_finished()`가 종료를 interrupted/aborted/0건/정상으로 나눠 처리하고(aborted·0건도 스케줄 재무장은 한다), 이를 부르는 `_on_finished()`가 `_busy`를 풀고 대기 큐를 소비한다. 실행 중(`_busy`) 요청은 `_queue_if_busy()`가 큐에 넣는다. 모달이 금지된 실행의 실패는 트레이 알림 + 대시보드 배너로 알린다. 다중은 `_record_batch_outcome()`이 선택·전체 수집의 마지막 건에서 성공/경고/0건/실패 요약 로그를 남긴다. 요청 결과 판정과 자동 정제·저장은 단일·다중 공용 `_finish_collected()`/`_run_auto_save()`가 맡고, `_log_collection_done()`이 작업별 플래그를 모아 마무리 로그를 남긴다 |
| `monitor.py` | `MonitorPageTriggers` | 정제 실행(`preprocess.DataRefiner`), 파일/DB 저장(`db_conn.save_db`). 두 함수는 로그 플래그(ok/warn/err)를 반환한다. SQL 이어 쓰기에서 기존 테이블에 없는 열이 있으면(`db_conn.find_missing_columns`) 새 테이블에 저장한다. 자동 저장(`notify_empty=False`)에서는 정제 불가·오류 팝업을 로그로 대체하고, 무인 실행의 저장 실패는 트레이 알림도 띄운다 |
| `scheduler.py` | `SchedulerPageTriggers` | 스케줄 등록/수정, QTimer 카운트다운, `schedules.json` 영속화. 다음 실행 시각은 `_next_run()` 한 곳에서 계산하고 타이머는 작업명으로 관리하며 최대 60초 단위로 다시 예약한다(`_on_timer()`). 삭제·수정은 `schedule_removed` 시그널로 대기 큐에서도 뺀다 |
| `session.py` | `SessionSettingsPageTriggers` | 프록시 추가/삭제/Import, 병렬 헬스체크 |
| `statistics.py` | `StatisticsPageTriggers` | KPI·분포·세션 이력 재계산, 신뢰구간·회차별 패턴 기반 수집 상태 평가(`evaluate`, 판정은 최근 5회 수집 창). 블루프린트 검증 `engine.validate_blueprint_conditions()`를 호출하는 유일한 GUI 모듈 |
| `toolbar.py` | `GlobalToolbarTriggers` | 시작/중지 흐름, 수집설정 영속화 후 실행 요청, 단일의 URL 옆 키워드 입력칸 저장과 키워드 설정 다이얼로그(다중은 `monitor.py`의 "⚙" 다이얼로그, 입력 위젯은 `common.py` `_build_keyword_field()` 공용) |

**의존**: `harvest/gui/style.py`, `harvest/core/conf.py`, `harvest/crawler/worker.py`(main_window만), `harvest/crawler/engine.py`(statistics만)·`harvest/core/db_conn.py`·`harvest/core/preprocess.py`(common/monitor 등), `harvest/core/customized_settings.py`·`harvest/core/utility.py`(monitor·scheduler).
**피의존**: `harvest/gui/layout/*`의 대응 Page 클래스 전부(다중상속).

### 2.4 테마·공용 위젯 — `harvest/gui/style.py`

앱의 다크 테마 QSS와 재사용 위젯을 정의하는 유일한 소스입니다(비즈니스 로직
없음). `THEME`(팔레트), `EqualSpacingTable`(엑셀형 표, 클릭 셀 포커스 테두리 없이 행 단위 강조, ↑/↓ 행 이동 시 `rowKeyNavigated` emit, Ctrl+C(현재 셀)·우클릭 "Copy"(클릭한 셀)로 셀 값만 클립보드에 복사, `set_initial_column_weights()`로 초기 컬럼 폭 비율 지정, `enable_header_checkbox()`로 헤더 전체 선택 체크박스), `Parts`(위젯 빌더),
`SearchLineEdit`(한글 IME 조합 중 글자까지 즉시 검색에 반영하는 입력창 — 표 검색창·컬럼 필터 값 검색·로그 뷰어가 공유), `build_refine_rule_rows`(정제 규칙 UI, monitor·scheduler 공유), `HelpIcon`(카드명 옆 도움말 아이콘) 등을 제공합니다.

**의존**: `harvest/core/utility.py`만(아이콘 경로) · **피의존**: `harvest/gui/layout/*` 대부분, `harvest/gui/trigger/*` 다수, `harvest/app.py`.

### 2.5 수집 실행 브리지 — `harvest/crawler/worker.py`

GUI(Qt) 스레드와 Scrapy 크롤링(별도 OS 프로세스)을 잇는 다리입니다. Scrapy의
Twisted 리액터는 같은 프로세스에서 재시작할 수 없어 매 크롤링마다 새 프로세스를
띄웁니다. `MultiprocessWorker(QThread)`가 `multiprocessing.Process(run_spider)`를
기동하고 큐를 폴링하며 `new_row`/`log_message`/`finished` 시그널을 emit합니다.
`set_scrapy_settings()`가 `scraper.settings` 위에 `harvest/core/customized_settings.py`의
잡별 오버라이드(프록시, 미들웨어)를 적용합니다. 종료 요약(`summary`)은 사용자 중지(`interrupted`)와 스파이더 실행 실패(`aborted`, 사유 `abort_reason`)를 서로 배타적인 별도 필드로 담고, `_handle_line()`은 HTTP 200이지만 추출 예외(`extract_error`)가 난 응답을 성공이 아니라 `warn`으로 분류합니다(`_errors`에는 넣지 않음). Windows에서 워커를 끝낼 때는 `taskkill /T`로 하위 프로세스(chromedriver·Chrome)까지 종료합니다.

**의존**: `harvest/core/utility.py`, `harvest/crawler/engine.py`(`get_spider`만), `harvest/core/customized_settings.py`, `conf.DataStore`.
**피의존**: `harvest/gui/trigger/main_window.py`가 유일한 호출자 — 전체 GUI는 이 클래스로만 크롤링을 시작합니다.

### 2.6 크롤링 유틸리티 — `harvest/crawler/engine.py`, `harvest/crawler/glean.py`

`harvest/crawler/engine.py`는 스파이더 자체가 아니라 **스파이더 공용 라이브러리**입니다.

| 함수 | 기능 |
|---|---|
| `get_spider(request_info)` | 스파이더 모드에 따라 5개 클래스 중 하나 반환 |
| `validate_blueprint_conditions()` | 필수 `conditions` 키 누락 항목 반환 — 수집은 막지 않고 종합 평가 팝업 하단 이슈(빈 응답)의 원인 표기에만 사용 |
| `get_scrapy_request()` | `Request`/`FormRequest`/`JsonRequest` 생성 |
| `handle_request_failure()` | 응답을 받지 못한 요청(errback)을 `RESULT_INFO`로 직접 출력 |
| `set_chrome_webdriver()`, `perform_login/logout()` | Selenium 드라이버·로그인 플로우. 창 표시 여부는 task의 `show_browser`(`collect_settings`에 저장, 없으면 표시)를 `worker.set_scrapy_settings()`가 Scrapy 설정 `SELENIUM_HEADLESS`로 옮기고, `spirenderer.py`가 읽어 `headless` 인자(Chrome `--headless`)로 넘김 |
| `get_result()`/`set_item_loader()` | 데이터 추출 → `DonasItem`으로 적재 |

`harvest/crawler/glean.py`는 `utility.generate_combined_urls()`로 URL 목록을 만드는 1-함수 모듈입니다.

**의존**: 둘 다 `harvest/core/utility.py`; `harvest/crawler/engine.py`는 추가로 `harvest/core/conf.py`, `scraper.items`, `scraper.spiders.*`(전체 import, 순환참조 방지를 위해 `base.py`는 이를 지연 import).
**피의존**: `harvest/crawler/worker.py`(`get_spider`), 5개 스파이더 전부, `harvest/gui/trigger/statistics.py`(검증 호출).

### 2.7 Scrapy 패키지 — `harvest/crawler/scraper/`

Scrapy가 동적으로 로드하는 구성요소를 모은 패키지입니다. `__init__.py`는
독스트링만 있고 하위 모듈을 재-export하지 않습니다(`harvest/crawler/engine.py`와의 순환참조 방지).

| 파일 | 클래스/함수 | 기능 |
|---|---|---|
| `settings.py` | — | Scrapy 기본 설정(동시요청 수, 미들웨어/파이프라인 등록) |
| `items.py` | `DonasItem`, `DonasItemLoader` | 스키마 사전선언 없이 임의 키를 담는 동적 Item |
| `middlewares.py` | `LatencyTrackingMiddleware`, `RateLimitedProxyMiddleware`, `DelaySchedulerMiddleware`, `RandomUserAgentMiddleware`, `RandomCookieMiddleware` | 지연시간 측정, 프록시 레이트리밋+재스케줄, UA/쿠키 랜덤화 |
| `exceptions.py` | `RequeuedRequest` | 프록시 한도로 다시 예약한 요청 표시(`IgnoreRequest` 상속) — `middlewares`가 던지고 errback이 보고를 건너뜀 |
| `pipelines.py` | `LoadItemPipeline` | 유일한 파이프라인 — 결과를 `RESULT_INFO:{json}`로 stdout 출력만 함 |
| `spiders/base.py` | `BaseExtractorSpider` | 공통 베이스(URL 목록→요청 생성, `${page:...}` 다음 페이지 요청·중단 판정), `name` 없어 단독 실행 불가 |
| `spiders/spihtml.py` | `HtmlExtractorSpider` | 정적 HTML XPath 추출 |
| `spiders/spijson.py` | `JsonExtractorSpider` | JSON API 경로 기반 추출 |
| `spiders/spixml.py` | `XmlExtractorSpider` | XML(`xmltodict`) 추출 |
| `spiders/spidetail.py` | `DetailExtractorSpider` | 목록→상세 페이지 2단계 크롤링 |
| `spiders/spirenderer.py` | `HtmlSeleniumSpider` | Selenium 렌더링 수집, 로그인/커스텀 렌더 훅 지원 |

**의존**: 모든 스파이더가 `harvest/crawler/engine.py`·`harvest/crawler/glean.py`·`harvest/core/utility.py`; `spirenderer.py`는 추가로 `harvest/core/conf.py`.
**피의존**: `harvest/crawler/engine.py`만 직접 import. `harvest/crawler/worker.py`/`harvest/core/customized_settings.py`는 파이프라인·미들웨어를 Scrapy 설정 딕셔너리 안 **문자열 경로**로만 참조(동적 로드).
**주의**: `harvest/gui/layout/*`, `harvest/gui/trigger/*`는 `harvest/crawler/scraper/*`를 전혀 import하지 않습니다.

### 2.8 설정·상태 관리 — `harvest/core/conf.py`, `harvest/core/customized_settings.py`

`harvest/core/conf.py`는 이름과 달리 정적 상수가 아니라 앱의 **영속 상태 싱글턴 모음**입니다.

| 클래스 | 기능 |
|---|---|
| `DataStore` | 수집 결과·URL 통계·세션 요약·스케줄 보관(`stats_history.json.gz` gzip 영속화 — 응답 행은 URL 사전+배열, 저장 때 `.bak` 한 세대 보관, 읽을 수 없으면 `.corrupt`로 보존 후 `.bak` 복구, 기존 `stats_history.json`은 첫 실행에서 변환 후 `.migrated`로 보존). **GUI 프로세스 전용** |
| `BlueprintStorage` | `request_info.json` 로드/저장, `seq_no` 검증, `read()`/`set_active()`/`update_settings()`/`reset_user_settings()`(앱 시작 때 `app.main()`이 화면 저장 설정 4종 삭제) |
| `CustomModuleStorage` | 블루프린트별 `render/login/refine` 커스텀 스크립트 시드·동적 로드. 경로 해석·시딩·로드(`resolve_path()`, `has_refine()`, `load_refine/render/login()`)를 전담하며, 존재 확인은 AST로 해 `exec` 없이 안전하다. 번들 리소스 경로(`harvest/config/{kind}/{seq_no}.py`)를 앱 데이터 폴더에 최초 1회 복사(개발 실행은 이 폴더를 그대로 사용)하고 이후 사본을 우선한다. 파일명은 `seq_no`와 문자열 그대로 일치해야 한다 |

`harvest/core/customized_settings.py`는 GUI·worker가 공유하는 **기본값 팩토리**로, 요청/작업/
출력/스케줄 설정의 기본 구조와 프록시·미들웨어 설정 변환(`set_ip_settings`,
`set_downloader_middlewares`)을 제공합니다.

**의존**: `harvest/core/conf.py`→`harvest/core/customized_settings.py`,`harvest/core/utility.py`; `harvest/core/customized_settings.py`→없음.
**피의존**: `harvest/core/conf.py`는 거의 전 계층, `harvest/core/customized_settings.py`는 `harvest/core/conf.py`·`harvest/crawler/worker.py`·`harvest/config/create_request_info.py`·`harvest/gui/layout/single/*`·`harvest/gui/trigger/monitor.py`·`scheduler.py`.

### 2.9 데이터 정제 — `harvest/core/preprocess.py`

수집 완료 후 **GUI 프로세스에서** 원시 데이터를 정제하는 엔진입니다.
`DataRefiner`가 정해진 순서로 규칙을 적용합니다: ①null 행 제거 → ②커스텀 규칙
→ ③공백 정리 → ④중복 제거 → ⑤컬럼 삭제 → ⑥null 채움 → ⑦숫자형 변환(원본은
불변, 통계는 `RefineStats`로 반환). 순서를 정한 이유와 실행 경로는
[ARCHITECTURE.md](ARCHITECTURE.md) §3.2를 참고하세요.

- **규칙 기본값**: `DEFAULT_RULES`(①②③④ 활성, ⑤⑥⑦ 비활성). 빈 리스트나 `list[dict]`가
  아닌 입력은 `run()` 진입 시 즉시 예외로 실패해 조용한 유실을 막습니다.
- **커스텀 규칙(②)**: `refine(data)` 또는 `refine_row(row)`를 정의한 `refine/{seq_no}.py`를
  `load_custom_rule()`이 읽어 `DataRefiner(custom_rule=...)`에 전달합니다. 호출 중 예외나
  입력과 길이가 다른 반환값은 원본으로 폴백하고 `RefineStats.custom_rule_error`에 담으며,
  성공하면 `custom_rule_applied`가 `True`입니다. 로드 실패는 `harvest/gui/trigger/monitor.py`의
  `_run_refine()`이 로그만 남기고 범용 규칙으로 진행합니다. `exec`로 로드하므로 샌드박스가
  없고 검수된 코드만 써야 합니다.
- **적용 조건**: `needs_cleaning=True`이고 `seq_no`가 있으며 `rules["custom_rule"]`이 켜져야
  실행됩니다. 하나라도 어긋나면 조용히 건너뛰고 범용 규칙만 적용합니다. 정제 규칙 설정 탭
  진입 시 `refine/{seq_no}.py`가 있을 때만 "커스텀 정제 규칙 적용" 행을 보이고, 없으면 행을 숨기고 체크를 끕니다. 경고는 사용자가 켜려는데 파일이 없을 때만 뜹니다.
- **체크박스 자동 연동**: "커스텀 정제 규칙 적용"을 켜면 ①③④가 자동으로 켜집니다(해제 시
  영향 없음, ⑤⑥⑦은 제외). 로직은 `harvest/gui/trigger/common.py`의 `_handle_custom_rule_toggle`이
  전담하고 정제 화면과 스케줄 정제 규칙 패널이 공유합니다.
- **규칙 UI**: `style.build_refine_rule_rows()`가 체크박스 행을 만드는 공유 빌더입니다.
  정제 화면은 7개 전부, 스케줄 등록 패널은 `drop_columns`를 뺀 6개를 씁니다(스케줄 등록
  시점에는 Raw 수집 결과가 없어 제외 필드를 고를 수 없기 때문).
- **제외 필드(⑤)**: `⚙ 필드 선택` 버튼이 `_open_drop_columns_dialog()`로 선택 다이얼로그를
  엽니다. 선택은 `_drop_column_names`가 기준이며 [적용] 때만 반영합니다. 수집 결과가 없으면
  `_has_collected_data_or_warn()`이 안내하고 체크 자체를 되돌립니다. 스케줄 경로는
  `drop_columns`를 항상 비웁니다.
- **Before/After 비교**: `_update_compare_tab()`이 `RefineStats`로 제거된 행과 바뀐 셀을
  강조합니다. 수동 정제에서만 갱신되며 `skip_ui_update=True`인 스케줄 경로는 건드리지
  않습니다.
- **자동 저장**: `harvest/gui/trigger/main_window.py`의 `_run_auto_save()`가 `auto_save_source`가
  `"refined"`이고 job이 `"스케줄 실행"`(다중은 "전체 수집" 포함)일 때 스케줄에 저장된 `refine_rules`·`fill_null_value`로
  `_run_refine(rules_override=...)`를 호출합니다. 이 키가 없는 구버전 스케줄은
  `SCHEDULED_REFINE_RULES`로 폴백합니다. 규칙은 `harvest/gui/trigger/scheduler.py`의
  `_apply_schedule()`이 등록 시점의 체크 상태를 스냅샷해 저장합니다.

**의존**: `harvest/core/conf.py`(커스텀 규칙 로드)만 · **피의존**: `harvest/gui/trigger/common.py`(규칙 UI 초기화), `harvest/gui/trigger/monitor.py`(`DataRefiner` 실행).

### 2.10 데이터베이스 연동 — `harvest/core/db_conn.py`

PostgreSQL/MySQL/MongoDB 3종을 지원하는 순수 DB 접근 계층입니다(Qt/Scrapy 의존
없음). `_check_db_connect_info()`(연결 검증+실패 원인 분류, 출력 설정의 "연결 테스트"에서 호출), `read_db_data()`,
`save_db(mode=append|overwrite)`, `find_missing_columns()`(이어 쓰기 전 열 확인)를 제공합니다. SQL 열은 전체 행의 키를 모아 만들고, MySQL 덮어쓰기는 임시 테이블에 적재한 뒤 `RENAME TABLE`로 교체합니다(외래 키로 참조돼 옛 테이블을 지울 수 없으면 되돌리고 실패). 연결 문제는 `DBConnectionError`로 구분해 던지며(`_is_connection_error()`), 재시도 없이 호출 측이 저장을 중단합니다. `_check_db_table_exists()`도 연결을 확인하지 못하면 `False`가 아니라 이 예외를 던집니다.

**의존**: `sqlalchemy`, `pymongo`, `harvest/config/env/config.py`(접속 정보 로더) · **피의존**: `harvest/config/create_request_info.py`, `harvest/gui/trigger/common.py`·`monitor.py`(출력 설정 UI).

### 2.11 공용 유틸리티 — `harvest/core/utility.py`

프로젝트 내부 의존성이 전혀 없는 최하위 헬퍼 모음입니다. `resource_path()`/
`data_dir()`(경로), `asset_path()`(`harvest/assets/`), `config_dir()`(`harvest/config/`), `config_data_dir()`
(수집 설정을 읽고 쓰는 폴더: exe는 앱 데이터 폴더, 개발은 `config_dir()` 자체), `transform_to_json()`, `generate_combined_urls()`(`${keywords:...}` `keyword_slots()`는 `${inputN}` 번호를, `keyword_labels()`는 `${inputN:설명}`의 설명을 돌려주고, `apply_keywords()`는 예약 자리 `KEYWORD_SLOT`을 입력 키워드로 바꾸며 `harvest/crawler/worker.py`가 URL 전개 직전에 호출합니다.
전개), `has_page_rule()`/`build_page_url()`/`page_url_regex()`(`${page:시작:증가}` 처리), `count_field_fill()`, `get_target()`(중첩 데이터 탐색)을 제공합니다.

**의존**: 없음(표준 라이브러리만) · **피의존**: 거의 모든 모듈(`conf`, `engine`, `glean`, `worker`, `main`, `style`, 다수 `harvest/gui/layout/*`·`harvest/gui/trigger/*`).

### 2.12 블루프린트 저작 도구 — `harvest/assets/generator_conditions.html`, `harvest/config/create_request_info.py`

앱 실행 흐름과 무관한 **오프라인 트랙**입니다 — 런타임에 `main.py`·`harvest/app.py`/`harvest/crawler/worker.py`/
`harvest/crawler/engine.py`가 호출하지 않습니다.

- **`harvest/assets/generator_conditions.html`**: 서버 없는 순수 브라우저 HTML+JS 도구. 운영자가
  직접 열어 수집 조건(`conditions` JSON)을 폼으로 생성해 DB에 수동 반영합니다.
  파이썬 코드와 완전히 분리되어 있습니다.
- **`harvest/config/create_request_info.py`**: `tb_blueprint`(활성 블루프린트)를 조회해
  `harvest/config/request_info.json`을 재생성하는 수동 실행 스크립트. `map_blueprints_to_request_info()`가 DB row를 `customized_settings.get_request_settings()` 스켈레톤에
  채웁니다.

**실행**: 저장소 루트에서 `python -m harvest.config.create_request_info`(파일 경로로 직접 실행하면 `harvest` import 실패).

**의존**: `harvest/core/db_conn.py`, `harvest/core/utility.py`, `harvest/core/customized_settings.py` · **피의존**: `scripts/build-exe.ps1`에 내장된 매니페스트 코드(`ACTIVE_BLUEPRINT_QUERY`·`map_blueprints_to_request_info()` 재사용). 앱 런타임에서는 미호출.

---

## 3. 모듈 간 상호작용

### 3.1 의존관계 표

| 모듈 | 직접 의존하는 모듈 |
|---|---|
| `main.py` | `harvest.app` |
| `harvest/app.py` | `layout`, `layout.multi`, `conf`, `style`, `utility` |
| `harvest/gui/layout/*` | `harvest/gui/trigger/*`, `harvest/gui/style.py`, `harvest/core/conf.py`, (일부) `harvest/core/customized_settings.py`·`harvest/core/utility.py`·`harvest/core/preprocess.py` |
| `harvest/gui/trigger/*` | `harvest/gui/style.py`, `harvest/core/conf.py`, `harvest/crawler/worker.py`(main_window), `harvest/crawler/engine.py`(statistics), `harvest/core/db_conn.py`·`harvest/core/preprocess.py`(common/monitor), `harvest/core/customized_settings.py`·`harvest/core/utility.py` |
| `harvest/gui/style.py` | `harvest/core/utility.py` |
| `harvest/crawler/worker.py` | `harvest/core/utility.py`, `harvest/crawler/engine.py`, `harvest/core/customized_settings.py`, `harvest/core/conf.py` |
| `harvest/crawler/engine.py` | `harvest/core/utility.py`, `harvest/core/conf.py`, `scraper.items`, `scraper.exceptions`, `scraper.spiders.*` |
| `harvest/crawler/glean.py` | `harvest/core/utility.py` |
| `harvest/crawler/scraper/spiders/*` | `harvest/crawler/engine.py`, `harvest/crawler/glean.py`, `harvest/core/utility.py`, (renderer만) `harvest/core/conf.py` |
| `harvest/crawler/scraper/pipelines.py`·`middlewares.py` | `middlewares`만 `scraper.exceptions` (둘 다 문자열 경로로 동적 로드) |
| `harvest/core/conf.py` | `harvest/core/customized_settings.py`, `harvest/core/utility.py` |
| `harvest/core/customized_settings.py` / `harvest/core/utility.py` | 없음 |
| `harvest/core/db_conn.py` | `harvest/config/env/config.py` |
| `harvest/core/preprocess.py` | `harvest/core/conf.py` |
| `harvest/config/create_request_info.py` | `harvest/core/db_conn.py`, `harvest/core/utility.py`, `harvest/core/customized_settings.py` |
| `harvest/assets/generator_conditions.html` | 없음(파이썬 코드와 완전 분리) |

### 3.2 대표 흐름

**① GUI 수집 실행 흐름**
1. 시작 버튼 클릭 → `harvest/gui/trigger/toolbar.py._actual_start()`가 설정을 `BlueprintStorage`에 저장 후 `start_requested` emit
2. `harvest/gui/trigger/main_window.py`가 `worker.MultiprocessWorker` 기동 → 별도 프로세스에서 `run_spider()` 실행
3. `engine.get_spider()`로 스파이더 결정 → `glean.get_grains()`(URL 전개) → `engine.get_scrapy_request()` → 스파이더 `parse()`(`engine.get_result()`)
4. `harvest/crawler/scraper/pipelines.py`가 `RESULT_INFO:{json}`을 stdout 출력 → `QueueWriter`가 `Queue`로 부모 프로세스에 전달
5. `worker._handle_line()`이 파싱해 `conf.DataStore` 갱신 + `new_row`·`log_message` 시그널 emit → `harvest/gui/trigger/main_window.py`가 연결한 `dashboard.add_row`가 테이블을 실시간 갱신

**② 정제·저장 흐름**
1. 수집 완료(`worker.finished`) → `harvest/gui/trigger/main_window.py._on_finished()` → `_handle_finished()`
2. `harvest/gui/trigger/monitor.py._run_refine()` → `preprocess.DataRefiner`(+커스텀 규칙) 실행 → "정제 결과"/"Before-After" 탭 반영
3. `_extract_result_table()`이 CSV/JSON 파일 또는 `db_conn.save_db()`로 저장(연결 검증은 출력 설정의 "연결 테스트" 버튼)
4. `_handle_finished()`는 종료 유형(interrupted/aborted/0건/정상)에 따라 갈라지며 `_modal_allowed(task)`로 모달 대신 트레이 알림·실패 배너를 쓸지 정한다. 경로별 통보 방식은 [ARCHITECTURE.md §3.5](ARCHITECTURE.md)를 참고하세요.

**③ 블루프린트 저작 흐름(오프라인)**
1. 운영자가 `harvest/assets/generator_conditions.html`로 `conditions` JSON 작성 → 수동으로 `tb_blueprint`에 저장
2. `harvest/config/create_request_info.py` 수동 실행 → `db_conn.read_db_data()` 조회 → `request_info.json` 재생성
3. 앱 재시작 시 `conf.BlueprintStorage`가 로드 → `harvest/app.py`가 블루프린트 개수로 Single/Multi 결정

---

## 4. 참고

- **전체 아키텍처**: [ARCHITECTURE.md](ARCHITECTURE.md)
- **정제·플러그인 개발 절차**: [DEV_ENV.md](DEV_ENV.md)의 "커스텀 규칙 개발·검증·배포"
