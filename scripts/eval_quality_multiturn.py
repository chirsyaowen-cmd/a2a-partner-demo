"""Exercise real owner-answer workflows using frozen fictional multi-turn cases."""
import argparse
import json
import hashlib
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dotenv import dotenv_values
import discovery
import discovery_store
import knowledge
import model_usage
import response_quality


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--cases",type=Path,default=Path(__file__).resolve().parents[1]/"tests/fixtures/quality_multiturn.json")
    args = parser.parse_args()
    if args.env_file:
        key = dotenv_values(args.env_file).get("DEEPSEEK_API_KEY")
        if key:
            os.environ["DEEPSEEK_API_KEY"] = key
    raw = args.cases.read_bytes()
    cases = json.loads(raw)
    report = dict(prompt_version=response_quality.VERSION,dataset_sha256=hashlib.sha256(raw).hexdigest(),cases=[])
    for case in cases:
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            config = SimpleNamespace(data=data,name="虚构项目",public_url="http://127.0.0.1:19991",
                directory_url="",token="",discovery_interval=60,daily_token_budget=200000)
            service = discovery.Discovery(config)
            pid = str(uuid4())
            scope = "project:"+pid
            with knowledge.connection(data,write=True) as db:
                db.execute("INSERT INTO profile VALUES(1,'founder')")
                db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,introduction,status)
                    VALUES(?,?,'虚构测试',1,'[]',1,'虚构的工业项目','confirmed')""",(pid,pid))
            service.configure(scope,dict(enabled=True,published=True,summary="虚构的工业项目",criteria="",fields={}))
            trials,failures = [],[]
            qid = None
            for index,turn in enumerate(case["turns"]):
                if qid is None or turn.get("question"):
                    qid = str(uuid4())
                    with discovery_store.database(data) as db:
                        db.execute("""INSERT INTO discovery_questions(direction,id,scope,peer_id,peer_name,question,
                            topic,target_card,fact_scope,status) VALUES('in',?,?,?,'虚构投资人',?,'核对项目',?,?,'waiting_owner')""",
                            (qid,scope,str(uuid4())+":investor",turn.get("question",case["question"]),service.identity["id"]+":"+pid,scope))
                retry_errors = []
                try:
                    for attempt in range(2):
                        try:
                            result = service.answer(qid,turn["reply"])
                            break
                        except response_quality.ModelUnavailable as exc:
                            retry_errors.append(str(exc))
                            if attempt:
                                raise
                    if result["answer_status"] != turn["status"]:
                        failures.append(f"turn_{index+1}_status")
                    trials.append(dict(reply=turn["reply"],result=result,retry_errors=retry_errors))
                except Exception as exc:
                    failures.append(f"turn_{index+1}_{type(exc).__name__}")
                    trials.append(dict(reply=turn["reply"],error=str(exc),retry_errors=retry_errors))
            with discovery_store.database(data) as db:
                row = db.execute("SELECT * FROM discovery_questions WHERE id=?",(qid,)).fetchone()
                assessment = json.loads(row["assessment"] or "{}")
            answer = assessment.get("answer_quote","")
            if any(text not in answer for text in case["answer_contains"]):
                failures.append("final_answer_missing_information")
            facts = knowledge.facts(data,scope)
            if set(case.get("fields",[])) - {fact["fact_key"] for fact in facts}:
                failures.append("missing_current_facts")
            if any(fact["text"] in case.get("superseded",[]) for fact in facts):
                failures.append("obsolete_fact_still_reusable")
            report["cases"].append(dict(id=case["id"],turns=trials,failures=failures,memories=facts,usage=model_usage.snapshot(data)))
            args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2))
            print(case["id"],"PASS" if not failures else "FAIL "+",".join(failures),flush=True)
    return int(any(case["failures"] for case in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
