import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from openai.types.chat import ChatCompletionMessageFunctionToolCall

import project_introduction
from partner_web import Instance, workspace


class ProjectIntroductionTest(unittest.IsolatedAsyncioTestCase):
    async def test_upload_answer_confirm_replace_and_reopen(self):
        with tempfile.TemporaryDirectory() as temp:
            cfg = Instance("创始人", "投资人", "https://a", "https://b", Path(temp))
            pdf = (Path(__file__).parent / "fixtures/orchard-bp.pdf").read_bytes()
            quote = "We monitor soil moisture for grape growers."
            question = "更看重农业投资经验，还是引荐种植户？"
            result = {"introduction": "我们帮种植户监测土壤湿度。",
                      "facts": [{"kind": "fact", "page": 2, "quote": quote}], "question": question}
            app = workspace(cfg, 8765)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                base_url="https://a", transport=httpx.ASGITransport(app=app), headers={"X-Workspace-Action": "1"}
            ) as client:
                model = self.enterContext(patch("clarifications.model_json", return_value=result))
                async def projects():
                    return (await client.get("/workspace")).json()["projects"]

                async def submit(op, project, **payload):
                    return await client.post("/workspace/intro-" + op, json={
                        "id": project["project_id"], "revision": project["revision"], **payload})

                await client.post("/workspace/role", json={"participant_role": "founder"})
                upload = "/workspace/bp?name=Orchard.pdf"
                self.assertEqual((await client.post(upload, content=pdf)).status_code, 200)
                first, = await projects()
                self.assertIn(quote, model.call_args.args[1]["BP"][2])
                self.assertEqual(first["facts"], result["facts"])
                self.assertEqual((first["status"], first["question"]), ("draft", question))
                followup = "试点阶段，你更需要投资人协助评估产品，还是引荐下一家种植户？"
                sdk = self.enterContext(patch("clarifications.model_client"))
                create = sdk.return_value.__enter__.return_value.chat.completions.create
                def tool_response(name, **args):
                    call = ChatCompletionMessageFunctionToolCall(id="call-id", type="function",
                        function={"name": name, "arguments": json.dumps(args)})
                    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))])

                read = tool_response("read_project_context")
                create.side_effect = [read, tool_response("delete_project")]
                self.assertEqual((await submit("answer", first, answer="懂行业就好")).status_code, 400)
                self.assertEqual(await projects(), [first])
                create.side_effect = [read, tool_response("ask_founder", question=followup)]
                self.assertEqual((await submit("answer", first, answer="懂行业就好")).status_code, 200)
                pending, = await projects()
                history = [{"question": question, "answer": "懂行业就好"}]
                self.assertEqual(pending["fa_history"], history)
                self.assertEqual((pending["question"], pending["answer"], pending["preference"]), (followup, "", ""))
                update = tool_response("update_draft", introduction=first["introduction"], preference="优先引荐种植户")
                create.side_effect = [read, update, read, update]  # 包含后续更换 BP 时重新生成草稿
                self.assertEqual((await submit("answer", pending, answer="后者")).status_code, 200)
                request = create.call_args.kwargs
                self.assertEqual({t["function"]["name"] for t in request["tools"]}, {"ask_founder", "update_draft"})
                messages = request["messages"]
                self.assertEqual(json.loads(messages[1]["content"]), {"原问题": followup, "本人回答": "后者"})
                self.assertEqual(messages[-1]["tool_call_id"], messages[-2]["tool_calls"][0]["id"])
                context = json.loads(messages[-1]["content"])
                self.assertEqual(context["此前问答"], history)
                self.assertEqual(context["材料依据"], first["facts"])
                self.assertEqual((await submit("confirm", first, introduction="旧版本")).status_code, 409)
                answered, = await projects()
                self.assertEqual(answered["facts"], first["facts"])
                self.assertIn(answered["preference"], answered["introduction"])
                self.assertEqual((answered["answer"], answered["preference"]), ("后者", "优先引荐种植户"))
                final = "我们帮葡萄种植户监测土壤湿度，希望对接更多种植户。"
                self.assertEqual((await submit("confirm", answered, introduction=final)).status_code, 200)
                self.assertEqual((await client.post(upload + "&project=new", content=pdf)).status_code, 200)
                second, confirmed = await projects()
                self.assertNotEqual(second["project_id"], confirmed["project_id"])
                self.assertEqual(second["answer"], "")
                self.assertEqual((confirmed["status"], confirmed["introduction"]), ("confirmed", final))
                self.assertEqual((await client.post(upload, params={"name": "updated.pdf",
                    "project": confirmed["project_id"], "revision": confirmed["revision"]}, content=pdf)).status_code, 200)
                updated, other = await projects()
                self.assertEqual((updated["project_id"], updated["answer"], updated["status"]),
                                 (first["project_id"], "后者", "draft"))
                self.assertEqual(other["project_id"], second["project_id"])
                await client.post("/workspace/role", json={"participant_role": "investor"})
                self.assertEqual(await projects(), [])
                self.assertEqual((await submit("confirm", updated, introduction=final)).status_code, 403)
                await client.post("/workspace/role", json={"participant_role": "founder"})

            app = workspace(cfg, 8765)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                base_url="https://a", transport=httpx.ASGITransport(app=app)
            ) as client:
                self.assertEqual((await client.get("/workspace")).json()["projects"], [updated, other])

    def test_legacy_bp_retry_with_verified_citations(self):
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            profile = data / "profile.sqlite"
            project_id = str(uuid4())
            quote = "工业 AI 质检产品已在两家工厂试点。"
            with closing(sqlite3.connect(profile)) as db, db:
                db.execute("CREATE TABLE profile(id INTEGER PRIMARY KEY, participant_role TEXT)")
                db.execute("INSERT INTO profile VALUES(1,'founder')")
                db.execute("CREATE TABLE business_plan(id INTEGER, version TEXT, filename TEXT, pages INTEGER, passages TEXT)")
                db.execute("INSERT INTO business_plan VALUES(1,?,'试点.pdf',2,?)",
                           (project_id, json.dumps([[1, "种子轮融资"], [2, quote]])))
            cfg = Instance("a", "b", "https://a", "https://b", data)
            workspace(cfg, 8765)
            result = {"introduction": "我们在融种子轮，已有两家工厂试点。",
                      "facts": [{"page": 1, "quote": quote, "kind": "fact"}], "question": "你最看重哪种支持？"}
            with patch("clarifications.model_json", return_value=result):
                with self.assertRaisesRegex(ValueError, "出处"):
                    project_introduction.change(profile, project_id, "generate", {"revision": 1})
                result["facts"][0]["page"] = 2
                result["facts"].append({"page": 1, "quote": "种子轮融资", "kind": "fact"})
                project_introduction.change(profile, project_id, "generate", {"revision": 1})
            with closing(sqlite3.connect(profile)) as db:
                db.row_factory = sqlite3.Row
                project, = project_introduction.projects(db)
                self.assertEqual(project["facts"], result["facts"])
                self.assertEqual(project["revision"], 2)
