from harvest.core import db_conn
import os
import json
from harvest.core import utility
from harvest.core import customized_settings
from harvest.core.conf import BACKUP_SUFFIX, LEGACY_STATS_HISTORY_FILENAME, STATS_HISTORY_FILENAME

RESET_SUFFIX = ".reset"

# build-exe.ps1에 내장된 매니페스트 코드도 이 쿼리로 request_info.json을 생성하므로 여기 한 곳에서만 관리한다.
ACTIVE_BLUEPRINT_QUERY = (
    "select seq_no, titles, spiders, urls, callback_urls, conditions, needs_cleaning, use_keyword "
    "from tb_blueprint where active = True"
)

def map_blueprints_to_request_info(blueprint_list):
    """
    DB row(리스트 내 딕셔너리)를 request_info.json 스키마로 매핑합니다.
    파일을 쓰지 않는 순수 함수 — build-exe.ps1 내장 매니페스트 코드 등이 재사용합니다.
    """
    request_info_setting_list = []

    for request_info in blueprint_list:
        settings = customized_settings.get_request_settings()

        settings["seq_no"] = request_info.get("seq_no")
        settings["title"] = request_info.get("titles")  # DB 컬럼명이 titles인 경우
        settings["url"] = request_info.get("urls")
        settings["callback_url"] = request_info.get("callback_urls")
        settings["conditions"] = utility.transform_to_json(request_info.get("conditions"))

        settings["spiders"] = request_info.get("spiders")
        settings["needs_cleaning"] = request_info.get("needs_cleaning")
        settings["use_keyword"] = bool(request_info.get("use_keyword"))
        request_info_setting_list.append(settings)

    return request_info_setting_list

def _move_stats_history(moved: list):
    """통계 이력을 '이름.reset'으로 옮기고(1세대 보관) 옮긴 경로를 moved에 담습니다."""
    for name in (LEGACY_STATS_HISTORY_FILENAME, STATS_HISTORY_FILENAME + BACKUP_SUFFIX, STATS_HISTORY_FILENAME):
        path = os.path.join(utility.config_dir(), name)
        if os.path.exists(path):
            os.replace(path, path + RESET_SUFFIX)
            moved.append(path)

def create_request_info_setting_file(blueprint_list, save_file_nm):
    """
    수집 정보 설정 파일을 생성합니다.
    blueprint_list: 리스트 내 딕셔너리 형태의 데이터
    """
    # DB 조회가 실패해도 빈 목록이 오므로, 비어 있으면 기존 설정과 이력을 건드리지 않는다.
    if not blueprint_list:
        raise ValueError("조회된 블루프린트가 없어 설정 파일을 만들지 않습니다. DB 연결과 active 값을 확인하세요.")
    request_info_setting_list = map_blueprints_to_request_info(blueprint_list)

    save_path_local = os.path.join(utility.config_dir(), f"{save_file_nm}.json")
    tmp_path = save_path_local + ".tmp"
    moved = []
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(request_info_setting_list, f, ensure_ascii=False, indent=4)
        _move_stats_history(moved)
        # 이력을 모두 옮긴 뒤에 설정을 바꿔, 새 설정에 옛 통계가 섞이지 않게 한다.
        os.replace(tmp_path, save_path_local)
    except Exception:
        for path in moved:
            os.replace(path + RESET_SUFFIX, path)
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    for path in moved:
        print(f"통계 이력 초기화: {os.path.basename(path)} → {os.path.basename(path)}{RESET_SUFFIX}")

if __name__ == "__main__":

    db_env = db_conn.get_params("PostgreSQL")
    blueprint_list = db_conn.read_db_data(db_env, ACTIVE_BLUEPRINT_QUERY)
    if isinstance(blueprint_list, list):
        request_info_setting_list = create_request_info_setting_file(blueprint_list, "request_info")
    else:
        print("❌ 데이터 로드 실패: 반환된 데이터가 리스트 형태가 아닙니다.")