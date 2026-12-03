// P3 frontend check: dollar amounts around citations turn into KaTeX math.
// Copy into frontend/tests/unit/ to run (see hunt/README.md). Not for upstream.
import { appendFileSync } from "fs";

import { describe, it } from "@rstest/core";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { MarkdownContent } from "@/components/workspace/messages/markdown-content";
import { createMarkdownLinkComponent } from "@/components/workspace/messages/markdown-link";
import { readKnowledgeSources } from "@/core/citations/sources";
import { I18nContext } from "@/core/i18n/context";
import { enUS } from "@/core/i18n/locales/en-US";

const id = "c".repeat(32);
const srcs = readKnowledgeSources([
  {
    type: "tool",
    content: `[1] [citation:Pricing guide.pdf](#knowledge-source-${id})\nEvidence text`,
    artifact: { knowledge_sources_version: 1, knowledge_sources: [{ id, provider: "lightrag", title: "Pricing guide.pdf", excerpt: "Evidence text" }] },
  },
]);
const draw = (content: string) =>
  renderToStaticMarkup(
    createElement(
      I18nContext.Provider,
      { value: { locale: "en-US", setLocale: () => undefined, t: enUS } },
      createElement(MarkdownContent, { content, isLoading: false, components: { a: createMarkdownLinkComponent(undefined, srcs) } }),
    ),
  );
const cite = `[citation:Pricing guide.pdf](#knowledge-source-${id})`;
const web = "[citation:Pricing](https://example.com/pricing)";
const cases: Record<string, string> = {
  plain: `The plan costs 49 USD ${cite}.`,
  one_dollar: `The plan costs $49 per month ${cite}.`,
  two_dollars_around: `The plan costs $49 per month ${cite} or $490 per year.`,
  two_dollars_before: `Plans cost $49 or $490 ${cite}.`,
  web_two_dollars_around: `The plan costs $49 per month ${web} or $490 per year.`,
  two_dollars_around_spaced: `The plan costs $ 49 per month ${cite} or $ 490 per year.`,
};
describe("dollar amounts around citations", () => {
  it("renders", () => {
    for (const [name, content] of Object.entries(cases)) {
      const html = draw(content);
      appendFileSync("/tmp/lrseam/p3_dollar.jsonl", JSON.stringify({ name, badges: html.split("<button").length - 1, links: html.split("<a ").length - 1, katex: html.includes("katex") }) + "\n");
    }
  });
});
