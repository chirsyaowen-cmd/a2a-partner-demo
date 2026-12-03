import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import clarifications
import model_usage as usage


class ModelUsageTest(unittest.TestCase):
    def test_json_response_mode_always_includes_provider_required_instruction(self):
        client = Mock()
        client.__enter__ = Mock(return_value=client)
        client.__exit__ = Mock(return_value=False)

        def completion(**request):
            if not any('json' in message['content'].lower() for message in request['messages']):
                raise ValueError('JSON mode requires a JSON instruction')
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"status":"ask"}'))])

        client.chat.completions.create.side_effect = completion
        with patch('clarifications.model_client', return_value=client):
            self.assertEqual(clarifications.model_json('核对候选资料', {'项目':'工厂试点'}), {'status':'ask'})

    def test_actual_usage_and_budget(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            client = Mock()
            client.chat.completions.create.return_value = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8))
            with usage.context(data, 'test', daily_budget=1000):
                usage.complete(client, messages=[], max_tokens=10)
            self.assertEqual(usage.snapshot(data)['used_tokens'], 20)
            with usage.context(data, 'test', daily_budget=20):
                with self.assertRaises(usage.BudgetExceeded):
                    usage.complete(client, messages=[], max_tokens=10)
            self.assertEqual(client.chat.completions.create.call_count, 1)

    def test_failure_keeps_reservation(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            client = Mock()
            client.chat.completions.create.side_effect = TimeoutError()
            with usage.context(data, 'test'):
                with self.assertRaises(TimeoutError):
                    usage.complete(client, messages=[], max_tokens=10)
            result = usage.snapshot(data)
            self.assertEqual(result['calls'], 1)
            self.assertGreater(result['reserved_tokens'], 10)
            self.assertEqual(result['input_tokens'], 0)

    def test_manual_usage_does_not_consume_automatic_budget(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            client = Mock()
            client.chat.completions.create.return_value = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=30000, completion_tokens=8))
            with usage.context(data, 'manual', daily_budget=None):
                usage.complete(client, messages=['x'*40000], max_tokens=1500)
            client.chat.completions.create.return_value = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8))
            with usage.context(data, 'automatic', daily_budget=1000):
                usage.complete(client, messages=[], max_tokens=10)
            result = usage.snapshot(data, daily_budget=1000)
            self.assertEqual(result['automatic_used_tokens'],20)
            self.assertEqual(result['used_tokens'],30028)
            self.assertEqual(result['budget_remaining'],980)

    def test_migrates_existing_ledger(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as root:
            data = Path(root)
            with sqlite3.connect(data/'profile.sqlite') as db:
                db.execute('CREATE TABLE model_usage(id TEXT PRIMARY KEY,day TEXT,purpose TEXT,reserved INTEGER,input_tokens INTEGER,output_tokens INTEGER,state TEXT)')
                db.execute('INSERT INTO model_usage VALUES(?,?,?,?,?,?,?)',('old',usage.day(),'test',50,30,20,'complete'))
            result = usage.snapshot(data)
            self.assertEqual(result['automatic_used_tokens'],50)
