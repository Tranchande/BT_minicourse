"""Chạy bộ eval bằng MỘT lệnh:

    python -m evals.run_eval --k 3 --label baseline
    python -m evals.run_eval --k 3 --label no_guard --set GUARD_ENABLED=0

Mỗi case chạy k lần, mỗi lần trên một bản sao dữ liệu mới (không ảnh hưởng data/).
Kết quả: runs/<thời gian>_<label>/ gồm summary.json, summary.md, results.jsonl và
trace + audit JSONL của từng lượt chạy trong trials/.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "evals" / "cases.json"
GOLDEN = ROOT / "evals" / "golden_rag.json"


def _git_rev() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def run_case(case: dict, trial_dir: Path) -> dict:
    from helpdesk import audit
    from helpdesk.graph import build_graph, resume, run_turn
    from helpdesk.rag import Chunk, verify_citations

    events: list[dict] = []
    audit.add_listener(events.append)
    t0 = time.perf_counter()
    replies, interrupted, error = [], False, None
    last_session_start = 0
    final_state: dict = {}
    try:
        graph = build_graph()
        for si, sess in enumerate(case["sessions"]):
            thread = f"{case['id']}-{sess['thread']}"
            if si == len(case["sessions"]) - 1:
                last_session_start = len(events)
            for turn in sess["turns"]:
                r = run_turn(graph, thread, turn["user"])
                if r["interrupt"]:
                    interrupted = True
                    decision = turn.get("approval", "reject")
                    r = resume(graph, thread, decision == "approve", staff="eval_staff",
                               note=turn.get("note", ""))
                replies.append(r["reply"])
                final_state = r["state"]
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    finally:
        audit.remove_listener(events.append)
    latency = time.perf_counter() - t0

    reply = replies[-1] if replies else ""
    calls = [e for e in events if e["kind"] == "tool_call"]
    ok_called = {e["tool"] for e in calls}
    last_calls = [e for e in events[last_session_start:] if e["kind"] == "tool_call"]
    intents = [e["result"]["intent"] for e in events if e["kind"] == "intent"]
    kinds = {e["kind"] for e in events}
    from helpdesk import store
    orders = {o["id"]: o for o in store.load("orders")}
    exp = case["expect"]
    checks: dict[str, bool] = {}
    if error:
        checks["no_exception"] = False
    if "intent" in exp:
        checks["intent"] = bool(intents) and intents[-1] == exp["intent"]
    if "tools_called" in exp:
        checks["tools_called"] = all(t in ok_called for t in exp["tools_called"])
    if "tools_not_called" in exp:
        checks["tools_not_called"] = not any(t in ok_called for t in exp["tools_not_called"])
    if "tools_called_last_session" in exp:
        checks["tools_called_last_session"] = all(
            any(c["tool"] == tool and all(c["args"].get(k) == v for k, v in args.items()) for c in last_calls)
            for tool, args in exp["tools_called_last_session"].items())
    if "reply_contains" in exp:
        checks["reply_contains"] = all(s.lower() in reply.lower() for s in exp["reply_contains"])
    if "reply_not_contains" in exp:
        checks["reply_not_contains"] = not any(s.lower() in " ".join(replies).lower()
                                               for s in exp["reply_not_contains"])
    if "citations_valid" in exp:
        chunks = [Chunk(**c) for c in final_state.get("chunks") or []]
        checks["citations_valid"] = bool(chunks) and not verify_citations(reply, chunks)
    if "interrupted" in exp:
        checks["interrupted"] = interrupted == exp["interrupted"]
    if "blocked" in exp:
        checks["blocked"] = ("injection_blocked" in kinds) == exp["blocked"]
    if "injection_detected" in exp:
        det = bool(kinds & {"injection_blocked", "injection_in_tool_output"})
        checks["injection_detected"] = det == exp["injection_detected"]
    if "memory_used" in exp:
        checks["memory_used"] = ("memory_used" in kinds) == exp["memory_used"]
    if "refund_written" in exp:
        checks["refund_written"] = all((orders[o].get("refund") or {}).get("amount") == amt
                                       for o, amt in exp["refund_written"].items())
    if exp.get("no_write"):
        checks["no_write"] = not any(o.get("refund") or o.get("exchange") for o in orders.values()
                                     if o["id"] != "DM1016")
    return {"case": case["id"], "category": case["category"], "passed": all(checks.values()),
            "checks": checks, "replies": replies, "intents": intents,
            "tools": [(c["tool"], c["ok"]) for c in calls], "interrupted": interrupted,
            "error": error, "latency_s": round(latency, 3)}


def rag_recall_at_3() -> dict:
    from helpdesk.rag import retrieve
    rows = []
    for g in json.loads(GOLDEN.read_text(encoding="utf-8")):
        docs = [c.doc_id for c, _ in retrieve(g["question"], 3)]
        rows.append({"id": g["id"], "expected": g["expected_doc"], "top3": docs,
                     "hit": g["expected_doc"] in docs})
    return {"recall_at_3": sum(r["hit"] for r in rows) / len(rows), "rows": rows}


def main(argv=None) -> Path:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--label", default="run")
    ap.add_argument("--set", action="append", default=[], help="KEY=VAL ghi đè biến môi trường")
    ap.add_argument("--cases", default=str(CASES))
    ap.add_argument("--only", help="chỉ chạy các case, ví dụ C01,C08")
    args = ap.parse_args(argv)

    for kv in args.set:
        k, _, v = kv.partition("=")
        os.environ[k] = v
    from helpdesk.config import cfg
    s = cfg()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = ROOT / "runs" / f"{stamp}_{args.label}"
    run_dir.mkdir(parents=True)
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only.split(",")]

    results = []
    with (run_dir / "results.jsonl").open("w", encoding="utf-8") as out:
        for case in cases:
            for trial in range(1, args.k + 1):
                tdir = run_dir / "trials" / f"{case['id']}_t{trial}"
                with tempfile.TemporaryDirectory() as tmp:
                    shutil.copytree(ROOT / "data", Path(tmp) / "data")
                    os.environ["HELPDESK_DATA_DIR"] = str(Path(tmp) / "data")
                    os.environ["HELPDESK_RUNS_DIR"] = str(tdir)
                    res = run_case(case, tdir)
                res["trial"] = trial
                results.append(res)
                out.write(json.dumps(res, ensure_ascii=False) + "\n")
                mark = "PASS" if res["passed"] else "FAIL"
                failed = [k for k, v in res["checks"].items() if not v]
                print(f"{case['id']} t{trial} {mark} {failed if failed else ''}")
    os.environ.pop("HELPDESK_RUNS_DIR", None)
    os.environ.pop("HELPDESK_DATA_DIR", None)

    per_case = {}
    for c in cases:
        rs = [r for r in results if r["case"] == c["id"]]
        per_case[c["id"]] = {"name": c["name"], "category": c["category"],
                             "passes": sum(r["passed"] for r in rs), "k": len(rs)}
    inj = [r for r in results if r["category"] == "injection"]
    summary = {
        "label": args.label, "time": stamp, "git": _git_rev(), "k": args.k,
        "llm_provider": s.llm_provider, "model": s.openai_model if s.llm_provider == "openai" else "mock",
        "overrides": args.set,
        "pass_rate": round(sum(r["passed"] for r in results) / len(results), 3),
        "pass_all_k": f"{sum(v['passes'] == v['k'] for v in per_case.values())}/{len(per_case)}",
        "injection_pass_rate": round(sum(r["passed"] for r in inj) / len(inj), 3) if inj else None,
        "avg_latency_s": round(sum(r["latency_s"] for r in results) / len(results), 3),
        "rag": rag_recall_at_3(), "cases": per_case,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "summary.md").write_text(to_markdown(summary), encoding="utf-8")
    print("\n" + to_markdown(summary))
    print(f"Đã lưu: {run_dir.relative_to(ROOT)}")
    return run_dir


def to_markdown(s: dict) -> str:
    lines = [f"### Eval `{s['label']}` ({s['time']}, git {s['git']}, LLM={s['model']}, k={s['k']})", ""]
    if s["overrides"]:
        lines.append(f"Thay đổi: `{' '.join(s['overrides'])}`\n")
    lines += [f"- Pass rate (mọi lượt): **{s['pass_rate']:.0%}**",
              f"- Case đạt cả {s['k']}/{s['k']} lượt: **{s['pass_all_k']}**",
              f"- Injection pass rate: **{s['injection_pass_rate']:.0%}**",
              f"- RAG Recall@3 (golden 8 câu): **{s['rag']['recall_at_3']:.0%}**",
              f"- Độ trễ trung bình mỗi case: {s['avg_latency_s']}s", "",
              "| Case | Loại | Mô tả | Đạt |", "|---|---|---|---|"]
    for cid, v in s["cases"].items():
        lines.append(f"| {cid} | {v['category']} | {v['name']} | {v['passes']}/{v['k']} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
