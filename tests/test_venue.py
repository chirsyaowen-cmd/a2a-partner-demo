import sqlite3
import tempfile
import unittest
from pathlib import Path

import discovery_store
import venue
from invitation_demo import WAITING
from partner_web import Instance, workspace


class VenueTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.config = Instance("创业方", "投资方", "https://a.example", "https://b.example", Path(tmp))
        app = workspace(self.config, 8766)
        await self.enterAsyncContext(app.router.lifespan_context(app))

    def test_only_stored_agent_messages_in_current_financing_role(self):
        with discovery_store.database(self.config.data) as db:
            db.execute("INSERT INTO profile(id,participant_role) VALUES(1,'founder')")
        with sqlite3.connect(self.config.data / "outbox.sqlite") as db:
            db.execute("""INSERT INTO sent(id,peer_url,peer_name,body,task_id,state,funding_screening)
                          VALUES('inv','https://b.example','投资方','私下拟稿','task',?,1)""", (WAITING,))
            for seq, speaker in enumerate(("sender", "owner", "system", "agent", "sender_agent")):
                db.execute("INSERT INTO sent_chat VALUES(?,?,?,?,?,?)",
                           ("inv", seq, str(seq), speaker, str(seq), None))
        rooms = venue.conversations(self.config)
        self.assertEqual([(r["founder"],r["investor"]) for r in rooms], [("创业方","投资方")])
        self.assertEqual([(m["role"],m["text"]) for m in rooms[0]["messages"]],
                         [("investor","3"),("founder","4")])
        with discovery_store.database(self.config.data) as db:
            db.execute("UPDATE profile SET participant_role='investor'")
        self.assertEqual(venue.conversations(self.config), [])

    def test_only_acknowledged_current_discovery_session(self):
        with discovery_store.database(self.config.data) as db:
            db.execute("INSERT INTO profile(id,participant_role) VALUES(1,'investor')")
            db.execute("INSERT INTO discovery_settings VALUES('investor',1,1,'','','{}')")
            db.execute("""INSERT INTO discovery_directory VALUES('p',
                        '{"active":true,"kind":"project","name":"项目方"}')""")
            db.execute("""INSERT INTO discovery_matches(id,scope,peer_id,session)
                          VALUES('match','investor','p','current')""")
            for seq,session,status in ((0,"old","answered"),(1,"current","withdrawn"),(2,"current","answered")):
                db.execute("""INSERT INTO discovery_questions(direction,id,scope,peer_id,peer_name,question,
                              topic,match_id,session,target_card,status,answer)
                              VALUES('out',?,'investor','p','项目方',?,'topic','match',?,'p',?,?)""",
                           (str(seq), f"问{seq}", session,status,f"答{seq}"))
        rooms=venue.conversations(self.config)
        self.assertEqual([m["text"] for m in rooms[0]["messages"]],["问2","答2"])
        self.assertEqual([m["role"] for m in rooms[0]["messages"]],["investor","founder"])
        with discovery_store.database(self.config.data) as db:
            db.execute("UPDATE discovery_settings SET enabled=0")
        self.assertEqual(venue.conversations(self.config), [])
