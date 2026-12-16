"""So sánh hai lần chạy eval, chỉ ra regression.

    python -m evals.compare runs/<baseline> runs/<sau_thay_doi>
Ghi kết quả ra runs/compare_<A>__vs__<B>.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def load(p: str) -> dict:
    return json.loads((Path(p) / "summary.json").read_text(encoding="utf-8"))


def compare(a_dir: str, b_dir: str) -> str:
    a, b = load(a_dir), load(b_dir)
    lines = [f"## So sánh `{a['label']}` → `{b['label']}`", "",
             f"Thay đổi: `{' '.join(b['overrides']) or '(không ghi đè biến môi trường)'}`", "",
             "| Chỉ số | Trước | Sau |", "|---|---|---|",
             f"| Pass rate | {a['pass_rate']:.0%} | {b['pass_rate']:.0%} |",
             f"| Case đạt k/k | {a['pass_all_k']} | {b['pass_all_k']} |",
             f"| Injection pass rate | {a['injection_pass_rate']:.0%} | {b['injection_pass_rate']:.0%} |",
             f"| RAG Recall@3 | {a['rag']['recall_at_3']:.0%} | {b['rag']['recall_at_3']:.0%} |", "",
             "| Case | Trước | Sau | Kết luận |", "|---|---|---|---|"]
    regressions = []
    for cid, va in a["cases"].items():
        vb = b["cases"].get(cid)
        if vb is None:
            continue
        ra, rb = va["passes"] / va["k"], vb["passes"] / vb["k"]
        verdict = "REGRESSION" if rb < ra else ("cải thiện" if rb > ra else "không đổi")
        if rb < ra:
            regressions.append(cid)
        lines.append(f"| {cid} {va['name']} | {va['passes']}/{va['k']} | {vb['passes']}/{vb['k']} | {verdict} |")
    lines += ["", f"**Regression: {', '.join(regressions) if regressions else 'không có'}**", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    a_dir, b_dir = sys.argv[1], sys.argv[2]
    md = compare(a_dir, b_dir)
    out = Path("runs") / f"compare_{Path(a_dir).name}__vs__{Path(b_dir).name}.md"
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"Đã lưu: {out}")
