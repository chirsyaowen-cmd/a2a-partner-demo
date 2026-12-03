"""按工作台和北京时间日期记录模型用量，并在请求前预留预算。"""
import contextvars
import json
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

_current = contextvars.ContextVar('model_usage', default=None)


class BudgetExceeded(RuntimeError):
    pass


def day():
    return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()


def initialize(data):
    data.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(data / 'profile.sqlite')) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS model_usage (
            id TEXT PRIMARY KEY, day TEXT NOT NULL, purpose TEXT NOT NULL,
            reserved INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
            state TEXT NOT NULL, budgeted INTEGER NOT NULL DEFAULT 1)''')
        db.execute('BEGIN IMMEDIATE')
        if 'budgeted' not in {row[1] for row in db.execute('PRAGMA table_info(model_usage)')}:
            db.execute('ALTER TABLE model_usage ADD COLUMN budgeted INTEGER NOT NULL DEFAULT 1')


@contextmanager
def context(data, purpose, *, daily_budget=20000):
    initialize(data)
    token = _current.set((data, purpose, daily_budget))
    try:
        yield
    finally:
        _current.reset(token)


def complete(client, **kwargs):
    current = _current.get()
    if current is None:
        return client.chat.completions.create(**kwargs)
    data, purpose, budget = current
    # UTF-8 byte count bounds the text tokens conservatively, with envelope allowance.
    reserved = len(json.dumps(kwargs, ensure_ascii=False).encode()) + 256 + kwargs.get('max_tokens', 450)
    key = str(uuid4())
    with closing(sqlite3.connect(data / 'profile.sqlite', timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        used = db.execute('SELECT COALESCE(SUM(reserved),0) FROM model_usage WHERE day=? AND budgeted=1', (day(),)).fetchone()[0]
        if budget is not None and used + reserved > budget:
            raise BudgetExceeded('今日模型额度已用完，将在额度恢复后继续。')
        db.execute('INSERT INTO model_usage(id,day,purpose,reserved,input_tokens,output_tokens,state,budgeted) VALUES(?,?,?,?,NULL,NULL,?,?)',
                   (key, day(), purpose, reserved, 'pending', int(budget is not None)))
    try:
        response = client.chat.completions.create(**kwargs)
    except Exception:
        with closing(sqlite3.connect(data / 'profile.sqlite', timeout=10)) as db, db:
            db.execute("UPDATE model_usage SET state='unknown' WHERE id=?", (key,))
        raise
    usage = getattr(response, 'usage', None)
    incoming = getattr(usage, 'prompt_tokens', None)
    outgoing = getattr(usage, 'completion_tokens', None)
    known = isinstance(incoming, int) and isinstance(outgoing, int)
    with closing(sqlite3.connect(data / 'profile.sqlite', timeout=10)) as db, db:
        db.execute('UPDATE model_usage SET reserved=?,input_tokens=?,output_tokens=?,state=? WHERE id=?',
                   (incoming + outgoing if known else reserved, incoming if known else None,
                    outgoing if known else None, 'complete' if known else 'unknown', key))
    return response


def ask(data, purpose, instructions, payload, *, max_tokens=450, timeout=7, daily_budget=20000):
    import clarifications
    with context(data, purpose, daily_budget=daily_budget):
        return clarifications.model_json(instructions, payload, max_tokens=max_tokens, timeout=timeout)


def snapshot(data, *, daily_budget=20000):
    initialize(data)
    with closing(sqlite3.connect(data / 'profile.sqlite')) as db:
        row = db.execute('''SELECT COUNT(*),COALESCE(SUM(input_tokens),0),COALESCE(SUM(output_tokens),0),
            COALESCE(SUM(CASE WHEN state!='complete' THEN reserved ELSE 0 END),0),
            COALESCE(SUM(reserved),0),
            COALESCE(SUM(CASE WHEN budgeted=1 THEN reserved ELSE 0 END),0)
            FROM model_usage WHERE day=?''', (day(),)).fetchone()
    return dict(day=day(),calls=row[0],input_tokens=row[1],output_tokens=row[2],
                reserved_tokens=row[3],used_tokens=row[4],budget=daily_budget,
                automatic_used_tokens=row[5], actual_tokens=row[1]+row[2],
                budget_remaining=max(0,daily_budget-row[5]), remaining_tokens=max(0,daily_budget-row[5]))
