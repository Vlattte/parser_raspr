from datetime import date, time
from unittest import TestCase
from unittest.mock import Mock

from openpyxl import Workbook

from src.parser import VegaRaspParser
from src.utils.str_utils import is_schedule_note


class ScheduleNotesTest(TestCase):
    def test_variants(self):
        for note in (
            "ЗАНЯТИЯ\nпо\u00a0расписанию недели 17",
            "занятия по расписания\nсреды 17 недели",
            "По расписанию понедельника 18 недели",
            "Спецрасписание",
        ):
            with self.subTest(note=note):
                self.assertTrue(is_schedule_note(note))
        for value in (None, time(9), "16-20", "Теория расписаний", "Расписание экзаменов"):
            self.assertFalse(is_schedule_note(value))

    def test_merged_note_only_skips_its_own_group_and_slots(self):
        for height in (3, 6, 9):
            with self.subTest(height=height):
                sheet = Workbook().active
                sheet["B6"] = "23.12\nср"
                sheet.merge_cells(start_row=6, end_row=5 + height, start_column=4, end_column=5)
                sheet["D6"] = "занятия по расписанию недели 17"
                for row, col in [(6, 7), (6 + height, 4)]:
                    sheet.cell(row, col, time(9))
                    sheet.cell(row, col + 1, "экзамен")
                    sheet.cell(row + 1, col, "Теория расписаний")
                    sheet.cell(row + 2, col, "Иванов")
                for col in (4, 7):
                    parser = Mock(group_row=4, para_col=2, start_year=2026, end_year=2027,
                                  start_write_date=date(2026, 12, 23), end_write_date=date(2027, 1, 31))
                    VegaRaspParser.parse_exam_col(parser, col, sheet, sheet.max_row, "1 курс\nКМБО-21-26")
                    parser.get_disc_id.assert_called_once_with("Теория расписаний", parser.get_dep_id.return_value)
                    parser.set_rasp18_tables.assert_called_once()
