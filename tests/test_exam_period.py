from datetime import date, time
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from openpyxl import Workbook

import run_parser as api
from src.structs import RaspType
from src.utils.time_utils import exam_period
from src.parser import VegaRaspParser


class ExamPeriodTest(TestCase):
    def test_skip_early_exam_and_include_first_day(self):
        parser = Mock(group_row=4, para_col=2, start_year=2026, end_year=2027,
                      start_write_date=date(2027, 1, 9), end_write_date=date(2027, 1, 31))
        sheet = Workbook().active
        for row, day in [(6, "24.12\nчт"), (9, "09.01\nсб")]:
            sheet.cell(row, 2, day)
            sheet.cell(row, 4, time(9))
            sheet.cell(row, 5, "экзамен")
            sheet.cell(row + 1, 4, "Математика")
            sheet.cell(row + 2, 4, "Иванов И.И.")

        # Повторное чтение той же даты должно завершить тест сразу.
        read_cell = sheet.cell
        seen = set()

        def guarded_cell(row, column):
            if column == 2:
                self.assertNotIn(row, seen)
                seen.add(row)
            return read_cell(row, column)

        sheet.cell = guarded_cell
        VegaRaspParser.parse_exam_col(parser, 4, sheet, 11, "1 курс\nКМБО-21-26")

        parser.get_day_id.assert_called_once_with(
            {"day": date(2027, 1, 9), "semcode": parser.semcode}
        )
        parser.get_disc_id.assert_called_once()
        parser.set_rasp18_tables.assert_called_once()


class SessionCalendarTest(IsolatedAsyncioTestCase):
    def test_academic_year(self):
        for end, expected in [
            ("2026-12-30", (2026, 2027, 262700)),
            ("2027-01-31", (2026, 2027, 262700)),
            ("2027-02-07", (2026, 2027, 262700)),
            ("2027-02-08", (2026, 2027, 262701)),
            ("2027-06-30", (2026, 2027, 262701)),
            ("2027-08-31", (2026, 2027, 262701)),
            ("2027-09-01", (2027, 2028, 272800)),
        ]:
            with self.subTest(end=end):
                self.assertEqual(exam_period(date.fromisoformat(end)), expected)

    @patch("run_parser.Database")
    async def test_archive_calendar_and_parser(self, database):
        db = database.return_value
        db.is_days_period_filled.return_value = False
        await api.set_semester_days("24.12.2024", "31.01.2025", RaspType.EXAM)
        db.fill_rasp18_for_period.assert_called_once_with(242500, "2024-12-24", "2025-01-31")
        db.get_dates.return_value = ("2024-09-01", "2025-01-31")
        await api.get_semester_days(RaspType.EXAM, "31.01.2025")
        db.get_dates.assert_called_once_with(242500)

        db.is_days_period_filled.return_value = True
        tasks = Mock()
        with patch("run_parser.save_new_request", return_value=(1, 123)), \
             patch("src.parser.Database"), \
             patch("src.parser.path.exists", return_value=True):
            await api.parse_file("exam.xlsx", RaspType.EXAM, "24.12.2024", "31.01.2025", None, tasks)
        db.is_days_period_filled.assert_called_with(242500, "2024-12-24", "2025-01-31")
        parser = tasks.add_task.call_args.args[0].__self__
        self.assertEqual((parser.start_year, parser.end_year, parser.semcode), (2024, 2025, 242500))

    @patch("run_parser.Database")
    async def test_winter_session_ends_in_february(self, database):
        db = database.return_value
        start, end = "2026-12-23", "2027-02-07"
        db.get_dates.return_value = (start, end)
        db.is_days_period_filled.return_value = True
        await api.set_semester_days(start, end, RaspType.EXAM)
        db.is_days_period_filled.assert_called_once_with(262700, start, end)
        await api.get_semester_days(RaspType.EXAM, end, start)
        db.get_dates.assert_called_once_with(262700)
        tasks = Mock()
        with patch("run_parser.save_new_request", return_value=(70, 1)), \
             patch("src.parser.Database"), patch("src.parser.path.exists", return_value=True):
            await api.parse_file("exam.xlsx", RaspType.EXAM, start, end, None, tasks)
        db.is_days_period_filled.assert_called_with(262700, start, end)
        self.assertEqual(tasks.add_task.call_args.args[0].__self__.semcode, 262700)
        self.assertEqual(exam_period(date(2027, 2, 10), date(2027, 1, 15)).semcode, 262700)

    @patch("run_parser.get_current_semcode", return_value=262700)
    @patch("run_parser.Database")
    async def test_default_calendar_uses_current_semester(self, database, current):
        database.return_value.is_days_period_filled.return_value = True
        await api.set_semester_days("2024-09-01", "2024-12-31")
        database.return_value.is_days_period_filled.assert_called_once_with(
            262700, "2024-09-01", "2024-12-31"
        )


class MasterStartTest(IsolatedAsyncioTestCase):
    @patch("run_parser.Database")
    async def test_master_start_is_normalized_and_saved(self, database):
        database.return_value.is_days_period_filled.return_value = True
        tasks = Mock()
        with patch("run_parser.save_new_request", return_value=(1, 123)) as save, \
             patch("src.parser.Database"), patch("src.parser.path.exists", return_value=True):
            result = await api.parse_file("sem.xlsx", RaspType.SEMESTR, "2026-09-01",
                                          "2026-12-31", "14.09.2026", tasks)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(save.call_args.args[3], "2026-09-14")
        parser = tasks.add_task.call_args.args[0].__self__
        self.assertEqual(parser.magic_first_stud_date, date(2026, 9, 14))
        self.assertEqual(parser.start_write_date, date(2026, 9, 1))

    @patch("run_parser.Database")
    async def test_invalid_master_start(self, database):
        for start in ("2026-08-31", "2027-01-01", "31.09.2026"):
            response = await api.parse_file("sem.xlsx", RaspType.SEMESTR, "2026-09-01",
                                            "2026-12-31", start, Mock())
            self.assertEqual(response.status_code, 400)
        database.assert_not_called()

    def test_skip_weekday_after_last_master_day(self):
        parser = Mock(start_date="2026-09-01", start_write_date=date(2026, 9, 1),
                      magic_first_stud_date=date(2026, 9, 14), end_write_date=date(2026, 9, 15))
        VegaRaspParser.fill_group_day_db(parser, Mock(), "Иванов И.И.", 1, "СР", 1, "Б-209", 1, True)
        parser.db.get_week.assert_not_called()
        parser.set_rasp18_tables.assert_not_called()


class CalendarCoverageTest(TestCase):
    def test_duplicates_do_not_replace_missing_day(self):
        import sqlite3
        from src.db_class import Database
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript("""
            CREATE TABLE sc_rasp18_days(id INTEGER PRIMARY KEY, semcode INTEGER, day TEXT);
            INSERT INTO sc_rasp18_days(semcode, day) VALUES
                (262700, '2027-01-31'), (262700, '2027-01-31'), (262701, '2027-02-01');
        """)
        db = Mock()
        db.send_request.side_effect = lambda sql, is_return: conn.execute(sql).fetchone()[0]
        self.assertFalse(Database.is_days_period_filled(db, 262700, '2027-01-31', '2027-02-01'))
        conn.execute("INSERT INTO sc_rasp18_days(semcode, day) VALUES (262700, '2027-02-01')")
        self.assertTrue(Database.is_days_period_filled(db, 262700, '2027-01-31', '2027-02-01'))

    def test_reuse_day_with_different_week_number(self):
        from src.db_class import Database
        db = Mock()
        db.get_id.return_value = 15
        self.assertEqual(Database.set_rasp18_days(db, 262700, '2026-12-23', 3, 1), 15)
        db.get_id.assert_called_once_with("sc_rasp18_days", {"semcode": 262700, "day": '2026-12-23'})
        db.send_request.assert_not_called()
