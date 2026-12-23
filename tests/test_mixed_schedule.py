from datetime import date
from unittest import TestCase
from unittest.mock import patch

from openpyxl import Workbook

from src.parser import VegaRaspParser
from src.structs import CmdParams


class MixedScheduleTest(TestCase):
    def setUp(self):
        params = CmdParams(is_sem=True, filename="semester.xlsx", start_date="2026-12-23",
                           end_date="2026-12-30", magic_start_date="2026-12-24")
        with patch("src.parser.Database"), patch("src.parser.path.exists", return_value=True):
            self.parser = VegaRaspParser(params, 1, 123)
        self.parser.is_debug = False
        self.db = self.parser.db
        self.db.get_dates.return_value = ("2026-09-01", "2027-02-07")
        self.db.get_week.side_effect = lambda day, code: 1 + (day - date(2026, 8, 31)).days // 7
        self.db.get_id.side_effect = lambda table_name, params: params.get("day", 1)
        self.db.set_disc.side_effect = lambda **kwargs: kwargs["shorttitle"]
        self.db.set_prep.side_effect = lambda fio: fio

    def test_session_suffixes(self):
        for suffix, code in [("конс", 10), ("конс.", 10), ("экз", 11), ("экзамен", 11),
                             ("зач", 12), ("ЗАЧЁТ", 12), ("зач-д", 13), ("зачет-д", 13),
                             ("к/р", 14), ("к/п", 15)]:
            with self.subTest(suffix=suffix):
                parts = self.parser.get_lesson_parts("Анализ " + suffix, False)
                self.assertEqual((parts.disc_name, parts.worktype), ("Анализ", code))
        ordinary = self.parser.get_lesson_parts("Рус. язык и КР", False)
        self.assertEqual((ordinary.disc_name, ordinary.worktype), ("Рус. язык и КР", 0))

    def test_selected_dates_instead_of_header_week(self):
        book = Workbook()
        sheet = book.active
        sheet["A1"] = "РАСПИСАНИЕ НА 5-Ю НЕДЕЛЮ ОСЕННЕГО СЕМЕСТРА\nверсия 15 от 20.12.2026"
        sheet["C2"] = "КМБО-21-26"
        sheet["F2"] = "КММО-21-26"
        sheet["A3"], sheet["B3"] = "СР", 3
        sheet["C3"], sheet["E3"] = "12:20 ВРПО зач", "Б-209-2"
        sheet["F3"] = "НИР зач-д"
        sheet["B5"], sheet["F5"] = 4, "Математика лк"
        sheet["C8"] = "1 курс"
        sheet["B10"] = "Легенда"
        with patch("src.parser.load_workbook", return_value=book):
            self.parser.parse_semestr()
        rows = [call.args[0] for call in self.db.set_rasp18.call_args_list]
        self.assertEqual([(r.day_id, r.disc_id, r.worktype) for r in rows], [
            ("2026-12-23", "ВРПО", 12), ("2026-12-30", "ВРПО", 12),
            ("2026-12-30", "НИР", 13), ("2026-12-30", "Математика", 1),
        ])
        self.assertEqual((rows[0].timestart, rows[0].pair, rows[0].room), ("12:20", 3, "Б-209-2"))
        self.assertIsNone(rows[0].prep_id)
        self.assertEqual(self.db.set_rasp7.call_count, 1)

    def test_cell_week_and_subgroup(self):
        parts = self.parser.get_lesson_parts("18н НИР (1пг) зач-д", False)
        self.parser.fill_group_day_db(parts, "Иванов", 1, "СР", 1, "Б-209", 1, False)
        self.assertEqual(parts.sub_group, 1)
        self.db.set_rasp18.assert_called_once()
        self.assertEqual(self.db.set_rasp18.call_args.args[0].day_id, "2026-12-30")
