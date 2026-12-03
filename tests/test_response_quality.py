import unittest
from datetime import date
from unittest.mock import patch
from uuid import uuid4

import discovery_store
import knowledge
import response_quality
import test_discovery


def decision(coverage="none", intent="answering", facts=None, quote="", missing=None):
    return dict(assessment_valid=True,coverage=coverage, clarity="clear", intent=intent, facts=facts or [],
                answer_quote=quote, missing=missing or [], followup="这次试点已经收到款了吗？")


class ResponseQualityTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = test_discovery.DiscoveryTest.asyncSetUp
    service = test_discovery.DiscoveryTest.service
    project = test_discovery.DiscoveryTest.project
    configure = staticmethod(test_discovery.DiscoveryTest.configure)
    async def test_unreviewed_chat_is_not_reusable(self):
        service = self.service("owner", "founder")
        scope = self.project(service, "工业 AI")
        knowledge.capture(service.data, scope, "hello", "今天咖啡不错", shared=True)
        self.assertEqual(knowledge.facts(service.data, scope), [])

    def pending_question(self):
        service = self.service("owner", "founder")
        scope = self.project(service, "工业 AI")
        self.configure(service, scope, "工业 AI")
        qid = str(uuid4())
        with discovery_store.database(service.data) as db:
            db.execute("""INSERT INTO discovery_questions
                (direction,id,scope,peer_id,peer_name,question,topic,target_card,fact_scope,status)
                VALUES('in',?,?,?,'投资人','试点付费了吗？','paid',?,?,'waiting_owner')""",
                (qid,scope,str(uuid4())+":investor",service.identity["id"]+":"+scope[8:],scope))
        return service, scope, qid

    async def test_defer_does_not_become_answer_or_memory(self):
        service, scope, qid = self.pending_question()
        with patch("model_usage.ask", return_value=decision(intent="deferred")):
            service.answer(qid, "以后再说")
        self.assertEqual(knowledge.facts(service.data, scope), [])
        with discovery_store.database(service.data) as db:
            row = db.execute("SELECT * FROM discovery_questions WHERE id=?", (qid,)).fetchone()
        self.assertEqual(row["status"], "deferred")
        self.assertNotIn(qid, [q["id"] for q in service.snapshot()["questions"]])

    async def test_partial_keeps_useful_fact_and_question_open(self):
        service, scope, qid = self.pending_question()
        result = decision(facts=[dict(topic="团队经验", quote="团队有十年经验", use="判断行业经验")],
                          missing=["试点是否付费"])
        with patch("model_usage.ask", return_value=result):
            receipt = service.answer(qid, "团队有十年经验")
        self.assertNotIn("paid", [f["topic"] for f in knowledge.facts(service.data, scope)])
        self.assertEqual(receipt["answer_status"], "waiting_owner")
        self.assertIn("收到款", service.snapshot()["questions"][0]["question"])

    async def test_clarification_is_bounded_and_owner_can_resume(self):
        service, scope, qid = self.pending_question()
        with patch("model_usage.ask", return_value=decision(missing=["付费状态"])):
            self.assertEqual(service.answer(qid,"不太清楚")["answer_status"],"waiting_owner")
            self.assertEqual(service.answer(qid,"还要看看")["answer_status"],"needs_information")
        self.assertEqual(service.snapshot()["questions"],[])
        result = decision("complete",quote="目前没有付费客户",facts=[dict(topic="付费客户",quote="目前没有付费客户",use="融资初筛")])
        with patch("model_usage.ask",return_value=result):
            self.assertEqual(service.answer(qid,"目前没有付费客户")["answer_status"],"answered")

    async def test_exact_question_does_not_bypass_check(self):
        service, scope, qid = self.pending_question()
        legacy = knowledge.remember(service.data,scope,"legacy","试点付费了吗？","以后再说",shared=True)
        with discovery_store.database(service.data) as db:
            db.execute("UPDATE discovery_questions SET source_kind='owner',source_id=?,status='answered' WHERE id=?",
                       (legacy["id"],qid))
            row = db.execute("SELECT * FROM discovery_questions WHERE id=?",(qid,)).fetchone()
        with patch("model_usage.ask",return_value=decision(intent="deferred")):
            result = await service._resolve_question(row,service._setting(scope))
        self.assertEqual(result["status"],"deferred")
        self.assertNotIn("answer",result)

    async def test_no_invented_quote_and_cached_quality(self):
        service, scope, qid = self.pending_question()
        with patch("model_usage.ask",return_value=decision("complete",quote="已经付款")):
            with self.assertRaises(ValueError):
                service.answer(qid,"有意向书")
        self.assertEqual(knowledge.facts(service.data,scope),[])
        result = decision("complete",quote="没有付费",facts=[dict(topic="付费客户",quote="没有付费",use="融资初筛")])
        with patch("model_usage.ask",return_value=result) as model:
            first = service.answer(qid,"没有付费")
            second = service.answer(qid,"没有付费")
            self.assertEqual(first["id"],second["id"])
            self.assertEqual(model.call_count,2)

    async def test_irrelevant_chat_never_becomes_matching_fact(self):
        service = self.service("owner","founder")
        scope = self.project(service,"质检")
        original = knowledge.capture(service.data,scope,"coffee","咖啡很好喝",shared=True)
        with patch("model_usage.ask",return_value=decision()):
            self.assertEqual(knowledge.process_pending(service.data),1)
        self.assertEqual(knowledge.facts(service.data,scope),[])
        self.assertEqual(knowledge.all_memories(service.data)[0]["text"],original["text"])

    async def test_extracted_fact_keeps_original_expiry(self):
        service = self.service("owner","founder")
        scope = self.project(service,"质检")
        result = decision(facts=[dict(topic="投入时间",quote="每周一天",use="合作安排")])
        with patch("clarifications.today",return_value=date(2026,12,3)):
            with knowledge.connection(service.data,write=True) as db:
                saved, _ = knowledge.store_reviewed(db,scope,"expiry","","未来两个月每周一天",result)
        self.assertEqual(saved[0]["expires_on"],"2027-02-03")


if __name__ == "__main__":
    unittest.main()
