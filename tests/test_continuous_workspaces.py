from quality_fixtures import accepted
import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import AsyncExitStack, closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import directory
import discovery
import knowledge
from partner_web import Instance, workspace
from invitation_demo import peer_client, deliver
from a2a.client.errors import A2AClientError
from a2a.utils.errors import A2AError


class ContinuousWorkspacesTest(unittest.IsolatedAsyncioTestCase):
    async def test_bidirectional_questions_memory_and_idle_ticks(self):
        async def idle(service):
            await asyncio.Future()

        def model(data, purpose, instructions, payload, **kwargs):
            if purpose == 'outgoing-customer-check':
                return {'scope':'general'}
            if purpose == 'response-evidence-check':
                return {'assessment_valid':True}
            if purpose == 'response-quality':
                return accepted(payload['问题'],payload['本人原话'])
            if purpose == 'discovery-match':
                if payload.get('我的身份') == '投资人' and not payload.get('本轮原话'):
                    return dict(status='ask', reason='需要确认付费情况', question='工厂试点已经付费了吗？', topic='paid_customers')
                if payload.get('我的身份') == '创业者' and not payload.get('本轮原话'):
                    return dict(status='ask', reason='确认引荐安排', question='能为这个项目引荐工厂吗？', topic='factory_intro')
                return dict(status='fit', reason='符合当前需求', priority=payload['我的委托'],
                            priority_quote=payload['本轮原话'][0]['answer'])
            return {}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            configs = [Instance('创业者', '', 'http://founder.test', '', root/'founder', token='shared', directory_url='http://directory.test'),
                       Instance('投资人', '', 'http://investor.test', '', root/'investor', token='shared', directory_url='http://directory.test')]
            apps = {config.public_url: workspace(config, 8800+i) for i, config in enumerate(configs)}
            apps['http://directory.test'] = directory.create_app(root/'directory', 'shared')
            online = set(apps)
            async def dispatch(request):
                site = f'{request.url.scheme}://{request.url.host}'
                if site not in online:
                    raise httpx.ConnectError('offline', request=request)
                return await httpx.ASGITransport(app=apps[site]).handle_async_request(request)
            real_client = httpx.AsyncClient
            transport = httpx.MockTransport(dispatch)
            async with AsyncExitStack() as stack:
                stack.enter_context(patch.object(discovery.Discovery, 'run', idle))
                stack.enter_context(patch('httpx.AsyncClient', side_effect=lambda **kw: real_client(transport=transport, **kw)))
                stack.enter_context(patch('reception.propose', return_value={'action':'handoff','text':'已收到邀约。'}))
                mocked = stack.enter_context(patch('model_usage.ask', side_effect=model))
                for app in apps.values():
                    await stack.enter_async_context(app.router.lifespan_context(app))
                clients = [await stack.enter_async_context(real_client(base_url=c.public_url, transport=transport, headers={'X-Workspace-Action':'1'})) for c in configs]
                async def post(client, op, payload):
                    response = await client.post('/workspace/'+op, json=payload)
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()
                for client, role in zip(clients, ('founder','investor')):
                    await post(client,'role',{'participant_role':role})
                project = str(uuid4())
                other_project = str(uuid4())
                with closing(sqlite3.connect(configs[0].data/'profile.sqlite')) as db, db:
                    for pid, active in ((project,1),(other_project,0)):
                        db.execute('''INSERT INTO projects(project_id,version,filename,pages,passages,active,introduction,status)
                            VALUES(?,?,'BP.pdf',1,'[]',?,'工业 AI 工厂试点项目','confirmed')''',(pid,str(uuid4()),active))
                await post(clients[0],'discovery-configure',dict(scope='project:'+project,enabled=True,published=True,summary='工业 AI 工厂试点项目',criteria='能帮助对接工厂',fields={}))
                await post(clients[1],'discovery-configure',dict(scope='investor',enabled=True,published=True,summary='可以帮助对接工厂的投资人',criteria='已有付费试点的工业 AI 项目',fields={}))
                services = [apps[c.public_url].state.discovery for c in configs]
                async def ticks(count=3):
                    for _ in range(count):
                        for service in services:
                            await service.tick()
                        await asyncio.sleep(.03)
                await ticks()
                founder = (await clients[0].get('/workspace/discovery')).json()
                investor = (await clients[1].get('/workspace/discovery')).json()
                self.assertTrue(founder['matches'], founder)
                self.assertTrue(investor['matches'], investor)
                pending = founder['questions']
                self.assertEqual(len(pending),1, founder)
                self.assertFalse((await clients[0].get('/workspace')).json()['recommendations'])
                answer = await post(clients[0], 'discovery-answer',dict(question_id=pending[0]['id'],text='已经付费，昨天收到首笔试点款。'))
                self.assertIn('记住',answer['message'])
                self.assertTrue(knowledge.facts(configs[0].data,'project:'+project))
                self.assertFalse(knowledge.facts(configs[0].data,'project:'+other_project))
                self.assertEqual(len(investor['questions']),1,investor)
                investor_answer = await post(clients[1],'discovery-answer',dict(question_id=investor['questions'][0]['id'],text='可以为这个项目引荐两家工厂。'))
                peer_scope = 'peer-project:'+knowledge.identity(configs[0].data)['id']+':'+project
                self.assertEqual(investor_answer['memory']['scope'],peer_scope)
                self.assertTrue(knowledge.facts(configs[1].data,peer_scope))
                self.assertFalse(knowledge.facts(configs[1].data,'investor'))
                await ticks()
                investor = (await clients[1].get('/workspace/discovery')).json()
                self.assertTrue(any(m['status']=='fit' for m in investor['matches']),investor)
                founder = (await clients[0].get('/workspace/discovery')).json()
                self.assertTrue(any(m['status']=='fit' for m in founder['matches']),founder)
                for client, priority, quote in ((clients[0], '能帮助对接工厂', '可以为这个项目引荐两家工厂。'),
                                                (clients[1], '已有付费试点的工业 AI 项目', '已经付费，昨天收到首笔试点款。')):
                    workspace_data = (await client.get('/workspace')).json()
                    messages = workspace_data['recommendations'][0]['messages']
                    self.assertEqual(len(messages), 1)
                    self.assertIn(priority, messages[0]['text'])
                    self.assertIn('答复里写着「' + quote + '」', messages[0]['text'])
                    self.assertFalse(workspace_data['sent'] or workspace_data['inbox'])
                for sender, receiver, snapshot in ((0,1,founder),(1,0,investor)):
                    match = next(m for m in snapshot['matches'] if m['status']=='fit')
                    invite_id = str(uuid4())
                    await post(clients[sender],'send',dict(id=invite_id,body='希望继续了解合作。',discovery_match_id=match['id']))
                    inbox = (await clients[receiver].get('/workspace')).json()['inbox']
                    self.assertEqual(len(inbox),1)
                    self.assertEqual(inbox[0]['person'],configs[sender].name)
                    expected_scope = 'project:'+project if receiver == 0 else 'invitation:'+inbox[0]['id']
                    self.assertEqual(knowledge.task_scope(configs[receiver].data,inbox[0]['id']),expected_scope)
                    if receiver == 1:
                        await post(clients[receiver], 'say',dict(id=inbox[0]['id'],qid=str(uuid4()),body='仅对这个项目，我可以介绍两家工厂。'))
                        self.assertFalse(knowledge.facts(configs[receiver].data,'investor',shared_only=True))
                    async with peer_client(configs[receiver].public_url, 'shared') as (_, a2a_client):
                        original_scope = 'project:'+project if receiver == 0 else None
                        changed_scope = 'project:'+other_project if receiver == 0 else 'investor'
                        with self.assertRaises((A2AClientError,A2AError,ValueError)):
                            await deliver(a2a_client,'希望继续了解合作。',invite_id,configs[sender].name,recipient_scope=changed_scope)
                        await deliver(a2a_client,'希望继续了解合作。',invite_id,configs[sender].name,recipient_scope=original_scope)
                    self.assertEqual(knowledge.task_scope(configs[receiver].data,inbox[0]['id']),expected_scope)
                await ticks()  # Settle newly captured owner speech before checking idle work.
                calls = mocked.call_count
                await ticks(4)
                self.assertEqual(mocked.call_count,calls)
                again = await post(clients[0],'discovery-answer',dict(question_id=pending[0]['id'],text='已经付费，昨天收到首笔试点款。'))
                self.assertEqual(again['memory']['id'],answer['memory']['id'])
                restarted = discovery.Discovery(configs[1])
                saved = restarted.snapshot()
                self.assertTrue(any(m['status']=='fit' for m in saved['matches']),saved)
                match = next(m for m in saved['matches'] if m['status']=='fit')
                online.remove(configs[0].public_url)
                restarted.retry(match['id'])
                await restarted.tick()
                offline = restarted.snapshot()
                self.assertFalse(any(m['status']=='fit' for m in offline['matches']),offline)
                online.add(configs[0].public_url)
                restarted.retry(match['id'])
                await restarted.tick()
                services[1] = restarted
                fact = answer['memory']
                await post(clients[0],'memory-retract',dict(id=fact['id'],revision=fact['revision']))
                self.assertFalse(knowledge.facts(configs[0].data,'project:'+project))
                await ticks()
                investor = (await clients[1].get('/workspace/discovery')).json()
                self.assertFalse(any(m['status']=='fit' for m in investor['matches']),investor)
