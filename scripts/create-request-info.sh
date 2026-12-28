#!/usr/bin/env bash
# DB의 활성 블루프린트(tb_blueprint, active=True)로 harvest/config/request_info.json을 재생성한다.
# 주의: 기존 request_info.json을 덮어쓰므로 저장된 collect_settings 등 GUI 설정이 사라진다.
#       통계 이력도 초기화한다(*.reset으로 1세대 보관). 앱을 끄고 실행해야 옛 이력이 다시 저장되지 않는다.
#
# 사용법:
#   ./scripts/create-request-info.sh          # 어느 폴더에서 실행해도 저장소 루트 기준으로 동작
#
# 환경변수: PYTHON  실행할 인터프리터 (미지정 시 .venv/bin/python → python3 순으로 찾는다)
set -euo pipefail

readonly SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
readonly PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# harvest 패키지는 저장소 루트에서 -m으로 실행해야 import된다.
cd "$PROJECT_DIR"

if [[ -n "${PYTHON:-}" ]]; then
  interpreter="$PYTHON"
elif [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  interpreter="$PROJECT_DIR/.venv/bin/python"
else
  interpreter="python3"
fi

exec "$interpreter" -m harvest.config.create_request_info "$@"
