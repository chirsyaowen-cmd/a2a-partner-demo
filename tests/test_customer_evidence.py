import unittest
from unittest.mock import patch

import customer_evidence


class CustomerEvidenceTest(unittest.TestCase):
    def test_unverified_claims_do_not_get_a_page_number(self):
        pilot = {"page": 8, "quote": "乙厂在免费试点。", "summary": "乙厂在免费试点"}
        sources = {"BP": {8: pilot["quote"]}, "创始人原话": ["乙厂已付费。"]}
        cases = [
            (dict(name="乙厂", bp=dict(pilot, page=6)), "single"),
            (dict(name="甲厂", bp=pilot), "single"),
            (dict(name="乙厂", bp=dict(pilot, summary="乙厂已经付费")), "invalid"),
            (dict(name="甲厂", founder={"quote":"甲厂已付费", "summary":"甲厂已付费"}), "single"),
        ]
        for item, finding in cases:
            with self.subTest(item=item), patch("clarifications.model_json", side_effect=[
                {"customers":[item]}, {"findings":{item["name"]:finding}}
            ]), self.assertRaises(ValueError):
                customer_evidence.draft("甲厂、乙厂都付费了吗？", sources)

    def test_reported_payment_and_a_free_pilot_are_attributed_separately(self):
        claim = "乙厂、丙厂都已付费。"
        items = [{"name":"乙厂", "bp":{"page":8, "quote":"乙厂免费试点。", "summary":"乙厂在免费试点"},
                  "founder":{"quote":claim, "summary":"乙厂已付费"}},
                 {"name":"丙厂", "founder":{"quote":claim, "summary":"丙厂已付费"}}]
        check = {"findings":{"乙厂":"conflict", "丙厂":"single"}, "reason":"丙厂仅有自述"}
        with patch("clarifications.model_json", side_effect=[{"customers":items}, check]):
            reply = customer_evidence.draft("这两家付费了吗？", {"BP":{8:"乙厂免费试点。"}, "创始人原话":[]}, claim)
        self.assertEqual(reply, "乙厂在免费试点（BP 第 8 页）。乙厂已付费（创始人自述，与该页 BP 的记载有出入）。\n"
                         "丙厂已付费（仅创始人自述，BP 未佐证）。")
