import sqlite3
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch

from openpyxl import Workbook

import run_parser as api
from src.db_class import Database


class DeleteRequestTest(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "schedule.xlsx"
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            ATTACH ':memory:' AS parser_meta;
            ATTACH ':memory:' AS public;
            CREATE TABLE parser_meta.requests(req_id INTEGER, report_dttm INTEGER);
            CREATE TABLE parser_meta.status(req_id INTEGER);
            INSERT INTO parser_meta.requests VALUES (1, 100), (2, 200);
            INSERT INTO parser_meta.status VALUES (1), (2);
            CREATE TABLE public.sc_rasp7(id INTEGER, semcode INTEGER, version INTEGER);
            INSERT INTO public.sc_rasp7 VALUES (7, 262700, 4), (8, 262700, 5);
            CREATE TABLE public.sc_rasp18(id INTEGER, time_ver INTEGER);
            INSERT INTO public.sc_rasp18 VALUES (1, 100), (2, 200);
        """)
        for table, ids in (("rasp7", (7, 8)), ("rasp18", (1, 2))):
            for link in ("groups", "rooms", "preps"):
                name = f"public.sc_{table}_{link}"
                self.conn.execute(f"CREATE TABLE {name}({table}_id INTEGER)")
                self.conn.executemany(f"INSERT INTO {name} VALUES (?)", [(i,) for i in ids])

        self.db = Mock(spec=Database)
        self.db.get_req_data.return_value = (str(self.file), date(2026, 12, 24), None, None, None)
        self.db.clear_req_data.side_effect = lambda *a, **kw: Database.clear_req_data(self.db, *a, **kw)
        self.db.send_request.side_effect = self.query

    def query(self, sql, is_return=False):
        rows = self.conn.execute(sql).fetchall()
        if len(rows) == 1:
            val = rows[0][0]
            return datetime.fromtimestamp(val) if "report_dttm" in sql else val
        return rows or None

    async def delete(self, semester=None, session=None):
        if semester or session:
            book = Workbook()
            book.active["A1"] = semester
            book.active["B2"] = session
            book.save(self.file)
        with patch("run_parser.Database", return_value=self.db):
            response = await api.delete_request_data(2)
        return response.status_code

    def ids(self, table):
        return self.conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()

    async def test_exam_keeps_matching_semester_and_links(self):
        self.assertEqual(await self.delete(session="Зимняя сессия (версия 4 от 01.12)"), 200)
        self.assertEqual(self.ids("sc_rasp7"), [(7, 262700, 4), (8, 262700, 5)])
        self.assertEqual(self.ids("sc_rasp18"), [(1, 100)])
        for link in ("groups", "rooms", "preps"):
            self.assertEqual(self.ids(f"sc_rasp7_{link}"), [(7,), (8,)])
            self.assertEqual(self.ids(f"sc_rasp18_{link}"), [(1,)])
        self.assertEqual(self.ids("parser_meta.requests"), [(1, 100)])
        self.assertEqual(self.ids("parser_meta.status"), [(1,)])

    async def test_semester_deletes_only_matching_version(self):
        self.assertEqual(await self.delete(semester="ОСЕННИЙ СЕМЕСТР версия 4 от 01.12"), 200)
        self.assertEqual(self.ids("sc_rasp7"), [(8, 262700, 5)])
        self.assertEqual(self.ids("sc_rasp7_groups"), [(8,)])

    async def test_missing_file_keeps_template(self):
        self.assertEqual(await self.delete(), 200)
        self.assertEqual(len(self.ids("sc_rasp7")), 2)

    async def test_ambiguous_header_keeps_template(self):
        self.assertEqual(await self.delete("Семестр версия 4", "Сессия версия 4"), 200)
        self.assertEqual(len(self.ids("sc_rasp7")), 2)

    async def test_same_timestamp_refuses_delete(self):
        self.conn.execute("UPDATE parser_meta.requests SET report_dttm = 100")
        self.assertEqual(await self.delete(), 400)
        self.db.update_req_status.assert_not_called()
        self.assertEqual(len(self.ids("parser_meta.requests")), 2)
        self.assertEqual(len(self.ids("sc_rasp18")), 2)

    async def test_stored_exam_keeps_template_even_if_file_changed(self):
        self.db.get_req_data.return_value = (*self.db.get_req_data.return_value[:4], "exam")
        self.assertEqual(await self.delete(semester="Семестр версия 4"), 200)
        self.assertEqual(len(self.ids("sc_rasp7")), 2)
