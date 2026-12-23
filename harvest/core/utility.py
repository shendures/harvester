import sys
import os
import re
import itertools
import contextlib
import uuid
from collections import Counter
import urllib.parse
from typing import Optional, Any
import json

# 페이지 규칙 '${page:start:step}' (음수 포함)과, 지원을 중단한 끝 값 포함 형식
_PAGE_RULE = re.compile(r'\$\{page:(-?\d+):(-?\d+)\}')
_LEGACY_PAGE_RULE = re.compile(r'\$\{page:-?\d+:-?\d+:-?\d+\}')
MAX_PAGES = 1000        # 페이지 연쇄 1개의 안전 상한
MAX_EMPTY_PAGES = 3     # 연속으로 이만큼 빈 페이지가 나오면 연쇄를 중단


def resource_path():
    '''
    실행 프로그램이 바라보고 있는 root 경로
    '''
    if hasattr(sys, '_MEIPASS'):
        # 빌드된 .exe 실행 환경
        return sys._MEIPASS
    else:
        # 일반 .py 실행 환경: harvest/core/utility.py → 저장소 루트
        return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def get_app_name(default: str = "CollectorApp") -> str:
    '''
    앱 데이터 폴더(LOCALAPPDATA 등)명으로 쓸 이름을 결정합니다.

    build-exe.ps1의 `-AppName`은 PyInstaller `--name`으로 exe 파일명을 정하는데,
    빌드된 exe에서 sys.executable이 그 실행 파일 경로를 그대로 가리키므로
    파일명(확장자 제외)을 읽으면 `-AppName`과 동일한 값을 얻을 수 있습니다.
    일반 .py 실행 환경에서는 sys.frozen이 없어 고정 기본값을 반환합니다.
    '''
    if getattr(sys, 'frozen', False):
        return os.path.splitext(os.path.basename(sys.executable))[0]
    return default


def data_dir(app_name: Optional[str] = None) -> str:
    '''
    앱이 실제로 읽고 쓰는 활성 데이터 폴더 경로를 반환합니다.

    - 운영(빌드된 .exe, sys._MEIPASS 존재): 쓰기 가능한 사용자별 폴더.
        Windows → %LOCALAPPDATA%\\<app_name>, 그 외 → ~/.config/<app_name>
    - 개발(.py 실행): 프로젝트(저장소) 경로(resource_path())를 그대로 사용 —
      편집한 파일이 곧 실행되는 파일이 되어 브레이크포인트·Step Into가 정상 동작하고,
      seed 복사본이 없어 stale 문제가 발생하지 않습니다.

    resource_path()가 "배포 기본값(read-only) 위치"라면, 이 함수는 "실제로 읽고
    쓰는 활성 데이터 위치"입니다 — 운영에서만 둘이 갈라집니다.
    '''
    if hasattr(sys, '_MEIPASS'):
        if sys.platform == 'win32':
            root = os.getenv("LOCALAPPDATA", os.path.expanduser("~"))
        else:
            root = os.path.join(os.path.expanduser("~"), ".config")
        return os.path.join(root, app_name or get_app_name())
    return resource_path()


def asset_path(*parts: str) -> str:
    '''harvest/assets 아래 정적 자원(아이콘 등)의 경로. 개발과 exe가 같은 상대 구조를 쓴다.'''
    return os.path.join(resource_path(), "harvest", "assets", *parts)


def config_dir() -> str:
    '''수집 설정(request_info.json, render/login/refine 규칙)의 배포 기본값 위치.'''
    return os.path.join(resource_path(), "harvest", "config")


def config_data_dir(app_name: Optional[str] = None) -> str:
    '''
    수집 설정을 실제로 읽고 쓰는 폴더.

    운영(exe)은 data_dir()의 앱 데이터 폴더, 개발은 config_dir() 자체를 써서
    저장소 파일을 그대로 편집·실행하고 루트에 사본이 생기지 않게 한다.
    '''
    if hasattr(sys, '_MEIPASS'):
        return data_dir(app_name)
    return config_dir()


@contextlib.contextmanager
def atomic_open(path: str, **open_kwargs):
    """임시 파일에 다 쓴 뒤 교체한다 — 쓰다 실패하면 기존 파일은 그대로 남는다."""
    tmp_path = f"{path}.{uuid.uuid4().hex[:8]}.tmp"   # 같은 대상을 쓰는 호출끼리 겹치지 않게 한다
    try:
        with open(tmp_path, "x", **open_kwargs) as f:
            yield f
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def transform_to_json(_variable):
    if isinstance(_variable, dict):
        print("데이터가 이미 dict 형태입니다. (Pass)")
        return _variable

    elif isinstance(_variable, str):
        try:
            converted_data = json.loads(_variable)
            return converted_data
        except json.JSONDecodeError:
            print("오류: 입력된 텍스트가 올바른 JSON 형식이 아닙니다.")
            return None

    else:
        print(f"지원하지 않는 타입입니다: {type(_variable)}")
        return _variable

def update_empty_value(value):
    if value == '':
        return None
    return value


def resolve_csv_encoding(label: str) -> str:
    """"인코딩" 콤보박스 표시값을 open()이 받는 코덱명으로 변환합니다.
    인식할 수 없는 값(빈 문자열, 구버전 데이터 등)은 기존 하드코딩 동작과
    동일하게 'utf-8-sig'로 안전하게 대체합니다."""
    return {
        "UTF-8": "utf-8",
        "UTF-8 BOM": "utf-8-sig",
        "CP949 (EUC-KR)": "cp949",
    }.get(label, "utf-8-sig")


def to_forward_slash(value):
    return value.replace("\\", "/")


def generate_combined_urls(url_template):
    """
    URL 템플릿의 '${keywords:item1,item2,...}' (목록 확장) 패턴을 전개합니다.
    '${page:start:step}' (페이지네이션) 패턴은 끝 페이지가 없으므로 그대로 남기며,
    스파이더가 build_page_url()로 한 페이지씩 만듭니다.

    Args:
        url_template (str): 패턴이 포함된 URL 문자열.

    Returns:
        list: URL(또는 페이지 템플릿) 문자열 리스트.

    Raises:
        ValueError: 끝 값이 있는 이전 형식이거나 step이 0인 경우.
    """
    if _LEGACY_PAGE_RULE.search(url_template):
        raise ValueError("'${page:시작:증가:끝}' 형식은 지원하지 않습니다. 끝 값을 지워 '${page:시작:증가}'로 수정해 주세요.")
    page_match = _PAGE_RULE.search(url_template)
    if page_match and int(page_match.group(2)) == 0:
        raise ValueError("'${page:시작:증가}'의 증가 값은 0일 수 없습니다.")

    # 패턴: ${keywords:특정 문자1,특정 문자2,...}
    # 그룹 1: ${...} 전체, 그룹 2: 내부 콤마로 구분된 문자열 (서울,인천)
    # '#번호'가 붙은 패턴은 같은 번호끼리 같은 순번의 값을 씁니다(apply_keywords의 반복 자리).
    list_pattern = r'(\$\{keywords(#\d+)?:([^{}]+?)\})'

    list_matches = re.findall(list_pattern, url_template)

    if not list_matches:
        return [url_template]

    substitution_data = []
    group_sizes = {}

    for index, (full_match, tag, items_str) in enumerate(list_matches):
        items_list = [item.strip() for item in items_str.split(',')]
        group = tag or index
        if group_sizes.setdefault(group, len(items_list)) != len(items_list):
            raise ValueError("같은 '#번호'의 키워드 목록은 개수가 같아야 합니다.")
        substitution_data.append((full_match, group, items_list))

    # 모든 목록 패턴의 값들 (예: ['서울', '인천'])에 대해 데카르트 곱 생성
    # (예: [('서울',), ('인천',)])
    value_combinations = itertools.product(*(range(size) for size in group_sizes.values()))

    final_urls = []

    for combo in value_combinations:
        temp_url = url_template
        picked = dict(zip(group_sizes, combo))

        for full_match, group, items_list in substitution_data:
            temp_url = temp_url.replace(full_match, items_list[picked[group]], 1)

        final_urls.append(temp_url)

    return final_urls


# 화면에서 입력한 키워드가 들어가는 예약 자리 '${input1}', '${input2:설명}' … — ${keywords:...}는 건드리지 않는다.
KEYWORD_SLOT = re.compile(r"\$\{input([^{}:]*)(?::([^{}<>]*))?\}")

_SLOT_NUMBER = re.compile(r"[1-9][0-9]*")


def keyword_slots(url: str) -> list[str]:
    """URL의 올바른 키워드 자리 번호를 숫자순으로 돌려줍니다."""
    numbers = {n for n, _ in KEYWORD_SLOT.findall(url or "") if _SLOT_NUMBER.fullmatch(n)}
    return sorted(numbers, key=int)


def keyword_labels(url: str) -> dict[str, str]:
    """키워드 자리에 적은 설명을 {번호: 설명}으로 돌려줍니다. 설명 없는 자리는 뺍니다."""
    return {n: label.strip() for n, label in KEYWORD_SLOT.findall(url or "") if label.strip()}


def apply_keywords(url: str, task: dict) -> str:
    """
    URL의 예약 자리를 task["keywords"][번호]의 목록으로 바꿔 '${keywords:a,b}' 형태로 돌려줍니다.
    목록 전개는 generate_combined_urls()가 맡습니다. 키워드는 GET과 POST의 경로에서는
    퍼센트 인코딩하고, POST의 '?' 뒤 JSON에서는 문자열 이스케이프합니다(따옴표 안 자리 전용).

    Raises:
        ValueError: 자리 번호가 잘못됐거나 중복되거나, 넣을 키워드가 없는 경우.
    """
    numbers = KEYWORD_SLOT.findall(url)
    # 설명 안의 '}'는 자리를 일찍 닫아 짝 없는 '}'를 남긴다.
    rest = KEYWORD_SLOT.sub("", url)
    if url.count("${input") != len(numbers) or (keyword_labels(url) and rest.count("{") != rest.count("}")):
        raise ValueError("키워드 자리 표기가 잘못됐습니다. 설명에는 '{', '}', '<', '>'를 쓸 수 없습니다.")
    if not numbers:
        return url
    if not all(_SLOT_NUMBER.fullmatch(n) for n, _ in numbers):
        raise ValueError("키워드 자리는 '${input1}', '${input2}'처럼 1 이상의 번호를 붙여야 합니다.")
    repeated = {n for n, count in Counter(n for n, _ in numbers).items() if count > 1}
    saved = task.get("keywords") if task.get("use_keyword") else None
    saved = saved if isinstance(saved, dict) else {}
    is_post = (task.get("conditions") or {}).get("method") == "POST"

    def _fill(match):
        keywords = [word for word in saved.get(match.group(1)) or [] if word]
        if match.group(1) in repeated:
            # 전개 때의 strip()으로 자리마다 값이 달라지지 않게 먼저 없앤다.
            keywords = [word.strip() for word in keywords if word.strip()]
        if not keywords:
            raise ValueError(f"'{match.group(0)}'에 입력된 키워드가 없습니다. 화면에서 키워드를 입력해 주세요.")
        # 설명에 든 '?'를 URL의 '?'로 세지 않게 앞쪽 자리를 지우고 본다.
        if is_post and "?" in KEYWORD_SLOT.sub("", match.string[:match.start()]):
            # '?'는 get_json_form()의 분리 기준, 중괄호·쉼표는 목록 패턴의 경계라 \uXXXX로 숨긴다.
            words = [json.dumps(word, ensure_ascii=False)[1:-1]
                     .replace("?", "\\u003f").replace("{", "\\u007b").replace("}", "\\u007d").replace(",", "\\u002c")
                     for word in keywords]
        else:
            words = [urllib.parse.quote(word, safe="") for word in keywords]
        tag = f"#{match.group(1)}" if match.group(1) in repeated else ""
        return f"${{keywords{tag}:{','.join(words)}}}"

    return KEYWORD_SLOT.sub(_fill, url)


def has_page_rule(url: str) -> bool:
    """URL에 '${page:start:step}' 페이지 규칙이 있는지 확인합니다."""
    return _PAGE_RULE.search(url) is not None


def build_page_url(url_template: str, index: int) -> str:
    """페이지 규칙을 index(0부터)번째 페이지 번호(start + index * step)로 치환합니다."""
    match = _PAGE_RULE.search(url_template)
    page_number = int(match.group(1)) + index * int(match.group(2))
    return url_template.replace(match.group(0), str(page_number))


def page_url_regex(url_template: str) -> re.Pattern:
    """페이지 템플릿에서 만들어질 수 있는 모든 URL과 일치하는 정규식을 만듭니다."""
    rule = _PAGE_RULE.search(url_template).group(0)
    return re.compile(r"-?\d+".join(re.escape(part) for part in url_template.split(rule)))


def count_field_fill(records: list) -> tuple:
    """추출된 레코드의 (전체 필드, 빈 필드, 값이 하나라도 있는 행) 수를 센다.
    None·공백·null 표기는 빈 값이며, dict가 아닌 레코드는 건너뛴다."""
    cells = empty = non_empty = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        blanks = sum(1 for v in record.values()
                     if v is None or (isinstance(v, str) and v.strip().lower() in ("", "none", "null", "n/a")))
        cells += len(record)
        empty += blanks
        non_empty += len(record) > blanks
    return cells, empty, non_empty


def get_target(data: Any, target: str) -> Optional[Any]:
    """
    중첩된 dict/list 구조에서 target 키의 값을 찾아 반환.

    - target에 점(.)이 포함되어 있으면 경로 탐색(예: "b.a")을 수행하여 맨 마지막 값을 반환합니다.
    - target에 점(.)이 없으면, 재귀적으로 구조를 탐색하여 target 키의 첫 번째 일치 값을 반환합니다.
    """

    if isinstance(data, dict) and isinstance(target, str) and '.' in target:
        keys = target.split('.')
        current_node = data

        try:
            for key in keys:
                if not isinstance(current_node, dict):
                    return None

                current_node = current_node[key]

            return current_node
        except KeyError:
            return None
        except Exception:
            return None

    results = []

    def _search(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == target:
                    results.append(value)
                _search(value)
        elif isinstance(node, list):
            for item in node:
                _search(item)

    _search(data)

    # 원본 함수의 반환 방식: 첫 번째 결과만 반환 (리스트가 비어있으면 None 반환하여 IndexError 방지)
    return results[0] if results else None


