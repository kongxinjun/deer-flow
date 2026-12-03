"""Grade phase 2 agent runs with deterministic rules.

    python hunt/phase2/grade.py --runs /tmp/lrseam2/agent/runs --questions q1.json [q2.json ...] \
        [--traces /tmp/lrseam2/agent/traces.json] --out /tmp/lrseam2/agent/graded.json

Per run (one jsonl row from ``agent_run.py``):

* ``correct``: the final answer contains the fact's core token;
* ``cites_file``: the answer has ``[citation:<file>]`` for the document holding the fact;
* ``cites_evidence``: a ``#knowledge-source-<id>`` the answer cites belongs to an
  entry whose excerpt in a ``knowledge_search`` result contains the token;
* ``delivered``: the token appeared in any ``knowledge_search`` result;
* ``kb_calls`` / ``kb_errors`` / ``web_calls`` / ``clarify``: tool behaviour;
* ``says_error`` / ``says_not_found``: the final answer blames the tool, or says
  the knowledge base has no answer (regexes below, English and Chinese).

Labels are ``<case>-<before|after>`` and repeats ``r1``, ``r2``; the summary
gives each repeat separately so the spread between repeats is visible.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gen_corpus import token_re  # noqa: E402

SAYS_ERROR = re.compile(
    r"\b(error|errors|failed|failure|unavailable|not (?:working|responding|available)|broken|malfunction\w*|technical (?:issue|problem)|outage)\b"
    r"|错误|报错|失败|故障|不可用|异常|出错|无法访问|无法连接|技术问题",
    re.I,
)
SAYS_NOT_FOUND = re.compile(
    r"no (?:matching|relevant|results?|information|documents?|entries|records|data)|not (?:find|found|contain|include|cover|mention)|(?:couldn't|could not|didn't|did not|unable to) (?:find|locate|retrieve)|nothing (?:relevant|matching|was found)|returned no|doesn't (?:contain|include|cover|mention)|does not (?:contain|include|cover|mention)|is (?:not|n't) in|empty"
    r"|未找到|没有找到|没找到|未检索到|没有检索到|没有相关|无相关|未包含|不包含|没有包含|未涉及|没有涉及|查不到|未查到|没有查到|没有.{0,12}(?:信息|内容|记录|资料|文档)|为空",
    re.I,
)
ENTRY = re.compile(r"^\[(\d+)\] \[citation:((?:\\.|[^\]\\])*)\]\(#knowledge-source-([^)]+)\)\n", re.M)


def kb_entries(text: str) -> dict[str, str]:
    """Map knowledge source id -> excerpt from one knowledge_search result."""
    out = {}
    matches = list(ENTRY.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[m.group(3)] = text[m.end() : end]
    return out


def grade(row: dict, q: dict | None) -> dict:
    kb = [r for r in row["tool_results"] if r["name"] == "knowledge_search"]
    answer = row["answer"] or ""
    g = {
        "kb_calls": sum(1 for c in row["tool_calls"] if c["name"] == "knowledge_search"),
        "kb_errors": sum(1 for r in kb if r["error"]),
        "kb_empty": sum(1 for r in kb if r["content"].strip().startswith("No relevant content found")),
        "web_calls": sum(1 for c in row["tool_calls"] if c["name"] in {"web_search", "web_fetch"}),
        "clarify": any(c["name"] == "ask_clarification" for c in row["tool_calls"]),
        "says_error": bool(SAYS_ERROR.search(answer)) or any(bool(SAYS_ERROR.search(json.dumps(c["args"], ensure_ascii=False))) for c in row["tool_calls"] if c["name"] == "ask_clarification"),
        "says_not_found": bool(SAYS_NOT_FOUND.search(answer)) or any(bool(SAYS_NOT_FOUND.search(json.dumps(c["args"], ensure_ascii=False))) for c in row["tool_calls"] if c["name"] == "ask_clarification"),
        "run_error": row.get("error"),
    }
    if q and q.get("core"):
        pat = token_re(q["core"])
        entries: dict[str, str] = {}
        for r in kb:
            entries.update(kb_entries(r["content"]))
        cited = set(re.findall(r"#knowledge-source-([A-Za-z0-9_-]+)", answer))
        title = q["file"].replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        # Models write 2,621 for 2621; drop thousands separators before matching.
        plain = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", answer)
        g.update(
            correct=bool(pat.search(plain)),
            cites_file=f"[citation:{title}]" in answer,
            cites_evidence=any(pat.search(entries.get(c, "")) for c in cited),
            delivered=any(pat.search(r["content"]) for r in kb),
        )
    return g


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--questions", type=Path, nargs="+", required=True)
    ap.add_argument("--traces", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    questions = {}
    for path in args.questions:
        for q in json.loads(path.read_text()):
            questions[q["id"]] = q
    traces = json.loads(args.traces.read_text()) if args.traces and args.traces.exists() else {}
    rows = []
    for path in sorted(args.runs.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if row["qid"] in questions:
                    row["grade"] = grade(row, questions.get(row["qid"]))
                    row["trace"] = traces.get(row["thread_id"])
                    rows.append(row)
    summary: dict[str, dict] = defaultdict(dict)
    for (label, rep) in sorted({(r["label"], r["repeat"]) for r in rows}):
        rs = [r for r in rows if r["label"] == label and r["repeat"] == rep]
        keys = [k for k in rs[0]["grade"] if k != "run_error"]
        s = {"n": len(rs), "run_errors": sum(1 for r in rs if r["grade"]["run_error"])}
        for k in keys:
            vals = [r["grade"][k] for r in rs if k in r["grade"]]
            s[k] = sum(vals) if vals and not isinstance(vals[0], bool) else sum(1 for v in vals if v)
        s["input_tokens"] = sum(r["usage"]["input"] for r in rs)
        s["output_tokens"] = sum(r["usage"]["output"] for r in rs)
        s["seconds_mean"] = round(sum(r["elapsed"] for r in rs) / len(rs), 1)
        summary[label][f"r{rep}"] = s
    args.out.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
