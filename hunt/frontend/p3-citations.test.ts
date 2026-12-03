// P3 frontend check: render every DeerFlow LightRAG citation produced from a
// hostile document name through the real Markdown pipeline.
//
// Copied into frontend/tests/unit/ by hunt/run_p3_frontend.sh, which also
// points P3_FIXTURE at the JSON written by hunt/p3_names.py. Not for upstream.
import { appendFileSync, readFileSync } from "fs";

import { describe, expect, it } from "@rstest/core";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { MarkdownContent } from "@/components/workspace/messages/markdown-content";
import { createMarkdownLinkComponent } from "@/components/workspace/messages/markdown-link";
import {
  extractCitationSources,
  readKnowledgeSources,
} from "@/core/citations/sources";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

type Fixture = {
  tool: Record<string, unknown>;
  answer: string;
  expected_badges: number;
  keys: string[];
};

const fixture = JSON.parse(
  readFileSync(process.env.P3_FIXTURE ?? "/tmp/lrseam/p3_fixture.json", "utf8"),
) as Fixture;
const sources = readKnowledgeSources([fixture.tool]);

function render(content: string) {
  return renderToStaticMarkup(
    createElement(
      I18nContext.Provider,
      { value: { locale: "en-US", setLocale: () => undefined, t: enUS } },
      createElement(MarkdownContent, {
        content,
        isLoading: false,
        components: { a: createMarkdownLinkComponent(undefined, sources) },
      }),
    ),
  );
}

const lines = fixture.answer.split("\n").filter((l) => l.startsWith("- Note "));

describe("P3 hostile LightRAG document names", () => {
  it("reads every attributed source from the tool artifact", () => {
    console.log(
      JSON.stringify({
        artifact_sources: (fixture.tool.artifact as { knowledge_sources: unknown[] })
          .knowledge_sources.length,
        read_by_frontend: sources.length,
      }),
    );
    expect(sources.length).toBe(
      (fixture.tool.artifact as { knowledge_sources: unknown[] }).knowledge_sources
        .length,
    );
  });

  it("renders each citation alone as one evidence badge", () => {
    const report: Record<string, string> = {};
    for (const line of lines) {
      const key = line.split(" ")[2]!;
      const html = render(line);
      const badges = html.split("<button").length - 1;
      report[key] = badges === 1 ? "ok" : `badges=${badges} html=${html.slice(0, 300)}`;
    }
    console.log(JSON.stringify(report, null, 1));
    appendFileSync(
      process.env.P3_REPORT ?? "/tmp/lrseam/p3_frontend.jsonl",
      JSON.stringify({ test: expect.getState().currentTestName, broken: Object.keys(report).filter((k) => report[k] !== "ok") }) + "\n",
    );
    expect(Object.values(report).filter((v) => v !== "ok")).toEqual([]);
  });

  it("renders each citation followed by inline code in the same paragraph", () => {
    const report: Record<string, string> = {};
    for (const line of lines) {
      const key = line.split(" ")[2]!;
      const html = render(`${line} — run \`make check\` first.`);
      const badges = html.split("<button").length - 1;
      report[key] = badges === 1 ? "ok" : `badges=${badges} html=${html.slice(0, 400)}`;
    }
    console.log(JSON.stringify(report, null, 1));
    appendFileSync(
      process.env.P3_REPORT ?? "/tmp/lrseam/p3_frontend.jsonl",
      JSON.stringify({ test: expect.getState().currentTestName, broken: Object.keys(report).filter((k) => report[k] !== "ok") }) + "\n",
    );
    expect(Object.values(report).filter((v) => v !== "ok")).toEqual([]);
  });

  it("renders each citation followed by a price in the same paragraph", () => {
    const report: Record<string, string> = {};
    for (const line of lines) {
      const key = line.split(" ")[2]!;
      const html = render(`${line} — it costs $5 per month.`);
      const badges = html.split("<button").length - 1;
      report[key] = badges === 1 ? "ok" : `badges=${badges} html=${html.slice(0, 400)}`;
    }
    console.log(JSON.stringify(report, null, 1));
    appendFileSync(
      process.env.P3_REPORT ?? "/tmp/lrseam/p3_frontend.jsonl",
      JSON.stringify({ test: expect.getState().currentTestName, broken: Object.keys(report).filter((k) => report[k] !== "ok") }) + "\n",
    );
    expect(Object.values(report).filter((v) => v !== "ok")).toEqual([]);
  });

  it("keeps every cited source in the sources panel when inline code follows", () => {
    const withCode = lines.map((l) => `${l} — run \`make check\` first.`).join("\n");
    const panel = extractCitationSources(withCode, sources);
    const ids = new Set(panel.map((p) => p.id));
    const missing = lines.filter((l) => !ids.has(/#knowledge-source-[a-f0-9]{32}/.exec(l)![0]));
    console.log(JSON.stringify({ cited: lines.length, panel: panel.length, missing: missing.map((l) => l.split(" ")[2]) }));
    expect(missing).toEqual([]);
  });

  it("lists every cited source in the sources panel model", () => {
    const panel = extractCitationSources(fixture.answer, sources);
    console.log(JSON.stringify({ cited: lines.length, panel: panel.length }));
    expect(panel.length).toBe(lines.length);
  });
});

describe("P3 realistic names: prices and code in titles", () => {
  const id = "b".repeat(32);
  const cases = [
    {
      name: "price title, price earlier in the sentence",
      title: "Pricing $49 plan.pdf",
      answer: (label: string) => `The Pro plan costs $49 per month [citation:${label}](#knowledge-source-${id}).`,
    },
    {
      name: "code title, code later in the sentence",
      title: "run `make` notes.md",
      answer: (label: string) => `Use [citation:${label}](#knowledge-source-${id}) and then run \`make test\`.`,
    },
  ];
  for (const c of cases) {
    const tool = {
      type: "tool",
      content: `[1] [citation:x](#knowledge-source-${id})\nEvidence text`,
      artifact: {
        knowledge_sources_version: 1,
        knowledge_sources: [{ id, provider: "lightrag", title: c.title, excerpt: "Evidence text" }],
      },
    };
    const srcs = readKnowledgeSources([tool]);
    const draw = (content: string) =>
      renderToStaticMarkup(
        createElement(
          I18nContext.Provider,
          { value: { locale: "en-US", setLocale: () => undefined, t: enUS } },
          createElement(MarkdownContent, {
            content,
            isLoading: false,
            components: { a: createMarkdownLinkComponent(undefined, srcs) },
          }),
        ),
      );
    // DeerFlow's current citation() escaping: \ [ ] and newline only.
    const current = c.title.replace(/\\/g, "\\\\").replace(/\[/g, "\\[").replace(/\]/g, "\\]");
    // Prototype: also escape the inline-code and math openers.
    const escaped = current.replace(/`/g, "\\`").replace(/\$/g, "\\$");
    it(`${c.name}: current escaping`, () => {
      const html = draw(c.answer(current));
      appendFileSync(
        process.env.P3_REPORT ?? "/tmp/lrseam/p3_frontend.jsonl",
        JSON.stringify({ test: `${c.name} current`, badges: html.split("<button").length - 1, html: html.slice(0, 500) }) + "\n",
      );
    });
    it(`${c.name}: escaped prototype`, () => {
      const html = draw(c.answer(escaped));
      appendFileSync(
        process.env.P3_REPORT ?? "/tmp/lrseam/p3_frontend.jsonl",
        JSON.stringify({ test: `${c.name} escaped`, badges: html.split("<button").length - 1 }) + "\n",
      );
      expect(html.split("<button").length - 1).toBe(1);
    });
  }
});
