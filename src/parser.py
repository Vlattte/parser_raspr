"""Парсер расписания с сайта vega.mirea.ru"""

# std
from os import path
from os import getenv
from sys import exc_info

import re

# time
from time import sleep

# datetime
from datetime import datetime
from datetime import time
from datetime import timedelta

# usefull
from openpyxl import load_workbook

from progress.bar import PixelBar
from dotenv import load_dotenv

# db error
from psycopg2 import Error as DBError

# custom
from src.utils import utils
from src.utils import str_utils
from src.utils import time_utils
from src.utils import table_utils

from src.db_class import Database

from src.structs import Rasp18Data

from src.structs import CmdParams
from src.structs import ListData

from src.structs import LessonParts
from src.structs import WeeksParts

from src.structs import ReqStatus, RaspType

WEEKS = 17
AUTUMN_SUBSTR = "осен"
SPRING_SUBSTR = "весен"
WINTER_SUBSTR = "зимн"
SUMMER_SUBSTR = "летн"


def read_schedule_header(file_path: str) -> tuple[RaspType | None, str | None]:
    """Определить тип старой заявки и версию по заголовку исходного Excel."""
    if not file_path or not path.isfile(file_path):
        return None, None

    try:
        book = load_workbook(filename=file_path, read_only=True)
        try:
            rows = list(book.active.iter_rows(max_row=4, max_col=2, values_only=True))
        finally:
            book.close()
        title = str(rows[0][0]).lower()
        headers = " ".join(str(cell) for row in rows for cell in row).lower()
        session = "сесси" in headers or "экзам" in headers
        second = [str(row[1]).lower() for row in rows if "версия" in str(row[1]).lower()]
        if "семестр" in title and not session and not second:
            kind = RaspType.SEMESTR
        elif session and "семестр" not in headers and len(second) == 1:
            kind, title = RaspType.EXAM, second[0]
        else:
            return None, None
        version = str_utils.get_version(title)
        if version.isdigit() or (kind == RaspType.EXAM and re.fullmatch(r"\d+\.\d+", version)):
            return kind, version
    except Exception as error:
        print(f"Не удалось определить тип расписания {file_path}: {error}")
    return None, None


class VegaRaspParser:
    """Парсер excel расписания"""

    def __init__(self, cmd_params: CmdParams, req_id: int, req_time: float):
        # номер заявки
        self.req_id = req_id
        self.req_time = req_time

        # инициализация класса работы с БД
        self.db = Database()

        # очищаем ли базу
        pre_clear = False
        overwrite_day_start = None
        overwrite_day_end = None
        self.default_filename = None
        self.session_filename = None
        self.is_debug = True
        if cmd_params is None:
            load_dotenv()
            # доп флаги
            pre_clear = getenv("PRE_CLEAR")
            pre_clear = bool(int(pre_clear))
            self.is_debug = getenv("IS_DEBUG")
            # файлы для парсинга
            self.default_filename = getenv("DEFAULT_FILENAME")
            self.session_filename = getenv("SESSION_FILENAME")
            # дата начала и конца семестра
            self.start_date = getenv("START_DATE")
            self.end_date = getenv("END_DATE")
            # период для перезаписи расписания
            overwrite_day_start = getenv("OVERWRITE_DAY_START")
            overwrite_day_end = getenv("OVERWRITE_DAY_END")
            # первый день обучения магистров
            self.magic_first_stud_date = getenv("MAGIC_START_DATE")
        else:
            pre_clear = False
            overwrite_day_start, overwrite_day_end = self.init_from_cmd_params(
                cmd_params
            )

        # очистка всех таблиц, если pre_clear == True
        if pre_clear:
            self.db.set_conn()
            self.db.clear_tables()
            self.db.close_conn()

        self.is_default = False
        self.is_session = False
        self.remember_existing_filenames()

        self.start_write_date = None
        self.end_write_date = None
        self.fill_dates(overwrite_day_start, overwrite_day_end)

        # общие позиции колонок и строк
        self.group_row = 2
        self.weekday_col = 1
        self.para_col = 2

        # позиция ячейки с версией
        self.version_col = 1
        self.version = 0

        if self.is_default:
            self.semcode = time_utils.get_current_semcode()
            self.start_year, self.end_year = time_utils.get_stud_years()
        else:
            # Период сессии задаётся до чтения общих границ календаря из БД.
            self.start_year, self.end_year, self.semcode = time_utils.exam_period(
                datetime.fromisoformat(self.end_date), datetime.fromisoformat(self.start_date)
            )

    def init_from_cmd_params(self, cmd_params: CmdParams):
        """Иницализация с помощью CmdParams"""
        # файлы для парсинга
        if cmd_params.is_sem:
            self.default_filename = cmd_params.filename
        else:
            self.session_filename = cmd_params.filename

        self.start_date = cmd_params.start_date
        self.end_date = cmd_params.end_date

        # период для перезаписи расписания
        overwrite_day_start = cmd_params.overwrite_date_start
        overwrite_day_end = cmd_params.overwrite_date_end
        # первый день обучения магистров
        self.magic_first_stud_date = cmd_params.magic_start_date
        return overwrite_day_start, overwrite_day_end

    def remember_existing_filenames(self):
        """Выбран ли хотя бы один файл, если выбран, запомнить какой(ие)"""
        if self.default_filename is None and self.session_filename is None:
            raise ValueError("Не выбран ни один файл для парсинга")

        if self.default_filename is not None:
            if not path.exists(self.default_filename):
                raise ValueError(
                    f"Выбран несуществующий файл файл расписания семестра: {self.default_filename}"
                )
            self.is_default = True

        if self.session_filename is not None:
            if not path.exists(self.session_filename):
                raise ValueError(
                    f"Выбран несуществующий файл расписания сессии: {self.session_filename}"
                )
            self.is_session = True

    def fill_dates(self, overwrite_day_start, overwrite_day_end):
        """Проверка и заполнение нужных дат"""
        if self.start_date is None or self.end_date is None:
            raise ValueError("Добавьте даты начала и конца семестра")

        # первый день обучения для магистров (не задан -> будет как у всех)
        if self.magic_first_stud_date is None:
            self.magic_first_stud_date = self.start_date
        self.magic_first_stud_date = datetime.strptime(
            self.magic_first_stud_date, "%Y-%m-%d"
        ).date()

        if overwrite_day_start is None or overwrite_day_end is None:
            overwrite_day_start = self.start_date
            overwrite_day_end = self.end_date
        # день начала и конца записи в БД, остальное не трогаем
        self.start_write_date = datetime.strptime(
            overwrite_day_start, "%Y-%m-%d"
        ).date()
        self.end_write_date = datetime.strptime(overwrite_day_end, "%Y-%m-%d").date()

    def change_to_session_params(self):
        """Меняет некоторые стандартные параметры на параметры расписания сессии"""
        self.version_col = 2
        self.group_row = 4

    def change_to_default_params(self):
        """Возвращает параметры к дефолтным"""
        # позиция ячейки с версией
        self.version_col = 1
        self.group_row = 2

    def parse(self):
        """Парсинг исходя из параметров .env"""
        fin_req_status = ReqStatus.FINISHED
        try:
            self.db.set_conn()

            # ждем места в очереди заявок
            self.wait_req_queue_free()

            # заполняем кафедры
            self.db.fill_departments()

            # заполняем типы пар
            self.db.fill_worktypes()

            # если выбрали файл расписания семестра
            if self.is_default:
                self.parse_semestr()
            # если выбрали файл расписания сессии
            elif self.is_session:
                self.parse_exam()

        except DBError as db_error:
            fin_req_status = ReqStatus.ERROR
            print(f"DBException triggered: {db_error}")

        except Exception as error:
            fin_req_status = ReqStatus.ERROR
            self.db.close_conn()
            exc_type, _, tb = exc_info()
            filename = tb.tb_frame.f_code.co_filename
            line_number = tb.tb_lineno
            print(f"Exception in file: {filename}, line: {line_number}.", end=" ")
            print(f"Exception type: {exc_type.__name__}, message: {error}")

        finally:
            self.db.set_conn()
            self.db.update_req_status(self.req_id, fin_req_status)
            self.db.close_conn()

    def wait_req_queue_free(self):
        """Ждем пока в БД ВСЕ заявки до нашей будут выполнены (или провалены)"""
        self.db.update_req_status(self.req_id, ReqStatus.WAITING)
        while True:
            reqs_before = self.db.get_reqs_before(self.req_id)
            if not reqs_before:
                print(f"\nЗапуск заявки [{self.req_id}] в промежутке \
                        [{self.start_date}, {self.end_date}]!\n")
                return
            print(
                "Ожидаю завершения остальных заявок (если их не должно быть вызовите `python help_scripts/clear_reqs.py`)"
            )
            sleep(2)

    def log_cmd_message(self, msg: str):
        """Дебаг сообщения в консоль"""
        if not self.is_debug:
            return

        print(msg)

    def parse_semestr(self):
        """Парсинг расписания семестровых пар"""
        self.log_cmd_message(f"<--PARSING SEMESTR: {self.default_filename}-->")

        self.change_to_default_params()
        self.parse_excel_file(self.default_filename, default_rasp=True)

        self.log_cmd_message(f"<--RASP PARSED: {self.default_filename}-->")

    def parse_exam(self):
        """Парсинг расписания экзаменов"""
        self.log_cmd_message(f"<--PARSING SESSION: {self.session_filename}-->")

        self.change_to_session_params()
        self.parse_excel_file(self.session_filename, default_rasp=False)

        self.log_cmd_message(f"<--SESSION PARSED: {self.session_filename}-->")

    def parse_excel_file(self, file_name, default_rasp=True):
        """Парсим данные"""
        ws = load_workbook(filename=file_name).active
        # ------------------Определяем границы расписания------------------
        min_col = ws.min_column
        max_col = ws.max_column
        max_row = table_utils.get_max_row(ws, header_row=self.group_row)
        # -----------------------------------------------------------------
        # вытаскиваем все нужное из заголовка
        self.get_version(max_row, ws)
        # проверка на заполненность промежутка [start_date, end_date]
        is_filled = self.db.is_days_period_filled(
            self.semcode, self.start_date, self.end_date
        )
        if not is_filled:
            # заполняем дни таблицы rasp18_days
            print(
                f"<--Первая загрузка расписания для периода [{self.start_date}, {self.end_date}]-->"
            )
            self.db.fill_rasp18_for_period(self.semcode, self.start_date, self.end_date)
        else:
            self.start_date, self.end_date = self.db.get_dates(self.semcode)
            print(
                f"<--Повторная загрузка расписания. \
                  Первый учебный день для кода семестра [{self.semcode}]: {self.start_date}-->"
            )

        # ---------------Считаем сколько всего групп-----------------------------
        group_count = self.get_group_count(ws, min_col, max_col)
        cur_percent = 0
        percent_step = 100 / group_count

        # ---------------Инициализируем статус парсинга в мета таблице-----------
        self.db.update_req_status(req_id=self.req_id, new_status=ReqStatus.PARSING)

        # ---------------Парсим расписание в цикле по группам--------------------
        merged_cells = ws.merged_cells
        for col in range(min_col, max_col + 1):
            group_cell = ws.cell(self.group_row, col).value
            if not self.is_group_cell(group_cell):
                continue

            # если объединили несколько групп
            group_cell = table_utils.separate_group_cell(group_cell)

            for group in group_cell:
                if default_rasp:
                    self.parse_default_col(col, ws, max_row, group, merged_cells)
                else:
                    self.parse_exam_col(col, ws, max_row, group)

                cur_percent += percent_step
                self.db.update_req(
                    req_id=self.req_id,
                    new_status=ReqStatus.PARSING,
                    cur_percent=cur_percent,
                )

        self.db.update_req(
            req_id=self.req_id, new_status=ReqStatus.FINISHED, cur_percent=100
        )

    @staticmethod
    def is_group_cell(group_cell) -> bool:
        """Является ли ячейка началом столбца с новой группой"""
        # если заголовок столбца пустой, пропускаем
        if not group_cell:
            return False
        if "КМБО" not in str(group_cell) and "КММО" not in str(group_cell):
            return False
        return True

    def get_group_count(self, ws, min_col, max_col) -> int:
        """Получить количество групп в расписании"""
        group_count = 0
        for col in range(min_col, max_col + 1):
            group_cell = ws.cell(self.group_row, col).value
            if not self.is_group_cell(group_cell):
                continue
            group_cell = table_utils.separate_group_cell(group_cell)
            group_count += len(group_cell)
        return group_count

    def parse_default_col(self, col, ws, max_row, group_cell, merged_cells):
        """Разбор колонки группы"""
        group_parts = table_utils.get_group_parts(group_cell)
        group_name = group_parts.name
        group_id = self.db.set_group(group_name)

        order = 1
        prev_weekday = "ПН"

        # проходимся по текущему столбцу по всем строкам
        row = self.group_row + 1

        progress_bar = None
        if self.is_debug:
            progress_bar = PixelBar(
                group_name, max=max_row - row, suffix="%(percent)d%%"
            )
            progress_bar.check_tty = False
            progress_bar.start()

        # Магистерская группа или нет
        is_magic = str_utils.is_magic_group(group_name)

        while row < max_row:
            if self.is_debug:
                progress_bar.next()

            weekday = ws.cell(row, self.weekday_col).value
            # если новый день недели
            if prev_weekday != weekday and weekday:
                prev_weekday = weekday
            weekday = prev_weekday

            # вытаскиваем данные по текущей паре
            cur_order = ws.cell(row, self.para_col).value
            lesson_cell = ws.cell(row, col).value
            teacher = ws.cell(row, col + 1).value
            room = ws.cell(row, col + 2).value

            # если пустая клетка, идем дальше
            if lesson_cell is None:
                row += 1
                # если строка нечетная, то номер пары + 1
                if row % 2 == 0:
                    order += 1
                continue

            # если в строке нет номера пары
            if cur_order is not None:
                order = cur_order

            # является ли длинной парой (НИР, ВОЕНКА на весь день)
            coord = ws.cell(row, col).coordinate
            lesson_count = table_utils.get_lesson_count(merged_cells, coord)

            # разделение ячейки названия пары на части
            lesson_parts = self.get_lesson_parts(lesson_cell, is_magic)

            # если подгруппа ВЕГИ или ВМ, то переписываем
            if group_parts.sub_group != -1:
                lesson_parts.sub_group = group_parts.sub_group

            # если элементы lesson_parts массивы, то для каждго из них делем записи
            complex_len = 1
            time_parts = time_utils.get_time_from_lesson(lesson_cell)

            # если сложное название дисциплины (с временем и неделями)
            if len(time_parts) > 0:
                complex_len = len(time_parts)

            # по цвету определяем принадлежность к кафедре
            cur_color = table_utils.get_cell_color(ws, row, col)
            department_id = self.get_dep_id(
                cel_color=cur_color, cell_str=f"{row}, {col}"
            )

            ##################
            # Заполнение БД  #
            ##################
            for comp_record in range(complex_len):
                if len(time_parts) > 0:
                    t = time_parts[comp_record]
                    lesson_parts.timestart = t.timestart
                    lesson_parts.timeend = t.timeend
                    if t.weeks is not None:
                        week_parts = self.get_weeks_parts(t.weeks, is_magic)

                        lesson_parts.parity = week_parts.parity
                        lesson_parts.weeks_list = week_parts.weeks_list
                        lesson_parts.weeks_text = week_parts.weeks_text

                    lesson_count = time_utils.get_lesson_count_str(
                        lesson_parts.timestart, lesson_parts.timeend
                    )

                for pair_num in range(order, order + lesson_count):
                    self.fill_group_day_db(
                        lesson_parts,
                        teacher,
                        pair_num,
                        weekday,
                        group_id,
                        room,
                        department_id,
                        is_magic,
                    )

                    # смещение, если пара длится несколько пар
                    if lesson_parts.timestart is not None:
                        lesson_parts.timestart = time_utils.get_time_by_order(
                            pair_num + 1
                        )

            # переходим к новой паре
            row += 1

        if self.is_debug:
            progress_bar.finish()

    def parse_exam_col(self, col, ws, max_row, group_cell):
        """Разбор колонки расписания экзаменов"""
        # убираем курс из названия группы

        # Делит ячейку группы на части: 1 курс\nКМБО-47-25
        _, group_name = group_cell.split("\n")

        # заполняем БД данными по группе
        group_id = self.db.set_group(group_name)

        # Дата в B общая для нескольких трёхстрочных блоков. Между днями
        # встречаются пустые строки и объединённые заголовки праздников.
        cur_date = None
        row = self.group_row + 2
        while row < max_row:
            date_cell = ws.cell(row, self.para_col).value
            if date_cell is not None:
                day = str(date_cell).strip().split("\n")[0].strip()
                if not re.fullmatch(r"\d{1,2}\.\d{1,2}", day):
                    cur_date = None
                else:
                    month = int(day.split(".")[1])
                    year = self.start_year if month >= 9 else self.end_year
                    cur_date = datetime.strptime(f"{day}.{year}", "%d.%m.%Y").date()

            if cur_date is None:
                row += 1
                continue
            if cur_date > self.end_write_date:
                break

            time_start = ws.cell(row, col).value
            if time_start is None and table_utils.is_hsplitter(ws, row):
                row += 1
                continue
            if cur_date < self.start_write_date:
                row += 3
                continue
            exam_type = ws.cell(row, col + 1).value
            lesson_name = ws.cell(row + 1, col).value
            teacher = ws.cell(row + 2, col).value
            room = ws.cell(row + 2, col + 1).value
            if isinstance(room, str):
                room = room.strip() or None

            # Пометка может занимать несколько слотов одной группы.
            # При указанном времени название дисциплины не используется как признак.
            if str_utils.is_schedule_note(time_start) or (
                time_start is None and not exam_type and str_utils.is_schedule_note(lesson_name)
            ):
                note_row = row if time_start is not None else row + 1
                end_row = next(
                    (area.max_row for area in ws.merged_cells.ranges
                     if area.min_row == note_row and area.min_col == col),
                    note_row,
                )
                row = max(row + 3, end_row + 1)
                continue

            if isinstance(time_start, str):
                try:
                    time_start = datetime.strptime(time_start.strip().replace("-", ":"), "%H:%M").time()
                except ValueError as error:
                    raise ValueError(f"Некорректное время в {ws.cell(row, col).coordinate}") from error

            if time_start is None:
                if lesson_name is None and teacher is None:
                    row += 3
                    continue
                time_start = time(hour=9)
                time_end = time(hour=15, minute=50)
            else:
                time_end = time_utils.time_in_90_minutes(time_start)

            cur_order = time_utils.get_order_by_time(time_start)
            worktype = str_utils.get_worktype(exam_type)
            cur_color = table_utils.get_cell_color(ws, row, col)
            department_id = self.get_dep_id(
                cel_color=cur_color, cell_str=f"{row}, {col}"
            )
            disc_id = self.get_disc_id(lesson_name, department_id)

            # если перепутали название дисциплины, добавим такую
            if disc_id is None:
                disc_id = self.db.set_disc(
                    title="null",
                    shorttitle=lesson_name,
                    department_id=department_id,
                    varmask="null",
                )

            params = {"day": cur_date, "semcode": self.semcode}
            day_id = self.get_day_id(params)

            # распределение пар по преподавателям
            disc_teachers = table_utils.split_grouped_cells(teacher, "\n")

            # если преподавателей несколько, делаем несколько записей
            for t in disc_teachers:
                prep_id = self.db.set_prep(fio=t)

                rasp18_data = Rasp18Data(
                    semcode=self.semcode,
                    day_id=day_id,
                    pair=cur_order,
                    worktype=worktype,
                    disc_id=disc_id,
                    timestart=str(time_start),
                    timeend=str(time_end),
                    prep_id=prep_id,
                    room=room,
                    time_ver=self.req_time,
                )
                self.set_rasp18_tables(data=rasp18_data, group_id=group_id, sub_group=0)

            # пропускаем уже разобранные ячейки экзамена
            # progress_bar.next(3)
            row += 3

        # progress_bar.finish()

    def get_lesson_parts(self, lesson_cell: str, is_magic: bool) -> LessonParts:
        """
        Разделяет пару на название дисциплины и доп информацию:
        подгруппа, недели, тип пары (лк, пр, лб)
        """
        lesson_parts = LessonParts()

        # получаем подгруппу
        lesson_parts.sub_group = self.get_subgroup(lesson_cell)

        # получаем тип пары (лк, пр, лб)
        lesson_type = table_utils.get_lesson_type(lesson_cell)
        lesson_parts.worktype = str_utils.get_worktype(lesson_type)
        # получаем данные по неделям
        weeks_parts = self.get_weeks_parts(lesson_cell, is_magic)
        lesson_parts.parity = weeks_parts.parity
        lesson_parts.weeks_list = weeks_parts.weeks_list
        lesson_parts.weeks_text = weeks_parts.weeks_text

        # удаляем лишнее и получаем название дисциплины
        lesson_parts.disc_name = str_utils.get_disc_name(lesson_cell, lesson_parts)

        return lesson_parts

    def get_subgroup(self, lesson: str) -> int:
        """Получить подгруппу"""
        subgroups = ListData.SUBGROUPS.value
        for sub_gr in subgroups:
            if sub_gr in lesson:
                return subgroups.index(sub_gr) + 1
        return 0

    # TODO упростить функцию
    def get_weeks_parts(self, lesson: str, is_magic: bool) -> WeeksParts:
        """Получить номера недель, когда будет пара"""
        last_week = WEEKS
        start_week = 1

        if is_magic:
            start_week = self.db.get_week(self.magic_first_stud_date, self.semcode)
            last_week = start_week + WEEKS

        week_parts = WeeksParts()
        week_parts.parity = utils.get_week_parity(lesson)
        weeks = range(start_week, last_week)
        if week_parts.parity:
            weeks = [w for w in weeks if w % 2 == week_parts.parity % 2]

        exclusion = re.search(utils.Patterns.EXCEPT_WEEKS, lesson)
        if exclusion:
            excluded_weeks = {int(w) for w in exclusion.group(1).split(",")}
            weeks = [w for w in weeks if w not in excluded_weeks]

        week_parts.weeks_list = list(weeks)
        week_parts.weeks_text = ", ".join(map(str, week_parts.weeks_list))
        if week_parts.parity and not exclusion:
            week_parts.weeks_text = ListData.PARITY.value[week_parts.parity - 1]
        if week_parts.parity or exclusion:
            return week_parts

        # проверяем наличие недельного распределения
        substring = re.search(utils.Patterns.ONLY_STUD_WEEKS, lesson)
        if substring is not None:
            substring = substring.group().removesuffix("н")
            week_parts.weeks_text = substring
            weeks = substring.split(",")

            # если указан промежуток недель (5-8н)
            between_weeks = r"\d{1,2}-\d{1,2}"
            weeks_period = re.search(between_weeks, substring)
            if weeks_period is not None:
                start_week, last_week = weeks_period.group().split("-")
                weeks = list(range(int(start_week), int(last_week) + 1))

            week_parts.weeks_list = list(map(int, weeks))

        return week_parts

    def get_semcode(self, title: str) -> int:
        """Получение кода семестра по заголовку"""
        # парсим заголовок и получаем код семестра:
        # осень - 00, весна - 01

        # год в формате 2425, где 2024 - год начала учебного года, 2025 - год конца
        year_code = str(self.start_year)[-2:] + str(self.end_year)[-2:]

        semcode = "00"
        low_title = title.lower()
        is_spring = low_title.find(SPRING_SUBSTR)
        is_summer = low_title.find(SUMMER_SUBSTR)
        # если это весенний семестр, или летняя сессия, то четный семестр
        if is_spring != -1 or is_summer != -1:
            semcode = "01"
        semcode = str(year_code) + semcode

        return int(semcode)

    # TODO переименовать
    def fill_group_day_db(
        self,
        lesson_parts: LessonParts,
        teacher: str,
        order: int,
        weekday: str,
        group_id: int,
        room: str,
        department_id: int,
        is_magic: bool,
    ):
        """Заполнение таблиц по данным одного дня недели определенной группы"""
        # таблица дисциплин
        disc_id = self.db.set_disc(
            title="null",
            shorttitle=lesson_parts.disc_name,
            department_id=department_id,
            varmask="null",
        )

        # таблица расписания
        week_strs = ListData.WEEK_STRS.value
        weekday_num = week_strs.index(weekday)
        if disc_id is None:
            print("FOUND")
        rasp7_id = self.db.set_rasp7(
            semcode=self.semcode,
            version=self.version,
            disc_id=disc_id,
            weekday=weekday_num,
            pair=order,
            weeksarray=lesson_parts.weeks_list,
            weekstext=lesson_parts.weeks_text,
        )

        # таблица связи пары и группы
        self.db.set_rasp7_groups(
            rasp7_id=rasp7_id, group_id=group_id, sub_group=lesson_parts.sub_group
        )

        # распределение пар по преподавателям
        disc_teachers = table_utils.split_grouped_cells(teacher, "\n")

        # если преподавателей несколько, делаем несколько записей
        prep_ids = []
        for t in disc_teachers:
            prep_id = self.db.set_prep(fio=t)
            prep_ids.append(prep_id)

            if prep_id is None:
                continue
            # таблица преподавателей
            prep_id = self.db.set_prep(fio=t)
            self.db.set_rasp7_preps(rasp7_id=rasp7_id, prep_id=prep_id)

        # заполнение аудиторий
        self.db.set_rasp7_rooms(rasp7_id=rasp7_id, room=room)

        ############################
        # заполнение таблиц rasp18 #
        ############################

        day_order = week_strs.index(weekday) - 1
        first_study_day = datetime.strptime(self.start_date, "%Y-%m-%d").date()

        # ищем откуда начать переписывать расписание
        first_lesson_day = max(self.start_write_date, first_study_day)

        # магистры могут начинать учиться чуть позже
        if is_magic:
            first_lesson_day = max(first_lesson_day, self.magic_first_stud_date)

        weekday_delta = abs(day_order - first_lesson_day.weekday())
        # если первая пара текущего предмета будет только на следующей неделе
        # (перезаписываем с четверга, а пара по понедельникам)
        if first_lesson_day.weekday() > day_order:
            first_lesson_day += timedelta(days=7 - weekday_delta)
        else:
            first_lesson_day += timedelta(days=weekday_delta)
        if first_lesson_day > self.end_write_date:
            return
        start_week = self.db.get_week(first_lesson_day, self.semcode)

        # начинаем с начала семестра, для удобства итерирования по списку недель для дисциплины
        first_lesson_day -= timedelta(days=(start_week - 1) * 7)

        params = {
            "semcode": self.semcode,
            "day": str(first_lesson_day),  # не влияет ни на что, перезапишется сразу
            "weekday": weekday_num,
            "week": start_week,
        }
        for week in lesson_parts.weeks_list:
            if week < start_week:
                continue
            # считаем дату пары
            cur_delta = (week - 1) * 7
            cur_date = first_lesson_day + timedelta(days=cur_delta)
            params["week"] = week
            params["day"] = str(cur_date)

            # если вне рабочего промежутка, не пишем больше
            if cur_date > self.end_write_date:
                break

            # время пары
            time_start, time_end = time_utils.make_lesson_duration(
                order, lesson_parts.timestart, lesson_parts.timeend
            )
            day_id = self.get_day_id(params)

            for prep_id in prep_ids:
                rasp18_data = Rasp18Data(
                    semcode=self.semcode,
                    day_id=day_id,
                    pair=order,
                    worktype=lesson_parts.worktype,
                    disc_id=disc_id,
                    timestart=str(time_start),
                    timeend=str(time_end),
                    prep_id=prep_id,
                    room=room,
                    time_ver=self.req_time,
                )

                self.set_rasp18_tables(
                    data=rasp18_data,
                    group_id=group_id,
                    sub_group=lesson_parts.sub_group,
                )

    def get_day_id(self, day_params: dict) -> int:
        """
        Получить id дня с переданными параметрами для таблицы sc_rasp18_days
            (будут добавлены в запрос WHERE)
        returns: Если id не найден, последующая работа приведет к ошибкам =>
            на этом этапе выбрасывается исключение
            При нахождении id дня, возращается оно
        """
        day_id = self.db.get_id(table_name="sc_rasp18_days", params=day_params)
        if day_id is None:
            raise ValueError(
                f"День с параметрами: {day_params} не найден в таблице sc_rasp18_days"
            )
        return day_id

    def set_rasp18_tables(self, data: Rasp18Data, group_id: int, sub_group: int):
        """Заполнения таблиц, зависимых от rasp18 и ее саму"""
        rasp18_id = self.db.set_rasp18(data)

        if rasp18_id is None:
            return

        self.db.set_rasp18_groups(rasp18_id, group_id, sub_group)
        if data.prep_id is not None:
            self.db.set_rasp18_preps(rasp18_id, data.prep_id)
        if data.room is not None:
            self.db.set_rasp18_rooms(rasp18_id, data.room)

    def get_version(self, max_row: int, ws):
        """
        Получить версию расписания по заголовоку
        """
        rasp_title = ""
        is_version = False
        for row in range(1, max_row):
            rasp_title = ws.cell(row, self.version_col).value
            if rasp_title is None or not isinstance(rasp_title, str):
                continue

            # если версия есть
            if rasp_title.find("версия") != -1:
                is_version = True
                break

        if not is_version:
            raise ValueError("Версия расписания не была найдена")

        self.version = str_utils.get_version(rasp_title)

    def get_disc_id(self, lesson_name: str, department_id: int) -> int:
        """Получить id дисциплины по названию"""
        params = {"shorttitle": lesson_name, "department_id": department_id}
        disc_id = self.db.get_id(table_name="sc_disc", params=params)
        return disc_id

    def get_dep_id(self, cel_color: int, cell_str: str) -> int:
        """Получить по цвету ячейки id кафедры"""
        department_name = table_utils.get_dep_name(cel_color, cell_str)

        dep_params = {"title": department_name}
        department_id = self.db.get_id("sc_department", dep_params)
        if department_id is None:
            raise ValueError(f"Ошибка при получении id кафедры для [{department_name}]")
        return department_id
