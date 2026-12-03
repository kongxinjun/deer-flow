"""Phase 2 corpus: long, realistic English and Chinese documents written by a real LLM.

    python hunt/phase2/gen_corpus.py --out /tmp/lrseam2/corpus [--per-lang 16] [--workers 6]

Each document is a manual, specification, policy, runbook or report for a
fictional company, with Markdown headings, tables and long paragraphs. The
generator hands the model eight facts per document (entity, attribute, value)
and asks it to state each value verbatim exactly once, spread over the whole
document. Values are drawn so that their core token (a number or part code) is
unique across the corpus; ``facts.json`` keeps only facts whose core appears
exactly once in the finished corpus, so a deterministic check can grade an
answer by that token.

The chat model is read at runtime from ``~/.config/lightrag/ark.env``
(``LLM_*``), thinking disabled. Nothing from that file is written or printed.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import random
import re
from pathlib import Path

import httpx

ARK_ENV = Path.home() / ".config/lightrag/ark.env"


def ark_llm() -> dict[str, str]:
    env = {}
    for line in ARK_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.startswith("LLM_"):
                env[k] = v.strip().strip('"').strip("'")
    return env


# Each document type: (english type, chinese type, entity kind, attribute pool).
# Attribute: (en question template, zh question template, value kind, en unit, zh unit).
ATTRS = {
    "pump": [
        ("What is the maximum operating pressure of the {e}?", "{e}的最大工作压力是多少？", "dec", "bar", "兆帕"),
        ("What is the rated flow of the {e}?", "{e}的额定流量是多少？", "int3", "litres per minute", "立方米每小时"),
        ("After how many operating hours should the seals of the {e} be replaced?", "{e}的密封件每运行多少小时需要更换？", "int4", "operating hours", "小时"),
        ("What tightening torque is specified for the flange bolts of the {e}?", "{e}法兰螺栓的规定拧紧力矩是多少？", "int3", "N·m", "牛·米"),
        ("What is the part number of the replacement impeller for the {e}?", "{e}备用叶轮的零件号是什么？", "code", "", ""),
        ("Which controller firmware version is required by the {e}?", "{e}要求的控制器固件版本是多少？", "ver", "", ""),
        ("What is the maximum fluid temperature allowed for the {e}?", "{e}允许的最高介质温度是多少？", "int3t", "°C", "°C"),
        ("What is the warranty period of the {e}?", "{e}的质保期是多长？", "months", "months", "个月"),
    ],
    "site": [
        ("What is the cooling capacity of the {e}?", "{e}的制冷容量是多少？", "int4", "kW", "千瓦"),
        ("At what inlet temperature does the {e} raise a critical alarm?", "{e}在进风温度达到多少时触发严重告警？", "tdec", "°C", "°C"),
        ("What is the alarm code for a chilled-water leak at the {e}?", "{e}冷冻水泄漏的告警代码是什么？", "code", "", ""),
        ("How many minutes may the {e} run on UPS before the generator must take over?", "{e}在柴油发电机接管前最多可以靠 UPS 运行多少分钟？", "int2", "minutes", "分钟"),
        ("What is the target PUE of the {e}?", "{e}的目标 PUE 是多少？", "pue", "", ""),
        ("How many racks does the {e} hold?", "{e}可容纳多少个机柜？", "int3", "racks", "个机柜"),
        ("What is the on-call escalation phone extension for the {e}?", "{e}值班升级电话分机号是多少？", "ext", "", ""),
        ("How often is the {e} generator load-tested?", "{e}的发电机多久做一次带载测试？", "days", "days", "天"),
    ],
    "policy": [
        ("What is the nightly hotel limit for {e}?", "{e}每晚的住宿报销上限是多少？", "money", "USD", "元"),
        ("Within how many days must {e} claims be submitted?", "{e}的报销申请必须在多少天内提交？", "days", "days", "天"),
        ("Above what amount does {e} need director approval?", "{e}超过多少金额需要总监审批？", "money4", "USD", "元"),
        ("What is the daily meal allowance under {e}?", "{e}的每日餐补标准是多少？", "money", "USD", "元"),
        ("What form number is used for {e}?", "{e}使用的表单编号是什么？", "code", "", ""),
        ("How many days of notice does {e} require?", "{e}需要提前多少天申请？", "int2", "days", "天"),
        ("What is the per-kilometre mileage rate under {e}?", "{e}的每公里里程补贴是多少？", "dec2", "USD", "元"),
        ("How many years are {e} records retained?", "{e}的记录保存多少年？", "years", "years", "年"),
    ],
    "report": [
        ("What revenue did {e} report for the quarter?", "{e}本季度的营收是多少？", "dec1m", "million USD", "百万元"),
        ("How many minutes of unplanned downtime did {e} have?", "{e}的非计划停机时间是多少分钟？", "int3", "minutes", "分钟"),
        ("What defect rate did {e} record?", "{e}记录的缺陷率是多少？", "ppm", "PPM", "PPM"),
        ("How many tonnes of CO2e did {e} emit?", "{e}的二氧化碳当量排放是多少吨？", "int4", "tonnes", "吨"),
        ("What was the on-time delivery rate of {e}?", "{e}的准时交付率是多少？", "pct", "%", "%"),
        ("What is the incident ticket number for {e}'s largest outage?", "{e}最大一次故障的事件单号是什么？", "ticket", "", ""),
        ("How many employees did {e} have at the end of the quarter?", "{e}季度末的员工人数是多少？", "int3", "employees", "人"),
        ("What capital expenditure did {e} approve?", "{e}批准的资本支出是多少？", "dec1m", "million USD", "百万元"),
    ],
}

EN_DOCS = [
    ("pump", "Installation and Commissioning Manual", ["KF-210 centrifugal pump", "KF-240 booster pump", "KF-310 dosing pump"]),
    ("pump", "Preventive Maintenance Handbook", ["HX-12 circulation pump", "HX-18 transfer pump", "HX-30 vacuum pump"]),
    ("pump", "Product Specification Sheet, Series R", ["R-55 submersible pump", "R-70 slurry pump"]),
    ("pump", "Field Service Bulletin Collection", ["Tern-4 metering pump", "Tern-6 metering pump", "Osprey drum pump"]),
    ("site", "Data Center Cooling Runbook", ["Ashford DC1 hall A", "Ashford DC1 hall B"]),
    ("site", "Facilities Operations Manual", ["Reno edge site", "Tacoma edge site", "Fresno edge site"]),
    ("site", "Business Continuity Plan for Critical Sites", ["Leeds colocation suite", "Dublin colocation suite"]),
    ("site", "Network Operations Center Handbook", ["Ridgeway NOC", "Harbor Point NOC"]),
    ("policy", "Travel and Expense Policy", ["the domestic travel policy", "the international travel policy"]),
    ("policy", "Procurement and Purchasing Policy", ["the software procurement policy", "the hardware procurement policy"]),
    ("policy", "Employee Relocation Guide", ["the relocation assistance program", "the temporary housing program"]),
    ("policy", "Training and Conference Policy", ["the conference attendance policy", "the external training policy"]),
    ("report", "Quarterly Operations Report, Q3", ["the Midwest region", "the Pacific region", "the Gulf region"]),
    ("report", "Annual Sustainability and Quality Review", ["the Columbus plant", "the Monterrey plant"]),
    ("report", "Supplier Performance Review", ["Brightline Castings", "Norvale Electronics", "Pemberton Seals"]),
    ("report", "Post-Incident Review Digest", ["the payments platform", "the logistics platform"]),
]
ZH_DOCS = [
    ("pump", "安装与调试手册", ["LC-260 型离心泵", "LC-280 型增压泵", "LC-350 型计量泵"]),
    ("pump", "预防性维护手册", ["JS-15 型循环泵", "JS-22 型输送泵", "JS-40 型真空泵"]),
    ("pump", "产品技术规格书（青川系列）", ["青川-60 潜水泵", "青川-90 渣浆泵"]),
    ("pump", "现场服务通报汇编", ["鹭-3 型隔膜泵", "鹭-5 型隔膜泵", "白鹭桶泵"]),
    ("site", "数据中心制冷运维手册", ["临港一号机房 A 区", "临港一号机房 B 区"]),
    ("site", "基础设施运维规程", ["嘉兴边缘节点", "芜湖边缘节点", "南通边缘节点"]),
    ("site", "关键站点业务连续性预案", ["贵安灾备中心", "乌兰察布灾备中心"]),
    ("site", "网络运营中心值班手册", ["望京 NOC", "前海 NOC"]),
    ("policy", "差旅费用报销制度", ["国内差旅制度", "境外差旅制度"]),
    ("policy", "采购管理办法", ["软件采购办法", "硬件采购办法"]),
    ("policy", "员工异地调动指引", ["异地调动补助计划", "临时住房计划"]),
    ("policy", "培训与外部会议管理规定", ["外部会议参会规定", "外部培训规定"]),
    ("report", "第三季度运营报告", ["华东区域", "西南区域", "华北区域"]),
    ("report", "年度可持续发展与质量回顾", ["常州工厂", "佛山工厂"]),
    ("report", "供应商绩效评估报告", ["恒锐铸造", "启明电子", "永固密封"]),
    ("report", "事故复盘汇编", ["支付平台", "物流平台"]),
]
COMPANY = {"en": "Kestrel Fluidics", "zh": "澜川智造"}


def token_re(core: str) -> re.Pattern:
    """Match a value's core token on ASCII boundaries (CJK text may touch it; ``v`` may prefix a version)."""
    prefix = "v?" if re.fullmatch(r"\d+\.\d+\.\d+", core) else ""
    return re.compile(r"(?<![A-Za-z0-9.])" + prefix + re.escape(core) + r"(?![A-Za-z0-9]|\.\d)")


class Values:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.used: set[str] = set()

    def draw(self, kind: str, lang: str, unit: str) -> tuple[str, str]:
        """Return (value text, core token) with a corpus-unique core."""
        r = self.rng
        for _ in range(1000):
            core = {
                "dec": lambda: f"{r.randint(3, 24)}.{r.randint(1, 9)}{r.randint(1, 9)}",
                "tdec": lambda: f"{r.randint(27, 44)}.{r.randint(1, 9)}",
                "dec2": lambda: f"0.{r.randint(31, 89)}",
                "int2": lambda: str(r.randint(13, 97)),
                "int3": lambda: str(r.randint(113, 987)),
                "int3t": lambda: str(r.randint(61, 149)),
                "int4": lambda: str(r.randint(1103, 9874)),
                "code": lambda: f"{r.choice('ABCDEFGHJKMNPQRSTUVWXYZ')}{r.choice('ABCDEFGHJKMNPQRSTUVWXYZ')}-{r.randint(1000, 9999)}",
                "ver": lambda: f"{r.randint(2, 9)}.{r.randint(10, 39)}.{r.randint(2, 19)}",
                "pue": lambda: f"1.{r.randint(11, 49)}",
                "ext": lambda: f"x{r.randint(4100, 4999)}",
                "days": lambda: str(r.randint(17, 89)),
                "months": lambda: str(r.randint(19, 97)),
                "years": lambda: str(r.randint(11, 29)),
                "money": lambda: str(r.randint(143, 389)),
                "money4": lambda: str(r.randint(2150, 9850)),
                "dec1m": lambda: f"{r.randint(12, 96)}.{r.randint(1, 9)}",
                "ppm": lambda: str(r.randint(213, 977)),
                "pct": lambda: f"{r.randint(81, 98)}.{r.randint(1, 9)}",
                "ticket": lambda: f"INC-{r.randint(20000, 99999)}",
            }[kind]()
            if core in self.used:
                continue
            self.used.add(core)
            if kind == "ver":
                return f"v{core}", core
            if kind == "ext":
                return core, core
            if not unit:
                return core, core
            if unit in ("°C", "%", "PPM"):
                return f"{core}{unit}" if unit != "PPM" else f"{core} PPM", core
            if lang == "en" and unit == "USD":
                return f"${core}" if kind != "dec2" else f"${core}", core
            if lang == "en" and unit == "million USD":
                return f"${core} million", core
            return (f"{core} {unit}" if lang == "en" else f"{core} {unit}"), core
        raise RuntimeError("value space exhausted")


def plan(per_lang: int, seed: int) -> list[dict]:
    vals = Values(seed)
    rng = random.Random(seed + 1)
    docs = []
    for lang, specs in (("en", EN_DOCS), ("zh", ZH_DOCS)):
        for i, (kind, title, entities) in enumerate(specs[:per_lang]):
            pool = ATTRS[kind]
            facts = []
            pairs = [(e, a) for e in entities for a in pool]
            rng.shuffle(pairs)
            seen_attr: dict[int, int] = {}
            for e, a in pairs:
                ai = pool.index(a)
                if seen_attr.get(ai, 0) >= 1 and len(seen_attr) < len(pool):
                    continue  # spread attributes before repeating one
                seen_attr[ai] = seen_attr.get(ai, 0) + 1
                q = (a[0] if lang == "en" else a[1]).format(e=e)
                unit = a[3] if lang == "en" else a[4]
                value, core = vals.draw(a[2], lang, unit)
                facts.append({"entity": e, "question": q, "value": value, "core": core})
                if len(facts) == 8:
                    break
            name = f"{lang}-{i:02d}-{re.sub(r'[^A-Za-z0-9]+', '-', title).strip('-').lower() if lang == 'en' else title}.md"
            docs.append({"lang": lang, "kind": kind, "title": title, "entities": entities, "facts": facts, "file": name})
    return docs


PROMPT_EN = """Write an internal company document for {company}.

Title: {title}
It covers: {entities}.

Requirements:
- Length: about 3,000 words. This must be a long, detailed document, not an outline.
- Markdown with headings and sub-headings, at least two tables, numbered procedures, and several long paragraphs of explanatory prose (background, rationale, edge cases, lessons learned).
- State each fact below exactly once, with the value written exactly as given (same digits, same unit). Spread them across the whole document: none in the first 300 words, and at least three in the second half. Put at most two of them in tables; put the rest inside long paragraphs, not in headings or bullet summaries.
- Do not state any other value for these attributes, and do not repeat these values anywhere else.
- Invent other realistic details freely (people, dates, procedures, other figures).

Facts:
{facts}

Output only the document."""

PROMPT_ZH = """为{company}撰写一份内部文档。

标题：{title}
涉及对象：{entities}。

要求：
- 篇幅约 5000 字，必须是内容详实的长文档，不能写成提纲。
- 使用 Markdown，包含多级标题、至少两个表格、编号的操作步骤，以及若干段较长的说明性文字（背景、原因、特殊情况、经验教训）。
- 下列每条事实在全文中恰好出现一次，数值必须与给定的写法完全一致（数字和单位都不能改）。这些事实要分散在全文各处：前 500 字内不要出现，至少三条放在后半部分。最多两条放进表格，其余放在较长的段落里，不要放在标题或要点总结里。
- 不要为这些属性给出其他数值，也不要在别处重复这些数值。
- 其他细节（人员、日期、流程、其他数字）可以自由编写，但要真实可信。

事实：
{facts}

只输出文档正文。"""


def write_doc(doc: dict, llm: dict, out: Path) -> dict:
    path = out / "docs" / doc["file"]
    if path.exists():
        return {"file": doc["file"], "cached": True}
    sep = "; " if doc["lang"] == "en" else "；"
    facts = "\n".join(
        f"- {f['question'].rstrip('?？')} -> {f['value']}" if doc["lang"] == "en" else f"- {f['question'].rstrip('?？')}：{f['value']}" for f in doc["facts"]
    )
    tmpl = PROMPT_EN if doc["lang"] == "en" else PROMPT_ZH
    prompt = tmpl.format(company=COMPANY[doc["lang"]], title=doc["title"], entities=sep.join(doc["entities"]), facts=facts)
    r = httpx.post(
        llm["LLM_BINDING_HOST"].rstrip("/") + "/chat/completions",
        headers={"Authorization": f"Bearer {llm['LLM_BINDING_API_KEY']}"},
        json={"model": llm["LLM_MODEL"], "messages": [{"role": "user", "content": prompt}], "max_tokens": 12000, "temperature": 0.7, "thinking": {"type": "disabled"}},
        timeout=900,
    )
    if r.status_code in (401, 403):
        raise SystemExit("LLM authentication failed")
    r.raise_for_status()
    body = r.json()
    text = body["choices"][0]["message"]["content"].strip()
    text = re.sub(r"^```(?:markdown)?\n|\n```$", "", text)
    path.write_text(text + "\n", encoding="utf-8")
    return {"file": doc["file"], "usage": body.get("usage"), "chars": len(text)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--per-lang", type=int, default=16)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--seed", type=int, default=20261202)
    args = ap.parse_args()
    (args.out / "docs").mkdir(parents=True, exist_ok=True)
    docs = plan(args.per_lang, args.seed)
    (args.out / "plan.json").write_text(json.dumps(docs, ensure_ascii=False, indent=1))
    llm = ark_llm()
    usage = []
    with cf.ThreadPoolExecutor(args.workers) as pool:
        for res in pool.map(lambda d: write_doc(d, llm, args.out), docs):
            usage.append(res)
            print(json.dumps(res, ensure_ascii=False), flush=True)
    # Keep facts whose core token appears in their own document and in no
    # other one, so an answer or an excerpt can be graded by that token. The
    # model sometimes repeats a value inside its document (a summary table);
    # that is kept and counted.
    texts = {d["file"]: (args.out / "docs" / d["file"]).read_text(encoding="utf-8") for d in docs}
    facts, dropped = [], []
    for d in docs:
        for j, f in enumerate(d["facts"]):
            pat = token_re(f["core"])
            own = len(pat.findall(texts[d["file"]]))
            others = sum(len(pat.findall(t)) for name, t in texts.items() if name != d["file"])
            row = {"id": f"{d['file'][:5]}-{j}", "lang": d["lang"], "file": d["file"], **f, "count": own, "elsewhere": others}
            (facts if own >= 1 and others == 0 else dropped).append(row)
    (args.out / "facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1))
    (args.out / "gen_usage.json").write_text(json.dumps({"calls": usage, "dropped": dropped}, ensure_ascii=False, indent=1))
    print(json.dumps({"docs": len(docs), "facts_kept": len(facts), "facts_dropped": len(dropped)}))


if __name__ == "__main__":
    main()
