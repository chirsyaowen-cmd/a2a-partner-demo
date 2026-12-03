"""Run the real model against annotated, fictional Chinese conversations."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import dotenv_values
import knowledge
import model_usage
import response_quality


def grade(case, result):
    try:
        response_quality.validate(result,case["reply"],question=case["question"])
    except (ValueError,TypeError):
        return ["invalid_evidence"]
    failures = [key for key in ("coverage", "intent") if result[key] != case[key]]
    if "clarity" in case and result["clarity"] != case["clarity"]:
        failures.append("clarity")
    keys = {fact.get("fact_key") for fact in result["facts"]}
    if set(case.get("expected_fields",[])) - keys:
        failures.append("missing_fact_fields")
    if set(case.get("forbidden_fields",[])) & keys:
        failures.append("unsupported_fact_fields")
    if "fact_count" in case and len(result["facts"]) != case["fact_count"]:
        failures.append("fact_count")
    if "status" in case and response_quality.answer_status(result) != case["status"]:
        failures.append("status")
    if result["intent"] in ("deferred", "declined") and result["followup"]:
        failures.append("repeated_pressure")
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--case", action="append", default=[])
    args = parser.parse_args()
    if args.env_file:
        key = dotenv_values(args.env_file).get("DEEPSEEK_API_KEY")
        if key:
            os.environ["DEEPSEEK_API_KEY"] = key
    if not os.getenv("DEEPSEEK_API_KEY"):
        parser.error("请配置 DEEPSEEK_API_KEY。")
    cases = json.loads((Path(__file__).resolve().parents[1]/"tests/fixtures/response_quality.json").read_text())
    if args.case:
        if set(args.case) - {case["id"] for case in cases}:
            parser.error("存在未知的测试案例。")
        cases = [case for case in cases if case["id"] in args.case]
    report = {"prompt_version": response_quality.VERSION, "trials": [], "usage": []}
    for repeat in range(args.repeats):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            knowledge.initialize(data)
            for case in cases:
                error = None
                try:
                    scope = "invitation:"+str(uuid4())
                    result = response_quality.inspect(data,scope,case["question"],case["reply"],daily_budget=200000)
                    failures = grade(case,result)
                    with knowledge.connection(data,write=True) as db:
                        knowledge.store_reviewed(db,scope,case["id"],case["question"],case["reply"],result)
                    stored = knowledge.facts(data,scope)
                    if any(f["text"] not in case["reply"] for f in stored):
                        failures.append("unsupported_memory")
                    if case.get("fact_count") == 0 and stored:
                        failures.append("irrelevant_memory")
                except Exception as exc:
                    result, failures = {}, [type(exc).__name__]
                    error = str(exc)
                report["trials"].append(dict(id=case["id"],repeat=repeat+1,result=result,failures=failures,error=error))
                print(case["id"], "PASS" if not failures else "FAIL " + ",".join(failures), flush=True)
                args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2))
            report["usage"].append(model_usage.snapshot(data,daily_budget=200000))
    report["passed"] = sum(not row["failures"] for row in report["trials"])
    report["total"] = len(report["trials"])
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2))
    print(f"{report['passed']}/{report['total']} passed")
    return int(report["passed"] != report["total"])


if __name__ == "__main__":
    raise SystemExit(main())
