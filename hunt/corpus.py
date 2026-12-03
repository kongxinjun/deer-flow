"""Deterministic needle corpus for the P1 evidence-loss measurement.

    python hunt/corpus.py --out /tmp/lrseam/corpus [--topics 24] [--seed 1]

Writes ``docs/*.md``, ``questions.json`` and ``vocab.json`` (the entity names
the fake LLM extracts). Every question has exactly one needle sentence that
contains a unique answer token, placed at a seeded position inside a long
document, so "was the correct evidence delivered" is a substring check on the
answer token. Each topic also gets two distractor notes that discuss the same
entity and attribute without the answer, one near-duplicate draft of the
needle paragraph with the value withheld, and the corpus has a few long
hub documents that mention many entities.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

PREFIXES = "Kestrel Marlin Osprey Quarry Juniper Tamarack Halcyon Borealis Cobalt Saffron Vesper Larkspur Meridian Obsidian Pelican Rowan Sable Tundra Umber Wren Yarrow Zephyr Alder Briar".split()
SUFFIXES = "Array Reactor Bridge Ledger Engine Relay Beacon Furnace Turbine Gateway Vault Lattice".split()
PEOPLE = "Ilse Varga|Tomas Okafor|Mei Lindqvist|Rafael Duarte|Anika Brandt|Joon Park|Leila Haddad|Oren Castell|Priya Raman|Sven Aalto|Nadia Kowal|Hugo Ferrante|Ines Moreau|Kofi Mensah|Yuki Tanabe|Elena Sokol|Marek Zielinski|Clara Weiss|Dario Lupo|Fatima Zahir|Gwen Ellery|Hamid Rostami|Ivy Nakamura|Jonas Berg".split("|")
ORGS = ["Halvorsen Labs", "Northwind Institute", "Cardel Systems", "Ostrava Foundry"]
PLACES = ["Port Ellery", "Vantor Ridge", "Lake Imra", "Calder Basin", "Mirefield"]
ATTRS = [
    "calibration constant",
    "firmware checksum",
    "maintenance access code",
    "rated thermal load",
    "audit reference number",
    "commissioning serial",
]
FILLER = [
    "The {e} team at {org} reviewed telemetry from the previous quarter and noted stable behaviour across most subsystems.",
    "{p} summarised the operating history of the {e} for the steering committee, focusing on scheduling and staffing.",
    "During the winter trials near {place}, the {e} ran continuously for several weeks without unplanned downtime.",
    "Budget discussions at {org} repeatedly returned to the cost of spare parts for the {e}.",
    "A field report from {place} described how operators adapted their checklists for the {e}.",
    "{p} argued that documentation for the {e} should be consolidated into a single maintained handbook.",
    "Several contractors questioned whether the {e} could be relocated without a full recertification.",
    "Training material for the {e} was translated into three languages after feedback from {org}.",
    "The safety board asked {p} to clarify escalation paths for incidents involving the {e}.",
    "Long-term storage of logs produced by the {e} was moved to an archive operated by {org}.",
    "An informal survey of operators rated the {e} control panel as cluttered but reliable.",
    "Noise complaints from residents of {place} led to new operating hours for the {e}.",
    "Procurement records show that {org} renegotiated the support contract for the {e} twice.",
    "{p} proposed a phased upgrade plan for the {e} that avoided a full shutdown.",
    "Weather data from {place} was correlated with performance dips observed on the {e}.",
    "A visiting delegation toured the {e} facility and asked about its environmental footprint.",
]
DISTRACT = [
    "Engineers at {org} debated the {attr} of the {e} at length, but these notes do not record the final figure.",
    "{p} reminded everyone that the {attr} of the {e} must be read from the signed register, not from memory.",
    "Questions about the {attr} of the {e} were deferred to the next review meeting at {org}.",
    "The {attr} for the {e} was mentioned in passing; see the official record for the value.",
]


def _answer(rng: random.Random) -> str:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    return f"{rng.choice(letters)}{rng.randint(2, 9)}-{rng.randint(1000, 9999)}-{rng.choice(letters)}{rng.choice(letters)}"


def build(out: Path, topics: int, seed: int) -> dict:
    rng = random.Random(seed)
    docs_dir = out / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    questions, vocab = [], set(ORGS + PLACES)
    used_answers: set[str] = set()
    for i in range(topics):
        entity = f"{PREFIXES[i % len(PREFIXES)]} {SUFFIXES[(i * 5) % len(SUFFIXES)]}"
        person = PEOPLE[i % len(PEOPLE)]
        org = ORGS[i % len(ORGS)]
        place = PLACES[i % len(PLACES)]
        attr = ATTRS[i % len(ATTRS)]
        vocab.update([entity, person])
        answer = _answer(rng)
        while answer in used_answers:
            answer = _answer(rng)
        used_answers.add(answer)
        fill = lambda: rng.choice(FILLER).format(e=entity, p=person, org=org, place=place)  # noqa: E731
        n_paras = rng.randint(14, 34)
        paras = [" ".join(fill() for _ in range(rng.randint(6, 10))) for _ in range(n_paras)]
        needle = f"According to the signed register kept by {org}, the {attr} of the {entity} is {answer}."
        para_idx = rng.randrange(n_paras)
        sentences = paras[para_idx].split(". ")
        insert_at = rng.randrange(len(sentences) + 1)
        sentences.insert(insert_at, needle.rstrip("."))
        paras[para_idx] = ". ".join(sentences)
        main_name = f"{entity.lower().replace(' ', '-')}-handbook.md"
        body = f"# {entity} handbook\n\n" + "\n\n".join(paras) + "\n"
        (docs_dir / main_name).write_text(body, encoding="utf-8")
        for k in range(2):
            d_paras = [" ".join(rng.choice(DISTRACT).format(e=entity, p=person, org=org, attr=attr) if j % 3 == 0 else fill() for j in range(8)) for _ in range(4)]
            (docs_dir / f"{entity.lower().replace(' ', '-')}-meeting-notes-{k + 1}.md").write_text(f"# {entity} meeting notes {k + 1}\n\n" + "\n\n".join(d_paras) + "\n", encoding="utf-8")
        draft = needle.replace(f"is {answer}", "is still to be confirmed by the register")
        d_body = " ".join(fill() for _ in range(5)) + " " + draft + " " + " ".join(fill() for _ in range(5))
        (docs_dir / f"{entity.lower().replace(' ', '-')}-draft.md").write_text(f"# {entity} draft\n\n{d_body}\n", encoding="utf-8")
        questions.append(
            {
                "id": i,
                "question": f"What is the {attr} of the {entity}?",
                "answer": answer,
                "entity": entity,
                "doc": main_name,
                "needle_char_offset": body.index(answer),
                "doc_chars": len(body),
            }
        )
    hub_entities = sorted(vocab - set(ORGS) - set(PLACES))
    for h in range(3):
        paras = []
        for _ in range(30):
            e = rng.choice(hub_entities)
            paras.append(" ".join(rng.choice(FILLER).format(e=e, p=rng.choice(PEOPLE), org=rng.choice(ORGS), place=rng.choice(PLACES)) for _ in range(8)))
        (docs_dir / f"portfolio-review-{h + 1}.md").write_text(f"# Portfolio review {h + 1}\n\n" + "\n\n".join(paras) + "\n", encoding="utf-8")
    (out / "questions.json").write_text(json.dumps(questions, indent=1), encoding="utf-8")
    (out / "vocab.json").write_text(json.dumps(sorted(vocab), ensure_ascii=False), encoding="utf-8")
    return {"docs": len(list(docs_dir.iterdir())), "questions": len(questions), "vocab": len(vocab)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--topics", type=int, default=24)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    print(build(args.out, args.topics, args.seed))
