from datetime import date, time
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from openpyxl import Workbook

import run_parser as api
from src.parser import VegaRaspParser, read_schedule_header
from src.structs import RaspType


def upload(data):
    stream = BytesIO(data)
    stream.seek(0, 2)
    return Mock(filename="session.xlsx", read=AsyncMock(side_effect=stream.read),
                seek=AsyncMock(side_effect=stream.seek))


def workbook_bytes(version):
    book = Workbook()
    sheet = book.active
    sheet["B1"] = "Расписание зачетов и экзаменов"
    sheet["B4"] = f"версия {version} от 10.12.26"
    sheet["D4"] = "1 курс\nКМБО-21-26"
    sheet["B7"] = "23.12\nср"
    sheet["D7"] = "занятия по расписанию среды"
    sheet["B11"] = "T НОВЫЙ ГОД T"
    sheet["B15"] = "09.01\nсб"
    sheet["D15"] = "16-20"
    sheet["E15"] = "зачет-д"
    sheet["D16"] = "Практика"
    sheet["B19"] = "01.02\nпн"
    sheet["D19"] = time(9)
    sheet["E19"] = "экзамен"
    sheet["D20"] = "Математика"
    sheet["D21"] = "Иванов"
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


class UploadTest(IsolatedAsyncioTestCase):
    def test_lab_submission(self):
        from src.utils.str_utils import get_worktype
        self.assertEqual(get_worktype("сдача лаб"), -1)

    async def test_invalid_upload_creates_no_request(self):
        with patch("run_parser.parse_file") as parse:
            for endpoint in (api.parse_sem, api.parse_exam):
                for data in (b"", b"bad", b"PK\x03"):
                    res = await endpoint(Mock(), upload(data), "2026-12-23", "2027-01-31")
                    self.assertEqual(res.status_code, 400)
            parse.assert_not_awaited()

    async def test_same_name_and_session_layout(self):
        with TemporaryDirectory() as folder, patch("run_parser.UPLOAD_DIR", Path(folder, "rasp_files")):
            previous = Path(folder, "rasp_files", "session.xlsx")
            previous.parent.mkdir()
            previous.touch()
            data = workbook_bytes("0.2")
            first = await api.download_file(upload(data))
            second = await api.download_file(upload(workbook_bytes("1")))
            self.assertNotEqual(first, second)
            self.assertEqual(Path(first).read_bytes(), data)
            self.assertEqual(read_schedule_header(first), (RaspType.EXAM, "0.2"))
            self.assertEqual(read_schedule_header(second), (RaspType.EXAM, "1"))

            params = api.CmdParams()
            params.filename, params.is_sem = first, False
            params.start_date, params.end_date = "2026-12-23", "2027-01-31"
            with patch("src.parser.Database"):
                parser = VegaRaspParser(params, 69, 1)
            parser.db.get_dates.return_value = (params.start_date, params.end_date)
            parser.get_day_id = Mock(return_value=10)
            parser.parse_exam()
            parser.get_day_id.assert_called_once_with({"semcode": 262700, "day": date(2027, 1, 9)})
            parser.db.set_rasp18.assert_called_once()
            self.assertEqual(parser.db.set_rasp18.call_args.args[0].timestart, "16:20:00")
