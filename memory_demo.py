"""第一步：从一句话更新合伙人条件，再按含义找回它。"""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT = Path(__file__).resolve().parent
LABELS = {"city": "城市", "role": "角色", "skills": "技能"}
MODEL = "deepseek-flash"
ENDPOINT = "https://api.deepseek.com"
EMBEDDER = "BAAI/bge-small-zh-v1.5"


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = Field(default=None, min_length=1, max_length=120)
    skills: str | None = Field(default=None, min_length=1, max_length=250)


def extract(text, current, key):
    """让 DeepSeek 只返回本轮明确修改的字段，其余字段由程序保留。"""
    prompt = """从用户的陈述中提取找合伙人的条件，输出一个 JSON 对象。
支持 city（城市要求）、role（角色）、skills（技能要求），值用简洁中文。
只返回本轮明确修改的字段。明确放宽的字段写“不限”。提问、举例和自我介绍不作为找人条件。
技能是完整的当前要求：新增技能时保留已有技能，删除或替换时遵从原话。不要编造。
例如“找上海的产品合伙人”输出 {"city":"上海","role":"产品合伙人"}；
“城市不限”输出 {"city":"不限"}；没有更改输出 {}。"""
    client = OpenAI(base_url=ENDPOINT, api_key=key, timeout=35, max_retries=1)
    messages = [{"role": "system", "content": prompt}, {
        "role": "user", "content": json.dumps({"当前条件": current, "本轮原话": text}, ensure_ascii=False)
    }]
    for _ in range(2):
        response = client.chat.completions.create(
            model=MODEL, messages=messages, response_format={"type": "json_object"},
            extra_body={"thinking": {"type": "disabled"}}, max_tokens=450,
        )
        answer = response.choices[0].message.content
        if answer and answer.strip():
            return Changes.model_validate_json(answer).model_dump(exclude_none=True)
    raise ValueError("DeepSeek 两次返回空结果，本轮没有保存。")


def preferences(db, user):
    rows = db.execute("SELECT field, value FROM preferences WHERE user = ?", (user,))
    return dict(rows)


def open_memory(data, key):
    os.environ["MEM0_DIR"] = str(data / "mem0")
    os.environ["MEM0_TELEMETRY"] = "false"
    os.environ.setdefault("FASTEMBED_CACHE_PATH", str(ROOT / ".models"))
    from mem0 import Memory

    return Memory.from_config({
        "llm": {"provider": "deepseek", "config": {
            "model": MODEL, "api_key": key or "local-index-only", "deepseek_base_url": ENDPOINT,
        }},
        "embedder": {"provider": "fastembed", "config": {"model": EMBEDDER, "embedding_dims": 512}},
        "vector_store": {"provider": "qdrant", "config": {
            "collection_name": "partner_preferences", "path": str(data / "vectors"),
            "embedding_model_dims": 512, "on_disk": True,
        }},
        "history_db_path": str(data / "history.sqlite"),
    })


def sync_index(memory, user, current):
    """从已确认的当前值建立检索记忆。中断后按同一用户和字段补齐。"""
    records = memory.get_all(filters={"user_id": user})["results"]
    by_field = {item["metadata"]["field"]: item for item in records}
    for field, value in current.items():
        text = f"找合伙人的{LABELS[field]}要求：{value}"
        previous = by_field.get(field)
        if previous is None:
            memory.add(text, user_id=user, metadata={"field": field}, infer=False)
        elif previous["memory"] != text:
            memory.update(previous["id"], text=text)


def run(args):
    data = args.data.expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    db = sqlite3.connect(data / "preferences.sqlite")
    db.execute("""CREATE TABLE IF NOT EXISTS preferences (
        user TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(user, field)
    )""")
    try:
        current = preferences(db, args.user)
        if args.command == "show":
            print("；".join(f"{LABELS[k]}：{current[k]}" for k in LABELS if k in current) or "还没有保存找人条件。")
            return
        if args.command == "remember":
            if not key:
                raise ValueError("请在项目 .env 中设置 DEEPSEEK_API_KEY，再提取条件。")
            changes = extract(args.text, current, key)
            for field, value in changes.items():
                print(f"{LABELS[field]}：{current.get(field, '未设置')} → {value}")
            if changes and not args.yes and input("保存上面的条件？[y/N] ").strip().lower() != "y":
                print("本次修改已放弃。")
                return
            with db:
                # 若另一进程在模型提取期间改过同一人的条件，请按新条件重新提取。
                db.execute("BEGIN IMMEDIATE")
                if current != preferences(db, args.user):
                    raise ValueError("条件刚刚发生变化，请重新提交这句话。")
                db.executemany("""INSERT INTO preferences VALUES (?, ?, ?)
                    ON CONFLICT(user, field) DO UPDATE SET value=excluded.value""",
                    [(args.user, k, v) for k, v in changes.items()])
        if not preferences(db, args.user):
            print("还没有保存找人条件。")
            return
        memory = open_memory(data, key)
        try:
            sync_index(memory, args.user, preferences(db, args.user))
            if args.command == "search":
                hits = memory.search(args.text, filters={"user_id": args.user}, top_k=3)["results"]
                for hit in hits:
                    print(hit["memory"])
                if not hits:
                    print("没有找到相关记忆。")
            else:
                print("当前条件已保存，记忆索引已同步。")
        finally:
            memory.vector_store.client.close()
    finally:
        db.close()


def main():
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / ".data")
    parser.add_argument("--user", default="demo")
    actions = parser.add_subparsers(dest="command", required=True)
    remember = actions.add_parser("remember", help="从一句话里提取找人条件")
    remember.add_argument("text")
    remember.add_argument("--yes", action="store_true", help="直接确认模型提取的修改")
    actions.add_parser("show", help="查看已经确认的条件")
    actions.add_parser("search", help="按含义找回相关记忆").add_argument("text")
    args = parser.parse_args()
    args.user = args.user.strip()
    if not args.user or (hasattr(args, "text") and not args.text.strip()):
        parser.error("用户和输入内容不能为空。")
    try:
        run(args)
    except ValidationError:
        print("DeepSeek 返回的条件格式不完整，请重试。本次修改未保存。", file=sys.stderr)
        return 1
    except APIStatusError as exc:
        message = {401: "请检查 .env 中的密钥", 402: "请检查账户余额",
                   429: "请求过于频繁，请稍后重试"}.get(exc.status_code, "请稍后重试")
        print(f"DeepSeek 请求失败（HTTP {exc.status_code}），{message}。本次修改未保存。", file=sys.stderr)
        return 1
    except APIConnectionError:
        print("未能连接 DeepSeek，请检查网络后重试。本次修改未保存。", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"操作未完成：{exc}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("操作已中止。", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"操作未完成（{type(exc).__name__}）。可用 show 查看已保存条件，重试 search 同步索引。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
