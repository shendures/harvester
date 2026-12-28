# -*- coding: utf-8 -*-
"""
DB 연결 / 검증 / 읽기 / 저장 유틸리티

지원 DB: PostgreSQL, MySQL, MongoDB

[수정 이력]
- _check_db_table_exists : 커넥션/엔진 누수 수정, 오류 처리 추가
- read_db_data            : PostgreSQL engine dispose 추가,
                            MongoDB client finally 보장,
                            패스워드 URL 인코딩 적용
- save_db                 : data 빈 리스트 사전 검증,
                            MongoDB client.close() finally 보장,
                            PostgreSQL engine dispose finally 추가,
                            패스워드 URL 인코딩 전 함수 적용
- _build_sql_url          : 패스워드 특수문자 인코딩을 한 곳에서 처리하는
                            내부 헬퍼 신설 (중복 제거)
- DBConnectionError       : 연결 문제로 작업을 중단했음을 알리는 예외. 재시도하지 않고
                            즉시 중단하며, 덮어쓰기는 한 트랜잭션(MongoDB는 임시 컬렉션 교체)으로 처리
"""

import json
import logging
import urllib.parse
import uuid

from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, OperationFailure
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy import (
    create_engine, MetaData, Table, Column, inspect,
    Integer, Double, Text, BigInteger, text,
)
from harvest.config.env import config

logger = logging.getLogger(__name__)

# 접속 대기 시간 — 끊긴 DB에서 저장·확인이 오래 매달리지 않게 한다
DB_CONNECT_TIMEOUT_SECONDS = 3

INT32_MAX = 2_147_483_647
INT64_MAX = 2 ** 63 - 1          # signed BIGINT 상한 — 넘는 정수는 문자열로 저장한다
DOUBLE_EXACT_INT_MAX = 2 ** 53   # 이보다 큰 정수는 double로 바꾸면 값이 달라진다
# MySQL 테이블 이름은 64자까지라, 임시 이름을 만들 때 원래 이름을 이만큼만 쓴다
MYSQL_TEMP_NAME_PREFIX_LEN = 40

# pymysql 연결 오류 코드: 서버에 못 닿음(2002·2003), 서버 사라짐(2006), 연결 끊김(2013), 연결 종료(2055)
_MYSQL_CONNECTION_ERROR_CODES = frozenset({2002, 2003, 2006, 2013, 2055})
# PostgreSQL SQLSTATE: 08 = 연결 예외, 57P01~57P03 = 관리자 종료·충돌 종료·연결 불가
_PG_CONNECTION_SQLSTATES = ("08", "57P01", "57P02", "57P03")


class DBConnectionError(RuntimeError):
    """DB 연결 문제(끊김·접속 실패)로 작업을 중단했음을 나타낸다. 재시도하지 않는다."""


def _is_connection_error(exc: Exception) -> bool:
    """예외가 연결 문제(끊김·접속 실패)인지 판별한다. 제약 위반·권한·문법 오류는 해당하지 않는다."""
    if isinstance(exc, ConnectionFailure):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    orig_args = getattr(exc.orig, "args", None)
    if orig_args and isinstance(orig_args[0], int):          # pymysql: 오류 코드가 첫 인자
        return orig_args[0] in _MYSQL_CONNECTION_ERROR_CODES
    pg_code = getattr(exc.orig, "pgcode", None)
    if pg_code is not None:                                   # psycopg2: SQL 오류는 SQLSTATE가 있다
        return pg_code.startswith(_PG_CONNECTION_SQLSTATES)
    return isinstance(exc, (OperationalError, InterfaceError))   # 코드 없는 오류는 연결 단계 실패만 해당



# ══════════════════════════════════════════════════════
#  내부 헬퍼
# ══════════════════════════════════════════════════════
def _build_sql_url(db_info: dict) -> str:
    """
    SQL 계열(PostgreSQL / MySQL) 연결 URL을 안전하게 조립합니다.

    패스워드에 포함된 특수문자를 urllib.parse.quote_plus로 인코딩합니다.
    기존 코드에서 _check_db_table_exists, read_db_data, save_db 각각
    raw 패스워드를 직접 URL에 삽입하던 문제를 이 헬퍼 한 곳에서 처리합니다.
    """
    driver = "mysql+pymysql" if db_info["db_env"] == "MySQL" else "postgresql"
    safe_pw = urllib.parse.quote_plus(str(db_info.get("password", "")))
    return (
        f'{driver}://{db_info["user"]}:{safe_pw}'
        f'@{db_info["host"]}:{db_info["port"]}/{db_info["database"]}'
    )


def _build_mongo_uri(db_info: dict) -> str:
    """
    MongoDB 연결 URI를 조립합니다.
    user / password 가 모두 있을 때만 인증 URI를 사용합니다.
    """
    user     = (db_info.get("user") or "").strip()
    password = (db_info.get("password") or "").strip()
    host     = db_info["host"]
    port     = db_info["port"]

    if user and password:
        safe_pw = urllib.parse.quote_plus(password)
        return f"mongodb://{user}:{safe_pw}@{host}:{port}/?authSource=admin"
    return f"mongodb://{host}:{port}/"


def _run_sql_query(db_info: dict, connect_args: dict, query: str) -> list[dict]:
    """
    PostgreSQL / MySQL 공용 쿼리 실행 헬퍼.
    connect_args만 호출 측(read_db_data)에서 dialect별로 다르게 조립해 넘깁니다.
    """
    engine = None
    try:
        engine = create_engine(_build_sql_url(db_info), connect_args=connect_args, pool_pre_ping=True)
        with engine.connect() as conn:
            result = conn.execute(text(query))
            keys   = result.keys()
            return [dict(zip(keys, row)) for row in result.fetchall()]
    finally:
        if engine is not None:
            engine.dispose()


def _write_sql_table(db_info: dict, data: list[dict], mode: str,
                      connect_args: dict, schema: str | None, error_label: str) -> None:
    """
    PostgreSQL / MySQL 공용 테이블 저장 헬퍼.
    connect_args(dialect별 접속 옵션)와 schema(PostgreSQL만 사용)는
    호출 측(save_db)에서 조립해 넘깁니다.
    """
    engine = None
    try:
        engine = create_engine(
            _build_sql_url(db_info),
            connect_args={**connect_args, "connect_timeout": DB_CONNECT_TIMEOUT_SECONDS},
            pool_pre_ping=True,
        )

        # 행마다 키가 다를 수 있어 전체 행의 키를 열로 쓴다
        names = _column_names(data)
        types = {k: _infer_col_type([row.get(k) for row in data]) for k in names}
        rows  = [{k: _to_sql_value(row.get(k), types[k]) for k in names} for row in data]

        def _define_table(name: str) -> Table:
            table_kwargs = {"schema": schema} if schema else {}
            return Table(name, MetaData(), *[Column(k, types[k]) for k in names], **table_kwargs)

        if db_info["db_env"] == "MySQL" and mode == "overwrite":
            _replace_mysql_table(engine, _define_table, db_info["save_data_nm"], rows)
            return

        dynamic_table = _define_table(db_info["save_data_nm"])

        # 삭제·생성·입력을 한 트랜잭션으로 묶어, 중간에 실패하면 기존 테이블이 남게 한다
        with engine.begin() as conn:
            if mode == "overwrite":
                dynamic_table.drop(conn, checkfirst=True)
            dynamic_table.create(conn, checkfirst=True)
            conn.execute(dynamic_table.insert(), rows)

    except Exception as e:
        if _is_connection_error(e):
            raise DBConnectionError(f"{error_label} DB 연결 오류로 저장을 중단했습니다: {e}") from e
        raise RuntimeError(f"{error_label} DB 저장 중 오류 발생: {e}") from e
    finally:
        if engine is not None:
            engine.dispose()


def _replace_mongo_collection(database, name: str, data: list[dict]) -> None:
    """임시 컬렉션에 먼저 쓴 뒤 이름을 바꿔 교체한다 — 쓰는 도중 실패해도 기존 컬렉션이 남는다."""
    temp_name = f"{name}__saving_{uuid.uuid4().hex[:8]}"
    temp      = database.get_collection(temp_name)
    try:
        temp.insert_many([dict(d) for d in data])   # pymongo가 넘긴 dict에 _id를 붙인다
        temp.rename(name, dropTarget=True)
    except Exception:
        try:
            database.drop_collection(temp_name)
        except Exception as cleanup_error:   # 연결이 끊긴 상태면 정리도 실패한다 — 원래 오류가 더 중요하다
            logger.warning("[_replace_mongo_collection] 임시 컬렉션 정리 실패 (%s): %s", temp_name, cleanup_error)
        raise


def _replace_mysql_table(engine, define_table, name: str, rows: list[dict]) -> None:
    """임시 테이블에 다 넣은 뒤 이름을 바꿔 교체한다 — MySQL은 DROP이 바로 확정돼 트랜잭션으로 되돌릴 수 없다."""
    suffix    = uuid.uuid4().hex[:8]
    temp_name = f"{name[:MYSQL_TEMP_NAME_PREFIX_LEN]}__saving_{suffix}"
    old_name  = f"{name[:MYSQL_TEMP_NAME_PREFIX_LEN]}__old_{suffix}"
    quote     = engine.dialect.identifier_preparer.quote_identifier
    temp      = define_table(temp_name)

    def _execute(statement: str) -> None:
        with engine.begin() as conn:
            conn.execute(text(statement))

    try:
        with engine.begin() as conn:
            temp.create(conn)
            conn.execute(temp.insert(), rows)
        with engine.connect() as conn:
            existed = inspect(conn).has_table(name)
        swap_in = f"{quote(temp_name)} TO {quote(name)}"
        if not existed:
            _execute(f"RENAME TABLE {swap_in}")
            return
        _execute(f"RENAME TABLE {quote(name)} TO {quote(old_name)}, {swap_in}")   # 한 문장이라 함께 바뀐다
        try:
            _execute(f"DROP TABLE {quote(old_name)}")
        except Exception:
            # 외래 키는 이름이 바뀐 이전 테이블을 따라간다 — 되돌리지 않으면 자식 행이 옛 데이터로 검사된다
            try:
                _execute(f"RENAME TABLE {quote(name)} TO {quote(temp_name)}, {quote(old_name)} TO {quote(name)}")
            except Exception as restore_error:
                logger.error("[_replace_mysql_table] 이전 테이블 복구 실패 — 새 데이터는 %s, 이전 데이터는 %s: %s",
                             name, old_name, restore_error)
            raise
    except Exception:
        try:
            with engine.begin() as conn:
                temp.drop(conn, checkfirst=True)
        except Exception as cleanup_error:   # 연결이 끊긴 상태면 정리도 실패한다 — 원래 오류가 더 중요하다
            logger.warning("[_replace_mysql_table] 임시 테이블 정리 실패 (%s): %s", temp_name, cleanup_error)
        raise


def _column_names(data: list[dict]) -> list[str]:
    """전체 행의 키를 처음 나온 순서대로 모읍니다."""
    return list(dict.fromkeys(k for row in data for k in row))


def _infer_col_type(values: list):
    """
    한 열의 전체 값으로 SQLAlchemy 컬럼 타입을 추론합니다(None 제외).
    PostgreSQL / MySQL save_db 양쪽에서 공통 사용합니다.
    """
    present = [v for v in values if v is not None]
    if not present or not all(isinstance(v, (int, float)) for v in present):   # bool은 int에 포함
        return Text
    if any(isinstance(v, float) for v in present):
        lossy = any(isinstance(v, int) and abs(v) > DOUBLE_EXACT_INT_MAX for v in present)
        return Text if lossy else Double
    if any(not -INT64_MAX - 1 <= v <= INT64_MAX for v in present):
        return Text
    return BigInteger if any(abs(v) > INT32_MAX for v in present) else Integer


def _to_sql_value(value, col_type):
    """드라이버가 받지 못하는 값을 바꿉니다: dict·list는 JSON 문자열, 숫자 열의 bool은 0/1."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool) and col_type is not Text:
        return int(value)
    return value


# ══════════════════════════════════════════════════════
#  공개 API
# ══════════════════════════════════════════════════════
def get_params(section: str) -> dict:
    """database.ini에서 섹션 파라미터 로드"""
    return config.config(section=section)


def _check_db_connect_info(db_info: dict) -> tuple[bool, str]:
    """
    실제 데이터베이스에 연결을 시도하여 정보가 유효한지 검증합니다.

    연결 조건:
        PostgreSQL                   : db_env, host, port, database, schema, user, password
        MySQL                        : db_env, host, port, database, user, password
        비SQL 계열 (MongoDB)          : db_env, host, port, database

    Returns:
        tuple[bool, str]: (성공 여부, 실패 원인 메시지)
                          성공 시 (True, ""), 실패 시 (False, "원인 설명")
    """
    db_env = db_info.get("db_env", "")

    # ── 지원 DB 타입 사전 검증 ──────────────────────────
    SUPPORTED_DB = ("PostgreSQL", "MySQL", "MongoDB")
    if db_env not in SUPPORTED_DB:
        return False, f"지원하지 않는 DB 타입입니다: '{db_env}' (지원: {', '.join(SUPPORTED_DB)})"

    # ── 필수 필드 사전 검증 ──────────────────────────────
    SQL_REQUIRED   = ["db_env", "host", "port", "database", "schema", "user", "password"]
    NOSQL_REQUIRED = ["db_env", "host", "port", "database"]
    required_fields = SQL_REQUIRED if db_env in ("PostgreSQL", "MySQL") else NOSQL_REQUIRED

    if db_env == "MySQL":          # MySQL의 schema는 database와 같아 따로 받지 않는다
        required_fields = [f for f in SQL_REQUIRED if f != "schema"]

    missing = [f for f in required_fields if not str(db_info.get(f, "")).strip()]
    if missing:
        label_map = {
            "db_env": "DB 타입", "host": "호스트", "port": "포트",
            "database": "DB명", "schema": "스키마", "user": "유저", "password": "비밀번호",
        }
        missing_labels = ", ".join(label_map.get(f, f) for f in missing)
        return False, f"필수 항목이 입력되지 않았습니다: {missing_labels}"

    try:
        # ── 1. MongoDB ────────────────────────────────────
        if db_env == "MongoDB":
            uri    = _build_mongo_uri(db_info)
            client = None
            try:
                client = MongoClient(uri, serverSelectionTimeoutMS=DB_CONNECT_TIMEOUT_SECONDS * 1000)
                client.admin.command("ping")
                db_list = client.list_database_names()
                if db_info["database"] in db_list:
                    return True, ""
                return False, f"데이터베이스 '{db_info.get('database')}'를 찾을 수 없습니다."
            finally:
                if client is not None:
                    client.close()

        # ── 2. PostgreSQL / MySQL ─────────────────────────
        else:
            tmp_url = _build_sql_url(db_info)
            connect_args = {"connect_timeout": DB_CONNECT_TIMEOUT_SECONDS}
            schema = db_info.get("schema", "").strip() if db_env == "PostgreSQL" else ""
            if schema:
                connect_args["options"] = f'-csearch_path={schema}'

            tmp_engine = None
            try:
                tmp_engine = create_engine(tmp_url, pool_pre_ping=True, connect_args=connect_args)
                with tmp_engine.connect() as conn:
                    conn.execute(text("SELECT 1"))

                    # ── 스키마 존재 검증 ──────────────────────
                    # search_path 세팅 자체는 잘못된 스키마여도 오류가 발생하지 않으므로
                    # information_schema를 직접 조회하여 스키마 존재 여부를 확인합니다.
                    if schema:
                        row = conn.execute(
                            text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :s"),
                            {"s": schema},
                        ).fetchone()
                        if row is None:
                            return False, f"스키마 '{schema}'를 찾을 수 없습니다."

                return True, ""
            finally:
                if tmp_engine is not None:
                    tmp_engine.dispose()

    except OperationFailure:
        return False, f"데이터베이스 '{db_info.get('database')}'에 대한 접근 권한이 없습니다."

    except ConnectionFailure:
        return False, "서버 연결 실패 — 호스트 주소, 포트 번호, 혹은 방화벽 설정을 확인하세요."

    except Exception as e:
        err_msg = str(e)
        lower   = err_msg.lower()

        if any(k in lower for k in ("timeout", "timed out", "serverselectiontimeouterror")):
            reason = f"호스트({db_info.get('host')})에 연결할 수 없습니다. 호스트 주소 또는 포트를 확인하세요."
        elif any(k in lower for k in ("connection refused", "could not connect", "no route")):
            reason = f"연결이 거부되었습니다. 호스트({db_info.get('host')})와 포트({db_info.get('port')})를 확인하세요."
        elif any(k in lower for k in ("authentication", "access denied", "password", "login")):
            reason = "인증 실패 — 사용자 이름 또는 비밀번호를 확인하세요."
        elif any(k in lower for k in ("invalid schema", "search_path")):
            reason = f"스키마 '{db_info.get('schema')}'를 찾을 수 없습니다."
        elif any(k in lower for k in ("unknown database", "does not exist")):
            reason = f"데이터베이스 '{db_info.get('database')}'를 찾을 수 없습니다."
        elif "ssl" in lower:
            reason = "SSL/TLS 연결 오류가 발생했습니다. 보안 설정을 확인하세요."
        else:
            reason = err_msg

        return False, reason


def _check_db_table_exists(db_info: dict) -> bool:
    """
    지정한 테이블(컬렉션)이 DB에 존재하는지 확인합니다.

    Returns:
        bool: 존재하면 True, 없으면 False

    Raises:
        DBConnectionError: 연결 문제로 존재 여부를 확인하지 못했을 때 — "없음"으로 오인해
            저장을 이어가면 기존 테이블을 덮어쓸 수 있으므로 호출 측이 중단해야 한다.
    """
    db_env = db_info.get("db_env", "")

    try:
        # ── MongoDB ──────────────────────────────────────
        if db_env == "MongoDB":
            uri    = _build_mongo_uri(db_info)
            client = None
            try:
                client = MongoClient(uri, serverSelectionTimeoutMS=DB_CONNECT_TIMEOUT_SECONDS * 1000)
                collections = client[db_info["database"]].list_collection_names()
                return db_info["save_data_nm"] in collections
            finally:
                # finally에서 항상 close()해 커넥션 누수를 방지합니다.
                if client is not None:
                    client.close()

        # ── PostgreSQL / MySQL ────────────────────────────
        else:
            tmp_url    = _build_sql_url(db_info)
            tmp_engine = None
            try:
                tmp_engine = create_engine(
                    tmp_url, pool_pre_ping=True,
                    connect_args={"connect_timeout": DB_CONNECT_TIMEOUT_SECONDS},
                )
                schema = db_info.get("schema") if db_env == "PostgreSQL" else None
                return inspect(tmp_engine).has_table(db_info["save_data_nm"], schema=schema)
            finally:
                # finally에서 항상 dispose()해 엔진 누수를 방지합니다.
                if tmp_engine is not None:
                    tmp_engine.dispose()

    except Exception as e:
        logger.error("[_check_db_table_exists] 테이블 존재 확인 실패 (%s): %s", db_env, e)
        if _is_connection_error(e):
            raise DBConnectionError(f"{db_env} DB 연결 오류로 테이블 존재를 확인하지 못했습니다: {e}") from e
        return False


def find_missing_columns(db_info: dict, data: list[dict]) -> list[str]:
    """
    이어 쓰려는 SQL 테이블에 없는 데이터 열 이름을 반환합니다.
    테이블이 없거나 MongoDB면 빈 목록입니다.

    Raises:
        DBConnectionError: 연결 문제로 확인하지 못했을 때.
    """
    db_env = db_info.get("db_env", "")
    if db_env == "MongoDB" or not _check_db_table_exists(db_info):
        return []

    engine = None
    try:
        engine = create_engine(
            _build_sql_url(db_info), pool_pre_ping=True,
            connect_args={"connect_timeout": DB_CONNECT_TIMEOUT_SECONDS},
        )
        schema  = db_info.get("schema") if db_env == "PostgreSQL" else None
        columns = inspect(engine).get_columns(db_info["save_data_nm"], schema=schema)
    except Exception as e:
        if _is_connection_error(e):
            raise DBConnectionError(f"{db_env} DB 연결 오류로 테이블 열을 확인하지 못했습니다: {e}") from e
        raise
    finally:
        if engine is not None:
            engine.dispose()

    fold     = str.lower if db_env == "MySQL" else str   # MySQL 열 이름은 대소문자를 구분하지 않는다
    existing = {fold(c["name"]) for c in columns}
    return [k for k in _column_names(data) if fold(k) not in existing]


def read_db_data(db_info: dict, query: str) -> list[dict]:
    """
    DB에서 데이터를 읽어와 리스트 내 딕셔너리 형태로 반환합니다.

    Args:
        db_info (dict): DB 연결 정보
        query   (str) : PostgreSQL → SQL 쿼리문 / MongoDB → 컬렉션 이름

    Returns:
        list[dict]: 조회된 데이터 결과 리스트 (오류 시 빈 리스트)
    """
    db_env      = db_info.get("db_env", "")
    result_data = []

    try:
        # ── 1. PostgreSQL ─────────────────────────────────
        if db_env == "PostgreSQL":
            connect_args = {}
            if db_info.get("schema"):
                connect_args["options"] = f"-csearch_path={db_info['schema']}"
            result_data = _run_sql_query(db_info, connect_args, query)

        # ── 2. MySQL ──────────────────────────────────────
        elif db_env == "MySQL":
            result_data = _run_sql_query(db_info, {"charset": "utf8mb4"}, query)

        # ── 3. MongoDB ────────────────────────────────────
        elif db_env == "MongoDB":
            client = None
            try:
                client = MongoClient(_build_mongo_uri(db_info), serverSelectionTimeoutMS=5000)
                db     = client[db_info["database"]]
                for doc in db[query].find({}):
                    doc.pop("_id", None)
                    result_data.append(doc)
            finally:
                # 예외 발생 시에도 항상 close()되도록 finally에서 처리합니다.
                if client is not None:
                    client.close()

        else:
            logger.error("[read_db_data] 지원하지 않는 DB 환경입니다: %s", db_env)

    except Exception as e:
        logger.error("[read_db_data] DB 읽기 오류 발생 (%s): %s", db_env, e)

    return result_data


def save_db(db_info: dict, data: list[dict], mode: str = "append") -> None:
    """
    수집 데이터를 DB에 저장합니다.

    Args:
        db_info (dict)     : DB 연결 정보
        data    (list[dict]): 저장할 데이터
        mode    (str)      : "append" | "overwrite"

    Raises:
        ValueError  : data가 비어 있을 때
        RuntimeError: DB 저장 중 오류 발생 시 (원인 메시지 포함)
    """
    # 빈 리스트를 그대로 두면 이후 data[0] 접근에서 IndexError가 발생하므로 사전 검증합니다.
    if not data:
        raise ValueError("[save_db] 저장할 데이터가 없습니다 (data가 빈 리스트).")

    db_env = db_info.get("db_env", "")

    # ── MongoDB ──────────────────────────────────────────
    if db_env == "MongoDB":
        client = None
        try:
            client    = MongoClient(
                _build_mongo_uri(db_info), serverSelectionTimeoutMS=DB_CONNECT_TIMEOUT_SECONDS * 1000)
            connector = client.get_database(db_info["database"])
            name      = db_info["save_data_nm"]

            if mode == "overwrite":
                _replace_mongo_collection(connector, name, data)
            else:
                connector.get_collection(name).insert_many([dict(d) for d in data])

        except Exception as e:
            if _is_connection_error(e):
                raise DBConnectionError(f"MongoDB DB 연결 오류로 저장을 중단했습니다: {e}") from e
            raise RuntimeError(f"MongoDB DB 저장 중 오류 발생: {e}") from e
        finally:
            # finally에서 항상 close()해 커넥션 누수를 방지합니다.
            if client is not None:
                client.close()

    # ── PostgreSQL ───────────────────────────────────────
    elif db_env == "PostgreSQL":
        _write_sql_table(
            db_info, data, mode,
            connect_args={"options": f'-csearch_path={db_info["schema"]}'},
            schema=db_info["schema"],
            error_label="PostgreSQL",
        )

    # ── MySQL ────────────────────────────────────────────
    elif db_env == "MySQL":
        _write_sql_table(
            db_info, data, mode,
            connect_args={"charset": "utf8mb4"},
            schema=None,
            error_label="MySQL",
        )

    else:
        raise ValueError(f"[save_db] 지원하지 않는 DB 타입입니다: '{db_env}'")
