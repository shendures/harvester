# Harvest — 이슈 및 백로그

> 이슈 관리 문서입니다. 프로젝트 구조는 [README.md](README.md)와 [ARCHITECTURE.md](ARCHITECTURE.md), 완료된 작업 이력은 [HISTORY.md](HISTORY.md) 참고.
> 이 문서는 아키텍처·릴리즈·보안·심각 버그(대량/전체 데이터 유실, 영구적 상태 손상·서비스
> 정지, 공통 경로 크래시)급 항목만 남긴 엄격 기준 정리본입니다(2026-09-28). 경미한 이슈의
> 전체 이력은 git 이력으로 복구 가능합니다.
> 표 안의 파일 경로·문서명은 작성 시점의 기록이므로 보존합니다(최상위 `conf.py`·`layout/`·`trigger/`·`scraper/` 등은 이후 `harvest/` 패키지로 옮겨졌고, 이전 경로 대응은 [MODULE_SPEC.md](MODULE_SPEC.md) 참고). 2026-09-28 정리 전 커밋 메시지의 이슈 번호는 현재 번호와 다를 수 있습니다.

- **최초 감사 일자**: 2026-07-03 ~ 2026-07-04
- **최신 갱신**: 2026-12-29
- **현황**: 해결 34건 · 미해결 2건 · 보류 1건

> **작성 규칙**: 해결된 이슈(✅)는 §1 표(`# | 이슈 | 위치 | 원인 | 해결 | PR/커밋`)에 한 행으로 추가합니다.
> 미해결(❌)·보류(⏸) 이슈는 표에 넣지 않고 §2에 `### 항목명 — 상태 (날짜)` 헤딩과 `위치/상세/사유·필요 조치` 불릿 리스트로 작성합니다 — 표 셀에는 진행 중인 원인 분석·대안 검토 같은 긴 서술이 담기지 않기 때문입니다.
> 이슈가 해결되면 §2 항목을 삭제하고 §1 표로 옮깁니다.

---

## 1. 해결된 이슈 (34건)

| # | 이슈 | 위치 | 원인 | 해결 | PR/커밋 |
|---|---|---|---|---|---|
| ① | 리다이렉트 시 수집 결과 전량 skip → total=0 | `worker.py` / `engine.py` | `worker._handle_line()`이 응답의 최종 URL로 url_list를 대조 — 리다이렉트 사이트는 최종 URL≠요청 URL이라 전량 skip | `engine.get_response_status()`에 `req_url` 추가, 대조 기준을 `req_url`로 변경 | `d469277` |
| ⑥ | `get_response_status()` None 필드 접근·비표준 상태코드 예외 | `engine.py:161,165` | `ip_address`가 None(Selenium 응답 등)이면 AttributeError로 결과 조용히 유실, 비표준 상태코드는 `HTTPStatus()` ValueError | None 방어, ValueError를 try/except로 처리 | PR #19 |
| ⑧ | `/text()` XPath 추출 깨짐(빈 값/ValueError) | `engine.py:299` | `extract_data_from_root()`가 텍스트 노드에도 `node.xpath(".")` 호출 — 문자열 텍스트는 빈 값 조용히 유실, JSON 파싱 가능 텍스트는 parsel 1.11이 json 타입 판정해 ValueError로 전체 실패(`@attr`도 동일 버그) | `node.root`가 문자열이면 그대로 사용하도록 분기 | PR #13 |
| ⑪ | 월간 스케줄 등록 시 QTimer OverflowError | `trigger.py:2013-2015` | 남은 시간을 ms로 환산해 `QTimer.start()`에 그대로 전달 — 30일치가 C int32 최댓값 초과 | 7일 단위로 타이머를 재등록하는 방식으로 청크 분할 | PR #27 |
| ⑫ | 스케줄 저장 위치 오류(소스/설치 디렉터리, PyInstaller 시 유실) | `trigger.py:2085, 2090-2091`, `layout.py:1357-1358` | `self.default_source`(소스/설치 디렉터리)에 저장 — PyInstaller 빌드 시 `resource_path()`가 임시 폴더(`_MEIPASS`)라 실행마다 유실 | 저장은 `self.file_path`(LOCALAPPDATA)로, 로드는 `file_path` 우선·없으면 `default_source` 폴백 | PR #27 |
| ⑭ | spirenderer 드라이버 누수(`driver.quit()` finally 미사용) | `spiders/spirenderer.py:64-101` | `driver.quit()`이 try 블록 마지막에 있어 예외 발생 시 Chrome 프로세스 누적 | 드라이버 생성 이후 코드를 try/finally로 감싸 `driver.quit()`을 finally로 이동(이후 드라이버를 세션 단위로 재사용하는 구조로 바뀌어 현재는 `closed()`에서 한 번 종료) | - |
| ⑮ | POST URL에 `?` 없으면 크래시, 미지원 분기 시 암묵적 None 반환 | `engine.py:36-37, 83-133` | `get_json_form()`의 `None[0]` TypeError + 잘못된 정규식 이스케이프, `get_scrapy_request()`가 미지원 조합에서 암묵적 None 반환 → `yield None` | `?` 부재 시 명시적 ValueError, 정규식 raw string 전환, 미지원 조합도 명시적 ValueError | - |
| ⑯ | `request_info.json` 루트 리스트에 블루프린트 2개 이상 시 빈 설정으로 기동, 워커 조용히 사망 | `conf.py:165-183`, `worker.py:92` | 루트 리스트를 unwrap 없이 그대로 `_validate()`에 전달 — `"url" in list`가 항상 False라 검증 실패 → 빈 dict 폴백, 이후 `worker.run()`의 `self.task["callback_url"]`(try 밖)에서 KeyError → QThread가 조용히 죽고 UI는 "실행 중"에 고착 | 다중 블루프린트 지원 도입과 함께 `BlueprintStorage`가 루트 리스트를 항목별로 unwrap해 개별 검증하도록 재설계 | `d6b0d90` |
| ⑱ | 스케줄+정제 자동 저장 조합에서 빈 데이터 시 블로킹 모달 노출 가능 | `layout.py:preprocess()`, `trigger.py:_run_refine()`/`_extract_result_table()` | 세 함수 모두 "무인 실행"을 고려하지 않고 데이터가 비면 항상 `QMessageBox.warning()` 호출 — 재조사 결과 `worker.py`의 `_done`(=summary total)은 URL 매칭 응답 수만 세고 실제 추출된 `data`(items) 존재 여부는 반영하지 않아, `summary.total>0`이라 `_on_finished()`의 `total==0` 조기 return을 통과하면서도 `_collected_data`가 완전히 비는 경우(셀렉터 불일치 등)가 가능함을 확인 — 원래 문서가 지목했던 `_run_refine()` 외에 `preprocess()`(job 종류 무관 매번 호출)·`_extract_result_table()`의 raw 분기(`auto_save_source` 기본값이라 오히려 더 자주 노출)까지 총 3곳 모두 도달 가능했음 | 3곳 모두에 무인 실행 신호(`task.get("job")=="스케줄 실행"`/`skip_ui_update`/`silent`)로 분기 추가 — 모달 대신 `log_manager.append_log("warn", ...)`로 대체. `_extract_result_table("refined", silent=True)`는 호출부가 이미 `SCHEDULED_REFINE_RULES`로 정제를 실행한 뒤이므로 화면 상태 기반 `_run_refine()` 폴백 호출도 차단 | `6ae108f` |
| ⑲ | "②정제 규칙 설정" 탭 [정제 실행] 클릭 시 TypeError로 프로세스 abort | `layout.py:763`, `trigger.py:1069` | `clicked.connect(self._run_refine)`가 시그널의 `bool checked` 인자를 `rules_override`로 그대로 전달 — `dict(False)` 호출로 `TypeError`, try/except 범위 밖이라 PyQt6가 프로세스 abort | `clicked.connect(lambda: self._run_refine())`으로 감싸 bool 인자 차단 | PR #59 |
| ㉑ | `spirenderer.py`의 `conditions["login"]` 직접 접근이 신규 request_info.json과 스키마 불일치 | `spiders/spirenderer.py:73`, `generator_conditions.html:1490` | "로그인 없는 사이트도 `login: null` 명시" 암묵적 스키마 전제인데, 생성기의 delete-if-null 목록에 `login`도 포함돼 로그인 미사용 시 키 자체가 삭제됨 → `KeyError` | 코드(`.get()` 방어) 대신 기존 관례 유지 — 생성기 delete-if-null 목록에서 `login` 제외 | - |
| ㉕ | PyInstaller 배포 파이프라인 부재로 커스텀 규칙 번들 여부 보장 불가 | `guidelines/preprocess.md`, (부재였던) 빌드 스크립트 | `.spec`·빌드 스크립트가 저장소에 전무해 `--add-data` 구성이 수동·비문서화, `preprocess.md` 안내도 구경로 기준이라 실제 조회 경로와 불일치 | `build-exe.ps1` 신설(스테이징 후 번들, seq_no 일치 검증은 이후 제거되어 현재는 DB의 active 블루프린트 기준), `preprocess.md` 경로 안내 갱신 | PR #64 |
| ㉗ | `build-exe.ps1`이 pyinstaller의 정상 INFO 로그를 오류로 오인해 빌드 첫 줄에서 강제 중단 | `build-exe.ps1:28,109` | 스크립트 최상단 `$ErrorActionPreference = "Stop"` 상태에서 `pyinstaller`(native 명령)가 진행 상황을 stderr에 INFO로 기록 — PowerShell 5.1이 stderr 첫 줄을 즉시 종료 오류로 승격시켜 실제로는 정상 진행 중인 빌드를 매번 시작 직후 중단시킴(Windows 실 빌드로 재현 — PR #64 도입 이후 이 스크립트로 완주된 적이 실제로 없었음, 기존 dist 산출물은 스크립트를 거치지 않은 수동 pyinstaller 실행 결과였음) | `pyinstaller` 호출 앞뒤로만 `$ErrorActionPreference`를 `"Continue"`↔`"Stop"`으로 일시 전환하고, 실패 여부는 `$LASTEXITCODE`로 직접 판별해 0이 아니면 명시적으로 중단 | `87dcba8` (Windows 실 빌드로 수정 전 `NativeCommandError` 중단 → 수정 후 정상 완주 확인) |
| ㉘ | `build-installer.ps1`의 ISCC.exe 탐색 경로에 사용자별 설치 위치 누락(이후 `build-installer.ps1` 자체가 제거됨) | `build-installer.ps1:33-36` | winget으로 Inno Setup을 설치(관리자 권한 없이 실행하면 기본이 사용자별 설치)하니 `%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe`에 설치됐는데, 탐색 후보 목록은 시스템 전체 설치 경로(`Program Files`/`Program Files (x86)`)만 확인 — 사용자별 설치 시 항상 "찾을 수 없음"으로 실패 | 탐색 후보 목록에 `$Env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe`를 추가 | `e78e281` (Windows 실 빌드로 확인) |
| ㉛ | 실행 실패가 사용자 중단으로 처리돼 스케줄 영구 정지·대기 큐 잔류 | `harvest/crawler/worker.py`, `harvest/gui/trigger/main_window.py` `_on_finished()` | `interrupted` 플래그가 사용자 중지와 스파이더 실행 실패(`EXECUTOR_STATUS: FAILED`)를 겸했다. 실패가 중지와 같은 분기로 들어가 남은 결과가 폐기되고, `_on_finished()`가 스케줄 재무장(`_mark_schedule_done`)과 대기 큐 소비(`_consume_pending_queue`)를 건너뛰어 스케줄은 "실행 중"으로 고착, 배치 잔여 작업은 큐에 남아 엉뚱한 시점에 실행 | `summary`에 `aborted`/`abort_reason`을 `interrupted`와 배타적으로 분리하고, `_on_finished()`의 조기 return은 사용자 중지에만 적용. aborted도 스케줄 재무장과 큐 소비는 계속 진행 | PR #151 |
| ㉜ | 선택 수집 N건 순차 실행 중 저장 충돌 모달이 다음 순번을 차단 | `harvest/gui/trigger/main_window.py`, `harvest/gui/trigger/monitor.py` `_extract_result_table()` | 선택 수집은 무인으로 분류되지 않아 저장 방식을 사전 확정하지 않았다. JSON 덮어쓰기·DB 테이블 처리 확인 모달이 1번째 건에서 뜨면 `_on_finished()` 끝의 `_consume_pending_queue()`가 실행되지 않아 사용자가 닫을 때까지 나머지가 시작되지 않음 | 모달 허용 판정을 job 이름이 아닌 `task`의 속성으로 통일(`_modal_allowed()`: `task_nm` 없음 + `batch_meta.total<=1`). 허용되지 않는 실행은 저장 방식을 사전 확정(기본값 새로 저장)해 확인창 없이 저장 | PR #151 |
| ㉟ | DB 연결이 끊겨도 "테이블 없음"으로 판단해 저장을 이어가 "새로 만들기"·덮어쓰기가 기존 테이블을 덮어쓰거나 지울 수 있음 | `harvest/core/db_conn.py:_check_db_table_exists()`·`_write_sql_table()`, `harvest/gui/trigger/monitor.py:_extract_result_table()` | 존재 확인이 연결 실패와 "없음"을 모두 `False`로 돌려줬다. 덮어쓰기는 삭제·생성·입력이 따로 실행돼 삭제 직후 끊기면 기존 테이블만 사라졌다 | 연결 오류를 `DBConnectionError`로 구분해 재시도 없이 즉시 중단(존재 확인 포함). SQL 덮어쓰기는 한 트랜잭션, MongoDB는 임시 컬렉션 교체로 바꿈. 접속 대기는 3초. MySQL은 DDL이 자동 확정돼 덮어쓰기 중 끊김을 완전히 되돌리지 못함 | - |
| ㊱ | 스케줄이 시작한 수집을 중지하면 반복 스케줄의 다음 실행이 예약되지 않음 | `harvest/gui/trigger/main_window.py:_on_finished()`의 `interrupted` 분기, `_stop_crawl()` | 중단 분기가 스케줄 종료 처리 없이 `return`했고, `_stop_crawl()`이 대기 큐를 비워 큐에 있던 스케줄 작업도 시작 못 한 채 사라졌다. 다음 실행 시각이 과거로 남고 타이머가 걸리지 않아 앱을 다시 켤 때까지 멈췄다 | 두 경로 모두 `_rearm_stopped_schedule()`로 `mark_done(total=None)`을 호출해 다음 실행을 예약(1회 스케줄은 삭제, 부분 수집량은 기록하지 않음). `mark_done()`이 다음 실행 시각을 반환하게 해 로그에 남긴다. 대기 큐 소비는 그대로 건너뜀 | - |
| ㊲ | 통계 저장 실패 로그가 작업 스레드에서 화면을 직접 건드림 | `harvest/app.py`, `harvest/gui/trigger/log_viewer.py` | `conf._report()`에 주입한 `append_log`가 일반 함수 호출이라, 수집 스레드의 `save_stats_history()`가 실패하면 그 스레드에서 로그 창 위젯을 수정했다 | `LogViewerDialog.report` 시그널의 `emit`을 주입해 메인 스레드에서 기록. 저장 실패를 일으켜 전후 실행 스레드를 확인(수정 전에도 경고·강제 종료는 관찰되지 않음) | - |
| ㊳ | 프록시 한도로 다시 예약한 요청의 정상 응답이 버려짐 | `harvest/crawler/scraper/middlewares.py:RateLimitedProxyMiddleware`, `harvest/crawler/engine.py:handle_request_failure()` | 재예약 때 던진 `IgnoreRequest`가 errback을 불러 그 URL이 먼저 실패로 집계됐고, 나중의 200 응답은 중복으로 버려졌다 | `RequeuedRequest`로 구분해 errback이 보고하지 않게 함. 재시도 5회 초과 포기는 그대로 실패. 로컬 프록시로 URL 4개 확인: 수정 전 성공 0 → 수정 후 4 | - |
| ㊵ | Retry 설정값이 수집에 적용되지 않음 | `harvest/crawler/worker.py:set_scrapy_settings()` | `retry`를 `RETRY_TIMES`로 넘기지 않아 설정과 무관하게 Scrapy 기본값 2회로 동작했고, 시작 로그에는 설정값이 찍혔다 | `RETRY_TIMES`에 적용(`retry`가 없으면 2회, 0이면 재시도 없음). 렌더링(브라우저) 수집에서의 효과는 미확인 | - |
| ㊴ | 스케줄 상태 열이 "실행 중"·"대기"로 바뀌지 않음 | `harvest/core/conf.py:update_schedule_status()`, `harvest/gui/trigger/scheduler.py`, `harvest/gui/trigger/main_window.py:_launch_worker()` | 상태를 최상위 `status` 키에 쓰고 화면은 `schedule.status`를 읽었다 | `schedule.status`에 쓰도록 통일. "실행 중" 전환은 대기 큐 등록 시점이 아닌 워커 시작 시점(`mark_running()`)에 한다. 로드 시 최상위 `status`를 지우고 남은 "실행 중"은 "대기"로 되돌림. Windows 확인 필요 | - |
| ㊶ | 세션 설정의 "최대 재시도 횟수" 입력칸이 동작하지 않음 | `harvest/gui/layout/session.py` | 값을 읽는 코드가 없는 입력칸 | 입력칸 삭제(재시도는 수집 설정·스케줄의 Retry가 담당). Windows 확인 필요 | - |
| ㉞ | 전역 예외 훅 없음 — Qt 슬롯의 미포착 예외 하나로 앱 전체 종료 | `harvest/app.py` | 기본 `sys.excepthook`이면 PyQt6가 abort해 스케줄까지 멈춘다(exit 134 재현). 처음 기록한 "안 보임"보다 심각했다 | `install_excepthook()`이 로그와 로그 뷰어에 남기고 앱을 유지. 트레이 알림은 없음 | - |
| ㊷ | 행마다 키가 다르면 저장 실패 또는 열 유실 | `harvest/gui/trigger/monitor.py:_extract_result_table()`, `harvest/core/db_conn.py` | 저장 열을 첫 행의 키로만 정했다. CSV는 `ValueError`, SQL은 뒤 행에만 있는 열을 조용히 버리고 중첩 값·bool은 입력에 실패 | 전체 행의 키와 값으로 열·타입 결정, dict·list는 JSON 문자열. 이어 쓰는 테이블에 없는 열이 있으면 새 테이블에 저장. PostgreSQL 15·MySQL 8.4로 확인 | - |
| ㊸ | 중첩 JSON 값이 있으면 정제가 항상 실패 | `harvest/core/preprocess.py` | `v in _NULL_VALUES`가 dict·list에서 `TypeError` | None·문자열만 null 표기와 대조 | - |
| ㊹ | 컬럼 지정 없는 json/xml에서 객체 1개 응답이 "수집 데이터 없음" | `harvest/crawler/engine.py:get_result()` | dict를 그대로 돌려줬고 화면은 list만 받는다 | dict를 1행 목록으로 감쌈(빈 객체는 0건) | - |
| ㊺ | 실행 중인 수집이 다른 작업으로 교체돼 반복 스케줄 정지 | `harvest/gui/trigger/main_window.py` | 완료 모달이 열린 사이나 시작 지연 중 스케줄이 발동하면 뒤이은 시작이 워커를 중단·교체했고, 중단된 스케줄은 재예약되지 않았다 | `_busy`가 True면 대기 큐에 등록. 큐 소비는 `_on_finished()`의 `finally` 한 곳, 후처리 예외에도 재예약 | - |
| ㊻ | MySQL 덮어쓰기 중 입력이 실패하면 기존 테이블 유실 | `harvest/core/db_conn.py:_replace_mysql_table()` | `DROP → CREATE → INSERT`인데 MySQL DDL은 바로 확정된다 | 임시 테이블에 넣은 뒤 `RENAME TABLE`로 교체(`ALTER` 권한 필요). 이전 테이블을 지울 수 없으면(외래 키 참조) 이름을 되돌리고 저장 실패. MySQL 8.4에서 입력 실패·외래 키 참조 시 보존 확인 | - |
| ㊼ | 렌더링 수집 중지 시 chromedriver·Chrome 프로세스 누적 | `harvest/crawler/worker.py:_terminate_process()` | Windows의 `terminate()`는 자식 프로세스만 끝낸다 | 먼저 `taskkill /F /T`로 하위까지 종료. Windows 확인 필요 | - |
| ㊽ | 스케줄이 늦게 실행될 수 있음 | `harvest/gui/trigger/scheduler.py` | 최대 7일짜리 타이머의 5% 오차와 PC 절전 | 60초 단위로 남은 시간을 다시 계산, 이른 만료는 재등록. 절전 복귀는 Windows 확인 필요 | - |
| ㊾ | `git clone` 설치본이 `ModuleNotFoundError: harvest.config.env`로 기동 실패 | `.gitignore` | 가상환경용 `env/` 규칙이 `harvest/config/env/`까지 제외 | 폴더는 추적하고 `database.ini`만 제외 | - |
| ㊿ | `request_info.json`이 없거나 비면 기동 중 `TypeError` | `harvest/app.py` | 기본값 블루프린트의 `conditions`가 `None`인 채 창을 만듦 | 쓸 수 있는 설정이 없으면 안내창을 띄우고 종료(`exit_if_no_blueprint()`) | - |
| (51) | SOCKS 프록시를 고르면 수집이 `Unsupported scheme`으로 실패 | `harvest/gui/trigger/session.py` | Scrapy가 SOCKS를 지원하지 않는데 선택지에 있었음 | 선택지를 HTTP·HTTPS로 제한. 이전에 SOCKS로 저장한 스케줄은 계속 실패하므로 다시 저장 | - |

---

## 2. 미해결·보류 이슈 (3건)

### ㉝ 수집 자식 프로세스 행(hang) 감지 없음 — ❌ 미해결 (2026-10-16)

- **위치**: `harvest/crawler/worker.py`(`MultiprocessWorker`의 큐 폴링 루프)
- **상세**: 전체 수집 타임아웃도, 마지막 메시지 이후 무응답을 감지하는 워치독도 없다. Selenium 세션이 멈추는 등 자식 프로세스가 응답하지 않으면 GUI가 "수집 중"에 고착되고, 대기 큐와 스케줄도 다음으로 넘어가지 못한다.
- **필요 조치**: 수동 중지 외 복구 경로가 없다. 무응답 시간 기준의 워치독과 강제 종료 후 aborted 처리를 검토한다(수집 실행 에러 처리 작업 범위 밖이라 보류, [ARCHITECTURE.md](ARCHITECTURE.md) §5 알려진 한계).

### ㉚ 이미 배포된 앱의 옛 플러그인 사본이 `import engine`으로 실패 — ❌ 미해결 (2026-10-15)

- **위치**: 고객 PC의 `%LOCALAPPDATA%\<AppName>\login\000021.py`(개발 폴더의 같은 이름 파일은 `from harvest.crawler import engine`으로 수정함)
- **상세**: 폴더 재구성으로 `engine`이 최상위 모듈이 아니라 `harvest.crawler.engine`이 됐다. 플러그인은 앱 데이터 폴더에 최초 1회 시딩된 뒤 그 사본이 우선하므로, 업그레이드 설치만으로는 옛 사본이 교체되지 않는다. 옛 사본(`import engine`을 쓰는 로그인 플러그인)은 `ModuleNotFoundError`로 로드에 실패해 해당 고객의 로그인 수집이 중단된다. 나머지 플러그인(render·refine·다른 login)은 프로젝트 모듈을 import하지 않아 영향이 없다.
- **필요 조치**: 해당 seq_no를 쓰는 고객의 앱 데이터 폴더 사본을 새 파일로 교체한다. 호환용 최상위 `engine` 모듈을 두는 방안은 검토했으나 루트에 파일을 남기지 않기로 해 채택하지 않았다.

### ㉙ 로그인 인증 수집의 스케줄러 연동 미구현 — ⏸ 보류 (2026-07-23)

- **위치**: `harvest/gui/trigger/toolbar.py`의 `GlobalToolbarTriggers._actual_start()`(반영됨, `a0be22f`) vs
  `harvest/gui/trigger/scheduler.py`의 `SchedulerPageTriggers._apply_schedule()`/`_run_now()`(미반영)
- **상세**: 매뉴얼 "시작" 흐름은 인증 관리 페이지(`AuthManagerPage`)에 입력된 로그인 정보
  (`loginUrl`/`id`/`password`)를 `_actual_start()`가 `task["conditions"]["login"]`에 실시간
  반영하도록 구현됨(`request_info.json` 파일에는 쓰지 않고 이번 실행 task에만 반영). 반면
  스케줄 실행(`_run_now()`)은 `BlueprintStorage().get(seq_no)`로 얻은 블루프린트에 `self.sched_task.update(s)`를 덮어 쓰는 방식으로
  별도 구성되는데, `s`(등록 시점에 저장된 스케줄 dict)에는 로그인 정보가 전혀 없어 결국
  블루프린트의 `conditions.login`(대개 `id`/`password`가 `null`)만 그대로
  쓰임 — 로그인 인증이 필요한 수집을 스케줄로 등록해도 실제 자격증명 없이 실행되어 로그인
  실패로 수집이 중단될 수 있음.
- **보류 사유·필요 조치**: 스케줄은 무인 실행(이슈 ⑱ 참고)이라 매뉴얼 흐름처럼 "실행 시점의
  위젯 값"을 읽는 방식은 부적합 — 이미 같은 이유로 정제 규칙(`refine_rules`)이 스케줄 등록
  시점(`_apply_schedule()`)에 체크박스 상태를 스냅샷해 스케줄 dict에 저장하는 방식을 쓰고
  있으므로, 로그인 정보도 동일 패턴(등록 시점 스냅샷 → `_save_schedules_to_json()`으로 영속화
  → `_run_now()`에서 `sched_task["conditions"]["login"]`에 명시적 병합)을 적용하는 방향으로
  검토됨. DB 저장 자격증명(`db_pw`)도 이미 평문으로 스케줄 JSON에 저장되고 있어 새로운 보안
  리스크는 아님. 사용자와 우선순위 논의 후 착수 예정이라 별도 조치 없이 보류.

---

## 3. 보안·운영 관찰

- **`harvest/config/env/database.ini`에 DB 접속 정보(PostgreSQL·MongoDB, 비밀번호 포함)가 평문으로 존재**한다.
  git 미추적 상태이지만, 그 이유가 Python 템플릿 `.gitignore`의 `env/` 규칙(가상환경용)에
  **우연히** 걸렸기 때문 → `.gitignore`에 명시적 등록 권장
- `ROBOTSTXT_OBEY=True`인 반면 봇 UA 행세·랜덤 쿠키·프록시 로테이션 미들웨어가
  공존 — 사용 정책 정리 필요
- **테스트 코드 0개** — 검증용으로 작성했던 미들웨어 테스트 8건은 검증 완료 후
  정책에 따라 저장소에서 제거됨 (PR #6). `preprocess.DataRefiner`,
  `utility.generate_combined_urls`가 테스트 도입 최적 지점
- Scrapy 2.16으로 올리면 sync `start_requests()`가 **에러 없이 무시되어 0건 수집**
  (검증 중 실측) — 업그레이드 시 async `start()` 마이그레이션 필수
