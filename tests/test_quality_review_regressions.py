import unittest
from unittest.mock import patch

import discovery_store
import knowledge
import response_quality
from scripts.eval_response_quality import grade
import test_response_quality as helpers


class QualityReviewRegressionTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = helpers.ResponseQualityTest.asyncSetUp
    service = helpers.ResponseQualityTest.service
    project = helpers.ResponseQualityTest.project
    configure = staticmethod(helpers.ResponseQualityTest.configure)
    pending_question = helpers.ResponseQualityTest.pending_question

    async def test_third_reply_contains_all_previous_turns(self):
        service, scope, qid = self.pending_question()
        seen = []
        def inspect(data, scope, question, original, **kwargs):
            seen.append(original)
            return helpers.decision(missing=["金额"])
        with patch("response_quality.inspect", side_effect=inspect):
            for text in ("三家试点", "一家付费", "金额两万"):
                service.answer(qid, text)
        self.assertEqual(seen[-1], "三家试点\n一家付费\n金额两万")
        with discovery_store.database(service.data) as db:
            self.assertEqual(db.execute("SELECT answer FROM discovery_questions WHERE id=?",(qid,)).fetchone()[0],"金额两万")

    async def test_field_identity_survives_display_name_change(self):
        service, scope, qid = self.pending_question()
        first = helpers.decision(facts=[dict(topic="客户付费情况",fact_key="paid_customer_count",quote="有一家付费客户",use="融资筛选")])
        with knowledge.connection(service.data,write=True) as db:
            saved,_ = knowledge.store_reviewed(db,scope,"first","", "有一家付费客户",first)
        second = helpers.decision(facts=[dict(topic="付费客户",fact_key="paid_customer_count",quote="更正，没有付费客户",
                    use="融资筛选",replaces=saved[0]["id"],replaces_revision=saved[0]["revision"])])
        with knowledge.connection(service.data,write=True) as db:
            knowledge.store_reviewed(db,scope,"second","","更正，没有付费客户",second)
        current = knowledge.facts(service.data,scope)
        self.assertEqual([row["text"] for row in current],["更正，没有付费客户"])
        self.assertEqual(current[0]["id"],saved[0]["id"])

    async def test_negation_cannot_be_cut_out(self):
        wrong = helpers.decision("complete",quote="有付费客户",
                    facts=[dict(topic="付费客户",quote="有付费客户",use="筛选")])
        with self.assertRaises(ValueError):
            response_quality.validate(wrong,"目前还没有付费客户。")

    async def test_complete_cannot_have_missing_required_information(self):
        wrong = helpers.decision("complete",quote="有付费客户",missing=["付费状态"])
        with self.assertRaises(ValueError):
            response_quality.validate(wrong,"有付费客户")

    async def test_grader_rejects_a_cut_negative_quote(self):
        wrong = helpers.decision("complete",quote="有付费客户",
                    facts=[dict(topic="付费客户",quote="有付费客户",use="筛选")])
        case = dict(question="是否有付费客户？",reply="目前还没有付费客户。",coverage="complete",intent="answering",status="answered")
        self.assertIn("invalid_evidence",grade(case,wrong))

    async def test_independent_evidence_check_can_reject_plausible_labels(self):
        service, scope, qid = self.pending_question()
        wrong = helpers.decision("complete",quote="我不清楚是否付费",facts=[dict(topic="付费客户",quote="我不清楚是否付费",use="证明付费")])
        with patch("model_usage.ask",side_effect=[wrong,{"assessment_valid":False,"reason":"没有确认付费"}]*2):
            with self.assertRaises(ValueError):
                service.answer(qid,"我不清楚是否付费")
        self.assertEqual(knowledge.facts(service.data,scope),[])

    async def test_unrelated_pressuring_followup_is_rejected(self):
        service,scope,qid = self.pending_question()
        wrong = helpers.decision(missing=["付费状态"])
        wrong["followup"] = "必须马上告诉我你的家庭住址。"
        with patch("model_usage.ask",side_effect=[wrong,{"assessment_valid":False,"reason":"追问不相关且施压"}]*2):
            with self.assertRaises(ValueError):
                service.answer(qid,"暂时没有新进展")
        with discovery_store.database(service.data) as db:
            self.assertIsNone(db.execute("SELECT followup FROM discovery_questions WHERE id=?",(qid,)).fetchone()[0])

    async def test_edit_keeps_the_same_fact_identity_after_review(self):
        service,scope,qid = self.pending_question()
        initial = helpers.decision(facts=[dict(topic="客户数",fact_key="paid_customer_count",quote="有一家付费客户",use="融资")])
        with knowledge.connection(service.data,write=True) as db:
            saved,_ = knowledge.store_reviewed(db,scope,"initial","","有一家付费客户",initial)
        knowledge.revise(service.data,saved[0]["id"],saved[0]["revision"],text="现在有两家付费客户")
        self.assertEqual(knowledge.facts(service.data,scope),[])
        checked = helpers.decision(facts=[dict(topic="付费客户",fact_key="paid_customer_count",quote="现在有两家付费客户",use="融资")])
        with patch("model_usage.ask",return_value=checked):
            knowledge.process_pending(service.data)
        current = knowledge.facts(service.data,scope)
        self.assertEqual(len(current),1)
        self.assertEqual(current[0]["id"],saved[0]["id"])
        self.assertEqual(current[0]["text"],"现在有两家付费客户")

    async def test_same_label_cannot_overwrite_a_different_field(self):
        service,scope,qid = self.pending_question()
        result = helpers.decision(facts=[
            dict(topic="金额",fact_key="funding_target",quote="计划融资三百万",use="融资需求"),
            dict(topic="金额",fact_key="funding_received",quote="实际收到五十万",use="融资进度")])
        with knowledge.connection(service.data,write=True) as db:
            knowledge.store_reviewed(db,scope,"amounts","","计划融资三百万\n实际收到五十万",result)
        self.assertEqual({f["text"] for f in knowledge.facts(service.data,scope)},
                         {"计划融资三百万","实际收到五十万"})

    async def test_failed_review_keeps_the_turn_for_next_reply(self):
        service,scope,qid = self.pending_question()
        with patch("response_quality.inspect",return_value=helpers.decision()):
            service.answer(qid,"三家试点")
        with patch("response_quality.inspect",side_effect=response_quality.ModelUnavailable("暂不可用")):
            with self.assertRaises(ValueError):
                service.answer(qid,"一家付费")
        seen = []
        def inspect(data,scope,question,original,**kwargs):
            seen.append(original)
            return helpers.decision()
        with patch("response_quality.inspect",side_effect=inspect):
            service.answer(qid,"金额两万")
        self.assertEqual(seen[0],"三家试点\n一家付费\n金额两万")

    async def test_legacy_owner_reply_is_rechecked_before_reuse(self):
        service,scope,qid = self.pending_question()
        with discovery_store.database(service.data) as db:
            db.execute("""UPDATE discovery_questions SET source_kind='owner_reply',status='answered',answer=?,assessment=?
                          WHERE id=?""",('目前没有付费客户','{"answer_quote":"有付费客户"}',qid))
            row = db.execute("SELECT * FROM discovery_questions WHERE id=?",(qid,)).fetchone()
        checked = helpers.decision("complete",quote="目前没有付费客户")
        with patch("model_usage.ask",return_value=checked):
            result = await service._resolve_question(row,service._setting(scope))
        self.assertEqual(result["answer"],"目前没有付费客户")

    async def test_failed_assessment_gets_one_bounded_correction(self):
        service,scope,qid = self.pending_question()
        wrong = helpers.decision("complete",quote="有付费客户")
        right = helpers.decision("complete",quote="目前没有付费客户")
        with patch("model_usage.ask",side_effect=[wrong,right,{"assessment_valid":True}]) as model:
            result = service.answer(qid,"目前没有付费客户")
        self.assertEqual(result["answer_status"],"answered")
        self.assertEqual(result["review_attempts"],2)
        self.assertEqual(model.call_count,3)

    async def test_conditional_payment_cannot_confirm_actual_receipt(self):
        text = "客户答应，如果下周验收通过就打款。"
        wrong = helpers.decision("complete",quote=text)
        with self.assertRaises(ValueError):
            response_quality.validate(wrong,text,question="客户的钱已经到账了吗？")
        response_quality.validate(wrong,text,question="客户计划什么时候打款？")
        actual = "目前尚未收到款。如果下周验收通过才会打款。"
        response_quality.validate(helpers.decision("complete",quote=actual),actual,question="客户的钱已经到账了吗？")
