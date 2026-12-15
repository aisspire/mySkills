"""从技能根目录运行 python3 -B -m unittest discover -s tests。无需密钥和网络。"""
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from scripts import amap


class CheckConfig(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env_file = Path(temp.name) / ".env"
        for change in (patch.object(amap, "__file__", str(Path(temp.name) / "scripts/amap.py")),
                       patch.dict(amap.os.environ, {"AMAP_API_KEY": ""})):
            change.start()
            self.addCleanup(change.stop)

    def test_missing_and_blank(self):
        self.assertEqual(amap.load_key(), "")
        self.env_file.write_text("# AMAP_API_KEY=skip\nAMAP_API_KEY=  # later", encoding="utf-8")
        self.assertEqual(amap.load_key(), "")

    def test_dotenv(self):
        self.env_file.write_text('\ufeffOTHER=value\r\nexport AMAP_API_KEY = "dummy_value" # test\r\n',
                                 encoding="utf-8")
        self.assertEqual(amap.load_key(), "dummy_value")
        self.assertEqual(amap.os.environ["AMAP_API_KEY"], "")

    def test_env_wins(self):
        self.env_file.write_text("AMAP_API_KEY=from_file", encoding="utf-8")
        amap.os.environ["AMAP_API_KEY"] = "from_env"
        self.assertEqual(amap.load_key(), "from_env")

    def test_invalid_assignment(self):
        self.env_file.write_text("AMAP_API_KEY=${OTHER}", encoding="utf-8")
        with self.assertRaisesRegex(amap.Failure, "^invalid_dotenv_key$"):
            amap.load_key()


def response(**data):
    return io.BytesIO(json.dumps({"status": "1", **data}).encode())


@patch("scripts.amap.time.sleep")
class CheckAmap(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.client = amap.Client("dummy_value", self.opener)

    def run_query(self, **request):
        return amap.execute(self.client, request)

    def test_geo_candidates(self, _):
        self.opener.open.return_value = response(geocodes=[
            {"location": "116,39", "district": "甲"}, {"location": "117,39", "district": "乙"}])
        result = self.run_query(action="geo", city="北京", address="同名地址")
        self.assertEqual(len(result["items"]), 2)

    def test_paging_and_reuse(self, _):
        self.opener.open.return_value = response(pois=[])
        for _ in range(2):
            result = self.run_query(action="around", city="北京市", keywords="咖啡",
                                    location="116,39", page=2, size=20)
            self.assertEqual(result["status"], "empty")
        self.opener.open.assert_called_once()
        url = urlsplit(self.opener.open.call_args.args[0])
        self.assertEqual(url.hostname, "restapi.amap.com")
        self.assertEqual(parse_qs(url.query)["page_num"], ["2"])
        self.assertEqual(parse_qs(url.query)["keywords"], ["咖啡"])

    def test_compare(self, _):
        self.opener.open.side_effect = [
            response(route={"transits": [
                {"duration": []}, {"duration": "2100"},
                {"duration": "1800", "cost": "4", "segments": [
                    {"bus": []}, {"bus": {"buslines": [{"name": "甲线"}]}},
                    {"bus": {"buslines": [{"name": "乙线"}]}}]}]}),
            response(route={"paths": [{"cost": {"duration": "900"}}]}),
            response(route={"transits": []}),
            response(route={"paths": [{"cost": {"duration": "60"}}]})]
        result = self.run_query(action="compare", city="北京市",
            origins=[dict(name="A", location="116,39"), dict(name="B", location="116.1,39")],
            targets=[dict(name="甲", location="116.5,39", weight=2, max_minutes=29),
                     dict(name="乙", location="116.4,39", mode="walking")])
        self.assertEqual(result["status"], "partial")
        a, b = result["items"]
        self.assertEqual(a["weighted_minutes"], 25)
        self.assertEqual(a["routes"][0]["transfers"], 1)
        self.assertFalse(a["eligible"])
        self.assertFalse(b["eligible"])
        self.assertIsNone(b["weighted_minutes"])

    def test_route_modes(self, _):
        for mode in ("driving", "walking", "bicycling"):
            self.opener.open.return_value = response(route={"paths": [{"cost": {"duration": "101"}}]})
            result = self.run_query(action="route", mode=mode, origin="116,39", location="117,39")
            self.assertEqual(result["seconds"], 101)
            self.assertIn("show_fields=cost", self.opener.open.call_args.args[0])

    def test_bicycling_path_duration(self, _):
        self.opener.open.return_value = response(route={"paths": [
            {"duration": "3561", "distance": "10939", "steps": [{"cost": {"duration": "134"}}]}]})
        result = self.run_query(action="route", mode="bicycling", origin="116,39", location="117,39")
        self.assertEqual(result["seconds"], 3561)

    def test_bad_batch_never_sent(self, _):
        with self.assertRaises(ValueError):
            self.run_query(action="compare", city="北京", origins=[dict(name="A", location="116,39")],
                targets=[dict(name="B", location="117,39"), dict(name="C", location="39,116")])
        self.opener.open.assert_not_called()

    def test_no_key_or_redirect(self, _):
        with self.assertRaisesRegex(amap.Failure, "missing_AMAP_API_KEY"):
            amap.Client("", self.opener).get("/v3/geocode/geo")
        with self.assertRaisesRegex(amap.Failure, "redirect_refused"):
            amap.NoRedirect().redirect_request()
        self.opener.open.assert_not_called()

    def test_no_auth_retry_or_leak(self, _):
        self.opener.open.return_value = response(status="0", infocode="10001", info="dummy_value")
        with self.assertRaisesRegex(amap.Failure, "^amap_10001$"):
            self.run_query(action="text", city="北京", keywords="车站")
        self.opener.open.assert_called_once()

    def test_limited_retry(self, _):
        self.opener.open.side_effect = HTTPError("hidden", 503, "hidden", {}, None)
        with self.assertRaisesRegex(amap.Failure, "^http_503$"):
            self.run_query(action="text", city="北京", keywords="车站")
        self.assertEqual(self.opener.open.call_count, 2)
