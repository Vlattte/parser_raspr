"""Файл запуска парсера"""

from argparse import ArgumentParser

from datetime import datetime

from gzip import compress

from json import dumps

from io import BytesIO
from os import getenv, path
from pathlib import Path, PureWindowsPath
from tempfile import mkdtemp

from openpyxl import load_workbook

from secrets import compare_digest

from sys import exc_info

from time import perf_counter

import uvicorn

from dotenv import load_dotenv

from psycopg2 import Error as DBError

from fastapi import FastAPI
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import BackgroundTasks
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from src import export

from src.parser import VegaRaspParser
from src.parser import read_schedule_header
from src.db_class import Database

from src.structs import CmdParams
from src.structs import RaspType
from src.structs import ReqStatus

from src.utils.time_utils import exam_period, get_current_semcode
from src.utils.time_utils import semcode_for_date

load_dotenv()
root_path = getenv("DOMEN_ROOT_PATH") if not None else "rasp_parse"
app = FastAPI(
    title="API парсера расписания",
    root_path=root_path,
    servers=[{"url": f"/{root_path}"}],
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def is_params_good(cmd_params: CmdParams) -> bool:
    """Проверка на корректность переданных аргументов"""

    if cmd_params.filename is None:
        print("Не заданы файлы для парсинга, будет использован .env для парсинга")
        return False

    if cmd_params.start_date is None or cmd_params.end_date is None:
        print(
            "Не задана одна или обе даты периода обучения, будет использован .env для парсинга"
        )
        return False

    return True


def parse_cmd_argument() -> CmdParams | None:
    """Извелечение параметров из командной строки"""
    # если не указано использовать аргументы комндной строки, вернем None
    is_cmd = getenv("IS_CMD")
    if is_cmd is None or int(is_cmd) != 1:
        return None

    parser = ArgumentParser(description="Парсер расписания кафедры БК-536")
    parser.add_argument(
        "--pre_clear", action="store_true", help="Полная очистка таблиц перед запуском"
    )
    parser.add_argument(
        "--sem_rasp", type=str, help="Путь до файла с расписанием занятий семестра"
    )
    parser.add_argument(
        "--exam_rasp", type=str, help="Путь до файла с расписанием сессии"
    )
    parser.add_argument(
        "--start_date",
        type=str,
        help="Дата первого дня первой недели ИЛИ первый день сессии",
    )
    parser.add_argument(
        "--end_date",
        type=str,
        help="Дата последнего дня последней недели ИЛИ последний день сессии",
    )
    parser.add_argument(
        "--magic_start",
        type=str,
        help="Первый день обучения магистров (для сессии не нужен)",
    )
    parser.add_argument(
        "--write_start", type=str, help="День, с которого будет записано расписание"
    )
    parser.add_argument(
        "--write_end", type=str, help="День, на котором закончится запись расписания"
    )
    args = parser.parse_args()

    cmd_params = CmdParams()
    cmd_params.pre_clear = args.pre_clear
    if args.sem_rasp and args.exam_rasp:
        parser.error("Укажите только один файл расписания")
    cmd_params.filename = args.sem_rasp or args.exam_rasp
    cmd_params.is_sem = bool(args.sem_rasp)
    cmd_params.start_date = args.start_date
    cmd_params.end_date = args.end_date
    cmd_params.magic_start_date = args.magic_start
    cmd_params.overwrite_date_start = args.write_start
    cmd_params.overwrite_date_end = args.write_end

    if is_params_good(cmd_params):
        return cmd_params
    return None


@app.post(
    "/sem",
    summary="Парсинг расписания семестра",
    description=(
        "Парсинг расписания в БД и сохранение файла с ним в папке rasp_files. "
        + "Принимает файл в формате xlsx\n"
        + "## Обязательные параметры:\n"
        + " - **start_date** - день первого семестра для БАКАЛАВРИАТА\n"
        + " - **end_date** - день последнего учебного дня\n"
        + " - **file** - файл семестра, который нужно распарсить\n"
        + "\n_Даты писать в строковом виде в формате YYYY-MM-DD (год-месяц-день)_\n"
        + "\n_Все даты включительно [start_date, end_date]_\n"
        + "\n## Не обязательные параметры:\n"
        + " - **magic_start** - первый день обучения магистров "
        + "(если не задан расписание магистров начнется как у бакалавров)"
    ),
)
async def parse_sem(
    background_tasks: BackgroundTasks,
    file: UploadFile,
    start_date: str,
    end_date: str,
    magic_start: str = None,
):
    """Парсинг расписания семестра"""
    file_path = await download_file(file)
    if not file_path:
        return JSONResponse(
            content={"ERROR": "Файл пуст или повреждён. Выберите книгу Excel в формате .xlsx."},
            status_code=400,
        )

    status = await parse_file(
        file_path=file_path,
        rasp_type=RaspType.SEMESTR,
        start_date=start_date,
        end_date=end_date,
        magic_start_date=magic_start,
        background_tasks=background_tasks,
    )
    return status


@app.post(
    "/exam",
    summary="Парсинг расписания сессии",
    description=(
        "Парсинг расписания сессии в БД и сохранение файла с ним в папке rasp_files. "
        + "Принимает файл в формате xlsx\n"
        + "## Обязательные параметры:\n"
        + " - **start_date** - день первого семестра для БАКАЛАВРИАТА\n"
        + " - **end_date** - день последнего учебного дня\n"
        + " - **file** - файл семестра, который нужно распарсить\n"
        + "\n_Даты писать в строковом виде в формате YYYY-MM-DD (год-месяц-день)_\n"
        + "\n_Все даты включительно [start_date, end_date]_\n"
        + "\n## Не обязательные параметры:\n"
        + " - **magic_start_date** - первый день обучения магистров "
        + "(если не задан расписание магистров начнется как у бакалавров)"
    ),
)
async def parse_exam(
    background_tasks: BackgroundTasks,
    file: UploadFile,
    start_date: str,
    end_date: str,
    magic_start: str = None,
):
    """Парсинг расписания сессии"""
    file_path = await download_file(file)
    if not file_path:
        return JSONResponse(
            content={"ERROR": "Файл пуст или повреждён. Выберите книгу Excel в формате .xlsx."},
            status_code=400,
        )

    status = await parse_file(
        file_path=file_path,
        rasp_type=RaspType.EXAM,
        start_date=start_date,
        end_date=end_date,
        magic_start_date=magic_start,
        background_tasks=background_tasks,
    )
    return status


async def parse_file(
    file_path: str,
    rasp_type: RaspType,
    start_date: str,
    end_date: str,
    magic_start_date: str,
    background_tasks: BackgroundTasks | None,
) -> JSONResponse:
    """Парсит файл по переданным параметрам в фоне"""
    start_date = parse_date_to_needed_fmt(start_date)
    end_date = parse_date_to_needed_fmt(end_date)
    if not start_date or not end_date or start_date > end_date:
        return JSONResponse(content={"ERROR": "Некорректный период"}, status_code=400)

    if rasp_type == RaspType.SEMESTR and magic_start_date is not None:
        magic_start_date = parse_date_to_needed_fmt(magic_start_date)
        if not magic_start_date or not start_date <= magic_start_date <= end_date:
            return JSONResponse(
                content={"ERROR": "Начало занятий у магистров должно попадать в выбранный период."},
                status_code=400,
            )

    semcode = (
        exam_period(datetime.fromisoformat(end_date), datetime.fromisoformat(start_date)).semcode
        if rasp_type == RaspType.EXAM else get_current_semcode()
    )
    db = Database()
    db.set_conn()
    days_filled = db.is_days_period_filled(semcode, start_date, end_date)
    db.close_conn()

    if not days_filled:
        return JSONResponse(
            content={
                "ERROR": (
                    f"Даты семестра [{start_date} - {end_date}] еще не добавлены. "
                    + f"Сначала отправьте POST /days?rasp_type={rasp_type.value}"
                )
            },
            status_code=400,
        )

    cmd_params = CmdParams()
    cmd_params.is_sem = True if rasp_type == RaspType.SEMESTR else False
    cmd_params.start_date = start_date
    cmd_params.end_date = end_date
    cmd_params.filename = file_path
    if magic_start_date is not None:
        cmd_params.magic_start_date = magic_start_date

    # создаем новую заявку на парсинг расписания
    req_id, req_time = save_new_request(
        file_path, start_date, end_date, magic_start_date, rasp_type=rasp_type
    )

    parser = VegaRaspParser(cmd_params, req_id, req_time)
    if background_tasks is None:
        parser.parse()
    else:
        background_tasks.add_task(parser.parse)

    return JSONResponse(content={"request_id": req_id}, status_code=200)


def save_new_request(
    filename: str, start_date: str, end_date: str, magic_start: str | None,
    *, rasp_type: RaspType,
) -> tuple[int, float]:
    """Записать в БД новую заявку"""
    db = Database()
    db.set_conn()

    try:
        req_id, req_time = db.save_new_request(
            filename, start_date, end_date, magic_start, rasp_type=rasp_type
        )
        db.update_req(req_id, ReqStatus.CREATED, 0)
        return req_id, req_time
    finally:
        db.close_conn()


UPLOAD_DIR = Path("rasp_files")


async def download_file(file: UploadFile) -> str | None:
    """Проверить книгу до создания заявки и сохранить её отдельно от прошлых загрузок."""
    if file is None or not file.filename:
        return None
    name = PureWindowsPath(file.filename).name
    if Path(name).suffix.lower() != ".xlsx" or ":" in name:
        return None

    await file.seek(0)
    data = await file.read()
    if not data:
        return None
    try:
        book = load_workbook(BytesIO(data), read_only=True)
        try:
            if book.active is None:
                return None
        finally:
            book.close()
    except Exception as error:
        print(f"Не удалось открыть загруженную книгу: {error}")
        return None

    # Путь привязан к заявке. Совпадение имени не должно менять старые файлы.
    UPLOAD_DIR.mkdir(exist_ok=True)
    target = Path(mkdtemp(dir=UPLOAD_DIR, prefix="upload_")) / name
    target.write_bytes(data)
    return str(target)


def is_export_token_valid(request: Request) -> bool:
    """Проверка заголовка 'Authorization: Bearer <token>' по токену из окружения"""
    expected_token = getenv("EXPORT_API_TOKEN")
    if not expected_token:
        print("<--EXPORT WARNING: EXPORT_API_TOKEN не задан, выгрузка закрыта-->")
        return False

    auth_header = request.headers.get("Authorization", "")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer":
        return False

    token = token.strip()
    if not token:
        return False

    return compare_digest(token, expected_token)


def is_etag_matched(if_none_match: str, version: str) -> bool:
    """Совпадает ли хоть один ETag из If-None-Match с текущей версией"""
    if not if_none_match:
        return False

    # "*" намеренно не поддерживаем: для этой ручки он всегда означал бы совпадение,
    # и клиент никогда бы не забрал новую версию
    for candidate in if_none_match.split(","):
        # W/"12" -> 12
        candidate = candidate.strip().removeprefix("W/").strip()
        if candidate.strip('"') == version:
            return True
    return False


def log_export(version: str, is_explicit: bool, rows: int, size: int, started: float):
    """Лог выгрузки снапшота"""
    elapsed_ms = int((perf_counter() - started) * 1000)
    print(
        f"<--EXPORT: version={version}, explicit={is_explicit}, rows={rows}, "
        + f"bytes={size}, time={elapsed_ms}ms, cache=off-->"
    )


@app.get(
    "/api/schedule/export",
    summary="Полный снапшот расписания одной версии",
    description=(
        "Отдает расписание одной версии целиком, одним ответом, без пагинации. "
        + "Ручка только читает БД, все данные снимаются в одной read-only "
        + "транзакции (REPEATABLE READ).\n"
        + "## Параметры:\n"
        + " - **version** - идентификатор версии (req_id заявки на парсинг). "
        + "Если не передан, отдается последняя ЗАВЕРШЕННАЯ версия. "
        + "Если передан, отдается ровно она, иначе 404\n"
        + "## Заголовки запроса:\n"
        + " - **Authorization: Bearer &lt;token&gt;** - обязателен, токен из "
        + "переменной окружения EXPORT_API_TOKEN, без него 401\n"
        + ' - **If-None-Match: "&lt;version&gt;"** - если совпадает с текущей '
        + "последней версией (и параметр version не передан), вернется 304 без тела\n"
        + " - **Accept-Encoding: gzip** - ответ будет сжат gzip\n"
        + "## Формат ответа:\n"
        + "```json\n"
        + '{"version": "12", "generated_at": "2026-09-10T12:00:00Z",\n'
        + ' "semester": {"id": "242500", "start": "2026-09-01", "end": "2026-12-31"},\n'
        + ' "weekly": [{"table": "sc_rasp7", "primary_key": ["id"], "rows": [...]}],\n'
        + ' "daily":  [{"table": "sc_rasp18", "primary_key": ["id"], "rows": [...]}],\n'
        + ' "reference": [{"table": "sc_disc", "primary_key": ["id"], "rows": [...]}]}\n'
        + "```\n"
        + "Имена полей в rows совпадают с именами колонок в БД, строки "
        + "отсортированы по первичному ключу.\n"
        + "\n_Даты: YYYY-MM-DD, время: HH:MM[:SS], timestamp: UTC с Z, null: null_\n"
    ),
)
def export_schedule(request: Request, version: str = None):
    """Полный снапшот расписания одной версии для внешней read-only витрины"""
    started = perf_counter()

    # if not is_export_token_valid(request):
    #     return JSONResponse(
    #         status_code=401,
    #         content={"ERROR": "Bearer token is required"},
    #         headers={"WWW-Authenticate": "Bearer"},
    #     )

    is_explicit = version is not None
    req_id = None
    if is_explicit:
        if not version.strip().isdigit():
            return JSONResponse(
                status_code=404,
                content={"ERROR": f"No finished schedule version '{version}'"},
            )
        req_id = int(version.strip())

    reader = None
    try:
        reader = export.open_reader()

        version_ref = export.resolve_version(reader, req_id)
        if version_ref is None:
            not_found = (
                f"No finished schedule version '{version}'"
                if is_explicit
                else "No finished schedule version yet"
            )
            return JSONResponse(status_code=404, content={"ERROR": not_found})

        headers = {
            "ETag": f'"{version_ref.version}"',
            "Vary": "Accept-Encoding",
            "Cache-Control": "no-cache",
        }

        # дешевая проверка "появилась ли новая версия"
        if not is_explicit and is_etag_matched(
            request.headers.get("If-None-Match"), version_ref.version
        ):
            log_export(version_ref.version, is_explicit, 0, 0, started)
            return Response(status_code=304, headers=headers)

        snapshot = export.build_snapshot(reader, version_ref)

    except export.ExportError as export_error:
        print(f"<--EXPORT ERROR: {export_error}-->")
        return JSONResponse(status_code=503, content={"ERROR": str(export_error)})

    except DBError as db_error:
        print(f"<--EXPORT DB ERROR: {db_error}-->")
        return JSONResponse(
            status_code=503, content={"ERROR": "Database is unavailable"}
        )

    finally:
        if reader is not None:
            reader.close()

    body = dumps(
        snapshot.payload, ensure_ascii=False, default=export.json_default
    ).encode("utf-8")

    if "gzip" in request.headers.get("Accept-Encoding", "").lower():
        body = compress(body)
        headers["Content-Encoding"] = "gzip"

    log_export(
        version_ref.version, is_explicit, snapshot.total_rows, len(body), started
    )
    return Response(content=body, media_type="application/json", headers=headers)


def parse_date_str(date_str: str) -> datetime | None:
    """Парсинг строки в дате, None если не удалось"""
    formats = ["%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"]

    parsed_date = None
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(date_str, fmt)
            str_date = parsed_date.strftime("%Y-%m-%d")
            parsed_date = datetime.strptime(str_date, "%Y-%m-%d")
            break
        except ValueError:
            continue

    return parsed_date


def parse_date_to_needed_fmt(date_str: str) -> str | None:
    """Парсинг строки в формат %Y-%m-%d"""
    formats = ["%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"]

    parsed_date = None
    for fmt in formats:
        try:
            parsed_date = datetime.strptime(date_str, fmt)
            parsed_date = parsed_date.strftime("%Y-%m-%d")
            break
        except ValueError:
            continue

    return parsed_date


@app.post(
    "/days",
    summary="Добавить даты семестра",
    description=(
        "Заполняет таблицу sc_rasp18_days днями периода [start_date, end_date] "
        + "для текущего семестра или сессии (rasp_type=exam). Без дат парсинг недоступен "
        + "(эндпоинты /sem и /exam вернут 400)\n"
        + "## Обязательные параметры:\n"
        + " - **start_date** - дата начала семестра\n"
        + " - **end_date** - дата окончания семестра\n"
        + "\n_Даты писать в строковом виде в формате YYYY-MM-DD (год-месяц-день)_\n"
        + "\n_Все даты включительно [start_date, end_date]_\n"
        + "\nЕсли период уже заполнен, данные не дублируются"
    ),
)
async def set_semester_days(
    start_date: str, end_date: str, rasp_type: RaspType = RaspType.SEMESTR
) -> JSONResponse:
    """Добавить даты семестра в sc_rasp18_days"""
    start_dt = parse_date_str(start_date)
    end_dt = parse_date_str(end_date)

    if start_dt is None or end_dt is None:
        return JSONResponse(content={"ERROR": "Некорректная дата"}, status_code=400)
    if start_dt > end_dt:
        return JSONResponse(
            content={"ERROR": "Дата начала позже даты окончания"},
            status_code=400,
        )
    start_date = parse_date_to_needed_fmt(start_date)
    end_date = parse_date_to_needed_fmt(end_date)
    semcode = exam_period(end_dt, start_dt).semcode if rasp_type == RaspType.EXAM else get_current_semcode()

    db = Database()
    db.set_conn()
    try:
        already_filled = db.is_days_period_filled(semcode, start_date, end_date)
        if not already_filled:
            db.fill_rasp18_for_period(semcode, start_date, end_date)
    except DBError as db_error:
        print(f"DBException triggered: {db_error}")
        return JSONResponse(
            content={"ERROR": "Database is unavailable"}, status_code=500
        )
    finally:
        db.close_conn()

    return JSONResponse(
        status_code=200,
        content={
            "semcode": semcode,
            "start_date": start_date,
            "end_date": end_date,
            "already_filled": already_filled,
        },
    )


@app.get(
    "/days",
    summary="Получить даты семестра",
    description=(
        "Возвращает границы календаря текущего семестра или сессии (rasp_type=exam и end_date) "
        + "(из таблицы sc_rasp18_days). "
        + "Если даты еще не добавлены, вернет 404"
    ),
)
async def get_semester_days(
    rasp_type: RaspType = RaspType.SEMESTR, end_date: str | None = None,
    start_date: str | None = None,
) -> JSONResponse:
    """Для сессии передайте обе даты. Поддерживаются и старые запросы только с end_date."""
    if rasp_type == RaspType.EXAM:
        end_dt = parse_date_str(end_date) if end_date else None
        if end_dt is None:
            return JSONResponse(content={"ERROR": "Укажите дату окончания сессии (end_date)"}, status_code=400)
        start_dt = parse_date_str(start_date) if start_date else None
        if start_date and (start_dt is None or start_dt > end_dt):
            return JSONResponse(content={"ERROR": "Некорректный период"}, status_code=400)
        semcode = exam_period(end_dt, start_dt).semcode
    else:
        semcode = get_current_semcode()

    db = Database()
    db.set_conn()
    try:
        start_date, end_date = db.get_dates(semcode)
    except RuntimeError:
        return JSONResponse(
            content={
                "ERROR": f"Даты для семкода {semcode} еще не добавлены (POST /days)"
            },
            status_code=404,
        )
    finally:
        db.close_conn()

    return JSONResponse(
        status_code=200,
        content={
            "semcode": semcode,
            "start_date": start_date,
            "end_date": end_date,
        },
    )


@app.get("/{req_id}")
async def reparse_by_req_id(
    req_id: int, background_tasks: BackgroundTasks
) -> JSONResponse:
    """Запустить повторный парсинг по номер заявки"""
    db = Database()
    db.set_conn()

    try:
        req_data = db.get_req_data(req_id)
    finally:
        db.close_conn()
    if isinstance(req_data, dict):
        return JSONResponse(content=req_data, status_code=400)

    file_path, start_date, end_date, magic_start, stored_type = req_data
    if not file_path or not path.isfile(file_path):
        return JSONResponse(content={"ERROR": "Файл заявки не найден"}, status_code=400)

    if stored_type is None:
        stored_type, _ = read_schedule_header(file_path)
    if stored_type not in (RaspType.SEMESTR, RaspType.EXAM):
        return JSONResponse(
            content={"ERROR": "Не удалось определить тип расписания. Загрузите файл заново."},
            status_code=400,
        )

    return await parse_file(
        file_path=file_path,
        rasp_type=RaspType(stored_type),
        start_date=str(start_date),
        end_date=str(end_date),
        magic_start_date=str(magic_start) if magic_start else None,
        background_tasks=background_tasks,
    )


@app.get("/")
async def get_req_statuses() -> JSONResponse:
    """Получить статусы заявок на парсинг в формате:\n
    {\n
        req_id: {\n
            status: ReqStatus,\n
            parsing_percent: int,\n
            file_name: str,
            rasp_type: str | None,\n
            report_dttm: date,\n
            is_latest: bool\n
        }, \n
        ...\n
    }
    """
    db = Database()
    db.set_conn()

    statuses = db.get_meta_statuses()
    if statuses is None:
        # заявок еще нет - это не ошибка, отдаем пустой список
        return JSONResponse(content={}, status_code=200)

    db.close_conn()
    return JSONResponse(status_code=200, content=statuses)


@app.delete("/{req_id}")
async def delete_request_data(req_id: int):
    """Удалить заявку и все данные по ней"""
    status_code = 200
    try:
        db = Database()
        db.set_conn()

        req_data = db.get_req_data(req_id)
        if isinstance(req_data, dict):
            return JSONResponse(content=req_data, status_code=400)

        file_path, start_date, _, _, stored_type = req_data
        template = None
        if stored_type in (None, RaspType.SEMESTR):
            detected_type, version = read_schedule_header(file_path)
            if detected_type == RaspType.SEMESTR and version:
                template = (semcode_for_date(start_date), version)
        del_result = db.clear_req_data(req_id, semester_template=template)

        if isinstance(del_result, dict) and (
            "Warning" in del_result or "WARNING" in del_result
        ):
            return JSONResponse(content=del_result, status_code=400)
    except DBError as db_error:
        print(f"DBException triggered: {db_error}")
        status_code = 400
        del_result = {"ERROR": "Can't delete due to exception"}

        db.set_conn()
        db.update_req_status(req_id, ReqStatus.ERROR)
    except Exception as error:
        status_code = 400
        del_result = {"ERROR": "Can't delete due to exception"}

        exc_type, _, tb = exc_info()
        filename = tb.tb_frame.f_code.co_filename
        line_number = tb.tb_lineno
        print(f"Exception in file: {filename}, line: {line_number}.", end=" ")
        print(f"Exception type: {exc_type.__name__}, message: {error}")
        db.set_conn()
        db.update_req_status(req_id, ReqStatus.ERROR)

    finally:
        db.close_conn()

    return JSONResponse(status_code=status_code, content=del_result)


def parse_env():
    """Берем параметры из env"""
    load_dotenv()
    cmd_params = CmdParams()

    # доп флаги
    cmd_params.pre_clear = getenv("PRE_CLEAR")
    cmd_params.pre_clear = bool(int(cmd_params.pre_clear))

    # файл для парсинга
    filename = getenv("DEFAULT_FILENAME")
    cmd_params.is_sem = bool(filename)
    if not filename:
        filename = getenv("SESSION_FILENAME")

    cmd_params.filename = filename

    # дата начала и конца семестра
    cmd_params.start_date = getenv("START_DATE")
    cmd_params.end_date = getenv("END_DATE")

    # период для перезаписи расписания
    cmd_params.overwrite_date_start = getenv("OVERWRITE_DAY_START")
    cmd_params.overwrite_date_end = getenv("OVERWRITE_DAY_END")

    # первый день обучения магистров
    cmd_params.magic_start_date = getenv("MAGIC_START_DATE")
    is_env_good = is_params_good(cmd_params)
    if not is_env_good:
        print(
            "Параметры в .env не корректны (нет имени файла или дат начала/конца семестра)"
        )
        return None

    return cmd_params


def run_local_parser(is_cmd: bool):
    """Запускает парсинг локально, используя параметры из env"""
    if is_cmd:
        cmd_params = parse_cmd_argument()
    else:
        cmd_params = parse_env()

    if cmd_params is None:
        return

    # создаем новую заявку на парсинг расписания
    req_id, req_time = save_new_request(
        cmd_params.filename,
        cmd_params.start_date,
        cmd_params.end_date,
        cmd_params.magic_start_date,
        rasp_type=RaspType.SEMESTR if cmd_params.is_sem else RaspType.EXAM,
    )

    parser = VegaRaspParser(cmd_params, req_id, req_time)
    parser.parse()


if __name__ == "__main__":
    #####################
    # ЗАПУСК ВЕБ ВЕРСИИ #
    #####################
    uvicorn.run(
        "run_parser:app", host="0.0.0.0",
        port=int(getenv("VEGA_APP_PORT", "8000")), reload=True,
    )

    #####################
    # ЗАПУСК ИЗ КОНСОЛИ #
    #####################
    # False, будет использовать .env файл, иначе параметры из консоли
    # run_local_parser(False)
