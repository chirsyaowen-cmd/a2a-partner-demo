from quality_fixtures import accepted
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import knowledge


class KnowledgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        knowledge.initialize(self.data)
        self.scopes = []
        with knowledge.connection(self.data,write=True) as db:
            for active,quote in enumerate(["桃园销售额一万元","茶园正在试销"]):
                pid = str(uuid4())
                db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active)
                              VALUES(?,?,?,?,?,?)""",(pid,pid,"BP.pdf",1,json.dumps([[1,quote]]),active))
                self.scopes.append("project:"+pid)

    def test_revision_expiry_retraction_and_restart(self):
        scope,other = self.scopes
        with patch("clarifications.today",return_value=date(2027,1,31)):
            data = (self.data,scope,"q1","能投多少？","这两个月只能投一万")
            saved = knowledge.remember(*data,shared=True)
            self.assertEqual(saved["expires_on"],"2027-03-31")
            self.assertEqual(knowledge.remember(*data,shared=True),saved)
            with self.assertRaises(ValueError):
                knowledge.remember(*data[:-1],"两万",shared=True)
            self.assertEqual(knowledge.facts(self.data,other),[])
            public = knowledge.fingerprint(self.data,scope,shared_only=True)
            fixed = knowledge.remember(self.data,scope,"q2","能投多少？","现改成两万",shared=True)
            self.assertEqual((saved["id"],fixed["revision"]),(fixed["id"],2))
            self.assertNotEqual(public,knowledge.fingerprint(self.data,scope,shared_only=True))
            with self.assertRaises(ValueError):
                knowledge.revise(self.data,saved["id"],1,retract=True)
            knowledge.revise(self.data,saved["id"],2,expires_on="2027-03-01")
        with patch("clarifications.today",return_value=date(2027,3,1)):
            self.assertEqual(knowledge.facts(self.data,scope),[])
        knowledge.revise(self.data,saved["id"],3,retract=True)
        with knowledge.connection(self.data) as db:
            history = db.execute("SELECT text FROM knowledge_versions WHERE id=? ORDER BY revision",(saved["id"],)).fetchall()
            self.assertEqual([r[0] for r in history],[data[-1],"现改成两万","现改成两万","现改成两万"])
        original = knowledge.identity(self.data)
        knowledge.initialize(self.data)
        self.assertEqual(original,knowledge.identity(self.data))
        self.assertEqual(knowledge.facts(self.data,scope),[])

    def test_scope_binding_and_explicit_sharing(self):
        scope,other = self.scopes
        task = str(uuid4())
        self.assertEqual(knowledge.task_scope(self.data,task),"invitation:"+task)
        knowledge.bind_task(self.data,task,scope)
        with self.assertRaises(ValueError):
            knowledge.bind_task(self.data,task,other)
        self.assertEqual(knowledge.task_scope(self.data,task),scope)
        knowledge.remember(self.data,scope,"a","城市？","成都")
        self.assertEqual(knowledge.sources(self.data,scope),[])
        self.assertEqual({r["text"] for r in knowledge.sources(self.data,scope,shared_only=False)},
                         {"成都","桃园销售额一万元"})
        self.assertEqual({r["text"] for r in knowledge.sources(self.data,other,shared_only=False)},
                         {"茶园正在试销"})

    def test_pending_retry_keeps_original_and_idles_after_success(self):
        scope = self.scopes[0]
        original = knowledge.capture(self.data,scope,"chat:1","这次只找种子轮")
        with patch("model_usage.ask",side_effect=[{},accepted("", "这次只找种子轮"),{"assessment_valid":True}]) as ask:
            self.assertEqual(knowledge.process_pending(self.data),0)
            self.assertEqual(knowledge.facts(self.data,scope),[])
            self.assertEqual(knowledge.all_memories(self.data)[0]["text"],original["text"])
            self.assertEqual(knowledge.process_pending(self.data),0)
            with knowledge.connection(self.data,write=True) as db:
                db.execute("UPDATE knowledge_pending SET due=0")
            self.assertEqual(knowledge.process_pending(self.data),1)
            self.assertEqual(knowledge.process_pending(self.data),0)
            self.assertEqual(ask.call_count,3)
        [fixed] = knowledge.facts(self.data,scope)
        self.assertEqual((fixed["topic"],fixed["text"]),("投资轮次",original["text"]))

    def test_owner_list_includes_expired_and_retracted_with_scope_and_original_words(self):
        scope = "invitation:" + str(uuid4())
        old = knowledge.remember(self.data,scope,"a","能投入多少？","每周一天",expires_on="2020-01-01")
        other = knowledge.remember(self.data,"general","b","地点？","北京")
        knowledge.revise(self.data,other["id"],1,retract=True)
        removed,expired = knowledge.all_memories(self.data)
        self.assertEqual((removed["state"],expired["state"]),("retracted","expired"))
        self.assertIn("每周一天",old["notice"])
        self.assertIn("本次邀约",old["notice"])
        self.assertEqual(knowledge.facts(self.data,scope),[])

    def test_remote_answer_requires_the_bound_incoming_project(self):
        owner = str(uuid4())
        pid = self.scopes[0].split(":")[1]
        peer = owner + ":" + pid
        scope = "peer-project:"+peer
        question_id = str(uuid4())
        event = "discovery:"+question_id
        args = (self.data,scope,event,"这次能投多少？","只能投一万")
        with self.assertRaises(ValueError):
            knowledge.remember(*args)
        with knowledge.connection(self.data,write=True) as db:
            db.execute("""CREATE TABLE discovery_questions(direction,scope,id,peer_id,fact_scope,question,status,peer_name)""")
            db.execute("INSERT INTO discovery_questions VALUES('in','investor',?,?,?,?,'waiting_owner','青田融资')",
                       (question_id,peer,scope,args[3]))
        saved = knowledge.remember(*args,shared=True)
        self.assertEqual(knowledge.sources(self.data,scope),[saved])
        self.assertEqual(knowledge.all_memories(self.data)[0]["scope_label"],"青田融资")
        self.assertNotIn(pid[:8], saved["notice"])
        self.assertEqual(knowledge.sources(self.data,self.scopes[0]),[])
        colliding_peer = "peer-project:"+str(uuid4())+":"+pid
        self.assertEqual(knowledge.sources(self.data,colliding_peer),[])
        with self.assertRaises(ValueError):
            knowledge.remember(self.data,colliding_peer,event,args[3],args[4],shared=True)

    def test_legacy_times_remain_unknown_while_new_versions_are_timestamped(self):
        scope = self.scopes[0]
        saved = knowledge.remember(self.data,scope,"first","客户？","茶农")
        with knowledge.connection(self.data,write=True) as db:
            db.execute("ALTER TABLE knowledge_versions DROP COLUMN recorded_at")
        knowledge.initialize(self.data)
        [old] = knowledge.all_memories(self.data)
        self.assertIsNone(old["recorded_at"])
        self.assertEqual(old["scope_label"],"BP.pdf")
        self.assertNotIn(scope.split(":")[1][:8],old["notice"])
        edited = knowledge.revise(self.data,saved["id"],1,text="果农")
        self.assertEqual(datetime.fromisoformat(edited["recorded_at"]).utcoffset(),timedelta(0))
        self.assertEqual(edited["event_id"].split(":")[0],"edit")

    def test_unavailable_model_stops_after_four_tries_and_edit_requeues(self):
        scope = self.scopes[0]
        saved = knowledge.capture(self.data,scope,"c1","目前只投早期")
        with patch("model_usage.ask",return_value={}) as ask:
            for _ in range(6):
                with knowledge.connection(self.data,write=True) as db:
                    db.execute("UPDATE knowledge_pending SET due=0")
                self.assertEqual(knowledge.process_pending(self.data),0)
            self.assertEqual(ask.call_count,4)
            self.assertEqual(knowledge.facts(self.data,scope),[])
            knowledge.revise(self.data,saved["id"],1,text="目前只投成长期")
            ask.return_value = accepted("", "目前只投成长期", "轮次")
            self.assertEqual(knowledge.process_pending(self.data),1)
            self.assertEqual(ask.call_count,6)

    def test_relative_deadline_does_not_restart_on_edit_or_retraction(self):
        with patch("clarifications.today",return_value=date(2027,1,3)):
            saved = knowledge.remember(self.data,"investor","one","最近能投多少？","未来两个月只能投一万")
        with patch("clarifications.today",return_value=date(2027,2,3)):
            edited = knowledge.revise(self.data,saved["id"],1,text="未来两个月只能投两万",expires_on=None)
            self.assertEqual(edited["expires_on"],"2027-03-03")
            with self.assertRaisesRegex(ValueError,"期限"):
                knowledge.revise(self.data,saved["id"],2,expires_on="2027-03-05")
            removed = knowledge.revise(self.data,saved["id"],2,retract=True,expires_on=None)
            self.assertEqual(removed["expires_on"],"2027-03-03")

    def test_binding_upgrade_prefers_existing_project_assignment(self):
        import clarifications
        assigned,old_only,investor = (str(uuid4()) for _ in range(3))
        first,second = self.scopes
        knowledge.bind_task(self.data,assigned,second)
        with knowledge.connection(self.data,write=True) as db:
            db.execute("CREATE TABLE task_scopes(task TEXT PRIMARY KEY,scope TEXT NOT NULL)")
            db.executemany("INSERT INTO task_scopes VALUES(?,?)",
                           [(assigned,first),(old_only,first),(investor,"investor")])
        knowledge.initialize(self.data)
        knowledge.initialize(self.data)
        self.assertEqual(knowledge.task_scope(self.data,assigned),second)
        self.assertEqual(knowledge.task_scope(self.data,old_only),first)
        self.assertEqual(knowledge.task_scope(self.data,investor),"invitation:"+investor)
        with clarifications.database(self.data) as db:
            self.assertFalse(db.execute("SELECT 1 FROM owner.sqlite_master WHERE name='task_scopes'").fetchone())
