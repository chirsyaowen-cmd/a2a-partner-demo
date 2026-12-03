"""收件人自己的项目，以及收到的邀约与项目之间的归属关系。"""
from uuid import uuid4


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS invitation_projects (
        task TEXT PRIMARY KEY, project_id TEXT NOT NULL
    )""")


def catalog(db):
    return [dict(row) for row in db.execute("SELECT id,name FROM owner.project_names ORDER BY name,id")]


def for_task(db, task):
    row = db.execute("""SELECT p.id, p.name FROM owner.project_names p
        JOIN invitation_projects i ON i.project_id=p.id WHERE i.task=?""", (task,)).fetchone()
    return dict(row) if row else None


def assign(db, task, selection):
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM tasks WHERE id=?", (task,)).fetchone():
        raise ValueError("本机收件箱里没有这封邀约。")
    if "name" in selection:
        name = selection["name"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("项目名称须为 1 至 80 字。")
        name = name.strip()
        current = for_task(db, task)
        if current and current["name"] == name:
            return current
        if db.execute("SELECT 1 FROM owner.project_names WHERE name=?", (name,)).fetchone():
            raise ValueError("已有同名项目，请从列表选择。")
        project_id = str(uuid4())
        db.execute("""INSERT INTO owner.projects(project_id,name,version,filename,pages,passages,active)
                      VALUES(?,?,'','',0,'[]',0)""", (project_id, name))
    elif "project_id" in selection:
        project_id = selection["project_id"]
        if project_id is None:
            db.execute("DELETE FROM invitation_projects WHERE task=?", (task,))
            return None
        if not isinstance(project_id, str) or not db.execute(
            "SELECT 1 FROM owner.project_names WHERE id=?", (project_id,)
        ).fetchone():
            raise ValueError("请选择本工作台已有的项目。")
    else:
        raise ValueError("请选择项目或填写新项目名称。")
    db.execute("""INSERT INTO invitation_projects(task,project_id) VALUES(?,?)
        ON CONFLICT(task) DO UPDATE SET project_id=excluded.project_id""", (task, project_id))
    return for_task(db, task)
