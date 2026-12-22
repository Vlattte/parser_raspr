from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from openpyxl import Workbook

import run_parser as api
from src.db_class import Database
from src.structs import RaspType


class ReparseTest(IsolatedAsyncioTestCase):
    async def reparse(self, stored, expected, semester=None, session=None):
        with TemporaryDirectory() as folder, patch("run_parser.Database") as db, \
                patch("run_parser.parse_file") as parse:
            file = Path(folder) / "schedule.xlsx"
            book = Workbook()
            book.active["A1"] = semester
            book.active["B2"] = session
            book.save(file)
            db.return_value.get_req_data.return_value = (
                str(file), date(2026, 12, 1), date(2027, 1, 31), None, stored
            )
            response = await api.reparse_by_req_id(7, Mock())
            db.return_value.close_conn.assert_called_once()
            if expected is None:
                self.assertEqual(response.status_code, 400)
                parse.assert_not_awaited()
            else:
                parse.assert_awaited_once()
                self.assertIs(parse.await_args.kwargs["rasp_type"], expected)
                self.assertIsNone(parse.await_args.kwargs["magic_start_date"])

    async def test_saved_types(self):
        for kind in (RaspType.SEMESTR, RaspType.EXAM):
            await self.reparse(kind.value, kind)

    async def test_legacy_headers(self):
        await self.reparse(None, RaspType.SEMESTR, semester="Осенний семестр версия 4")
        await self.reparse(None, RaspType.EXAM, session="Зимняя сессия (версия 4 от 01.12)")

    async def test_unknown_legacy_type_stops_before_enqueue(self):
        await self.reparse(None, None)
        await self.reparse(None, None, "Семестр версия 4", "Сессия версия 4")


class RequestStorageTest(TestCase):
    def test_insert_includes_type(self):
        for kind in (RaspType.SEMESTR, RaspType.EXAM):
            db = Mock()
            db.cur.fetchone.return_value = (7,)
            req_id, _ = Database.save_new_request(
                db, "file.xlsx", "2026-12-01", "2027-01-31", None, rasp_type=kind
            )
            self.assertEqual(req_id, 7)
            query, values = db.cur.execute.call_args.args
            self.assertIn("rasp_type", query)
            self.assertEqual(values[-1], kind.value)

    def test_upgrade_preserves_legacy_rows(self):
        db = Mock()
        db.check_meta_exists.return_value = True
        db.send_request.return_value = False
        Database.create_meta_tables(db)
        sql = db.send_request.call_args.args[0]
        self.assertIn("ADD COLUMN IF NOT EXISTS rasp_type", sql)
        self.assertNotIn("DEFAULT", sql)
        db.send_request.reset_mock()
        db.send_request.return_value = True
        Database.create_meta_tables(db)
        db.send_request.assert_called_once()

    def test_list_includes_saved_and_unknown_types(self):
        db = Mock()
        db.send_request.side_effect = [
            [(1, 1, "FINISHED", 100), (2, 2, "FINISHED", 100)],
            [(1, "a.xlsx", "2026-01-01", None), (2, "b.xlsx", "2026-01-02", "exam")],
        ]
        rows = Database.get_meta_statuses(db)
        self.assertIsNone(rows[1]["rasp_type"])
        self.assertEqual(rows[2]["rasp_type"], "exam")
