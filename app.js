"use strict";

const publicHost = "bayfitt.github.io";
const publicMirror = "https://raw.githubusercontent.com/bayfitt/research-feeds/daily-feed/daily.json";
const newest = location.hostname === publicHost ? "./daily.json" : publicMirror;
const pageSize = 30;
const dateFormat = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeZone: "America/New_York",
});
const editionFormat = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: "America/New_York",
});
const evidenceLabels = {
  discovery: "Project discovery",
  official: "Official update",
  preprint: "Preprint",
  publication_record: "Publication record",
  release: "Release",
  research_lab: "Research lab",
  upstream_activity: "Upstream activity",
};
const topics = {
  Languages: ["languages", "🍐"],
  "Experimental languages": ["languages", "🍐"],
  "Experimental AI": ["ai", "🍓"],
  Research: ["ai", "🍓"],
  Verification: ["verification", "🍋"],
  Systems: ["systems", "🫐"],
  "GPU and inference": ["systems", "🫐"],
  Tools: ["systems", "🫐"],
  "Browser tooling": ["systems", "🫐"],
  Networking: ["systems", "🫐"],
};

const topic = document.getElementById("topic");
const query = document.getElementById("query");
const stories = document.getElementById("stories");
const freshness = document.getElementById("freshness");
const more = document.getElementById("more");
const count = document.getElementById("result-count");
const empty = document.getElementById("empty");
let entries = [];
let shown = pageSize;

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content) node.textContent = content;
  return node;
}

function prepare(item) {
  if (!item || typeof item.title !== "string" || !item.title || typeof item.url !== "string") return null;
  let url;
  try { url = new URL(item.url); } catch { return null; }
  if (url.protocol !== "https:" || url.username || url.password) return null;
  const topicName = Object.hasOwn(topics, item.topic) ? item.topic : "Other";
  const [group, fruit] = topics[topicName] || ["other", "🍇"];
  const type = Object.hasOwn(evidenceLabels, item.evidence) ? evidenceLabels[item.evidence] : "Update";
  const source = typeof item.source === "string" && item.source ? item.source : url.hostname;
  const summary = typeof item.summary === "string" ? item.summary : "";
  return {
    title: item.title, url: url.href, summary, topicName, group, fruit, type, source,
    date: Date.parse(item.published),
    queryText: [item.title, summary, topicName, source, type].join(" ").toLocaleLowerCase(),
  };
}

function createStory(item) {
  const row = element("li", "story");
  const metadata = element("div", "meta");
  metadata.append(element("span", "section-label", `${item.fruit} ${item.topicName}`));
  metadata.append(element("span", "type", item.type));
  if (Number.isFinite(item.date)) {
    const date = element("time", "", dateFormat.format(item.date));
    date.dateTime = new Date(item.date).toISOString();
    metadata.append(date);
  }
  metadata.append(element("span", "source", item.source));
  const title = element("h2");
  const link = element("a", "", item.title);
  link.href = item.url;
  link.rel = "noreferrer";
  title.append(link);
  row.append(metadata, title);
  if (item.summary) row.append(element("p", "", item.summary));
  return row;
}

function render() {
  const search = query.value.trim().toLocaleLowerCase();
  const matches = entries.filter(item =>
    (topic.value === "all" || topic.value === item.group) && item.queryText.includes(search),
  );
  const visible = matches.slice(0, shown);
  stories.replaceChildren(...visible.map(createStory));
  more.hidden = matches.length <= shown;
  count.textContent = visible.length === matches.length
    ? `${matches.length} ${matches.length === 1 ? "item" : "items"}`
    : `Showing ${visible.length} of ${matches.length} items`;
  empty.hidden = matches.length > 0;
  empty.textContent = "No items match your search.";
}

function applyFilters(event) {
  event.preventDefault();
  shown = pageSize;
  render();
}

async function fetchEdition(url) {
  const response = await fetch(url, { signal: AbortSignal.timeout(6000), cache: "no-cache" });
  if (!response.ok) throw new Error(`Feed request returned ${response.status}`);
  const edition = await response.json();
  if (edition.schema !== 1 || !Array.isArray(edition.items) || !Number.isFinite(Date.parse(edition.edition_at))) {
    throw new Error("Unexpected feed format");
  }
  return edition;
}

async function start() {
  let edition;
  let cached = false;
  try {
    edition = await fetchEdition(newest);
  } catch {
    try {
      edition = await fetchEdition("./seed.json");
      cached = true;
    } catch {
      freshness.textContent = "The edition is unavailable. Open the RSS feed or try again.";
      return;
    }
  }
  entries = edition.items.map(prepare).filter(Boolean);
  const timestamp = Date.parse(edition.edition_at);
  const label = cached ? "Saved edition" : Date.now() - timestamp > 36 * 3600 * 1000 ? "Last available edition" : "Updated";
  freshness.textContent = `${label} ${editionFormat.format(timestamp)} ET · ${edition.source_count} sources`;
  document.getElementById("filters").addEventListener("submit", applyFilters);
  query.addEventListener("input", applyFilters);
  topic.addEventListener("change", applyFilters);
  more.addEventListener("click", () => {
    const firstNew = shown;
    shown += pageSize;
    render();
    stories.children[firstNew]?.querySelector("a")?.focus();
  });
  render();
}

start();
