import sqlite3
from datetime import date
from unittest import TestCase
from unittest.mock import Mock

from openpyxl import Workbook

from src.db_class import Database
from src.parser import VegaRaspParser


class DuplicateCalendarTest(TestCase):
    def test_week_and_day_id_use_same_original_row(self):
        db = Database()
        db.conn = sqlite3.connect(":memory:")
        self.addCleanup(db.conn.close)
        db.cur = db.conn.cursor()
        db.cur.executescript("""
            CREATE TABLE sc_rasp18_days(id INTEGER, semcode INTEGER, day TEXT, week INTEGER);
            INSERT INTO sc_rasp18_days VALUES
                (1, 262701, '2026-12-25', 2),
                (140, 262700, '2026-12-25', 1),
                (116, 262700, '2026-12-25', 17);
        """)
        day = date(2026, 12, 25)
        self.assertEqual(db.get_week(day, 262700), 17)
        self.assertEqual(db.get_id("sc_rasp18_days", {"day": day, "semcode": 262700}), 116)
        with self.assertRaises(ValueError):
            db.get_week(date(2026, 12, 26), 262700)

    def test_semester_notes_are_not_lessons(self):
        sheet = Workbook().active
        sheet["A3"], sheet["B3"], sheet["C3"] = "ПТ", 1, "Спецрасписание"
        sheet["B5"], sheet["C5"] = 2, "Занятия по расписанию недели 17"
        parser = Mock(group_row=2, weekday_col=1, para_col=2, is_debug=False)
        VegaRaspParser.parse_default_col(parser, 3, sheet, 7, "КМБО-02-23", sheet.merged_cells)
        parser.get_lesson_parts.assert_not_called()
        parser.fill_group_day_db.assert_not_called()
