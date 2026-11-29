"use strict";

const byId = (id) => document.getElementById(id);
const search = byId("search");
const chooser = byId("month-select");
const more = byId("more");
const timeline = byId("timeline");
const notice = byId("notice");
const weekday = new Intl.DateTimeFormat("zh-CN", { weekday: "short", timeZone: "Asia/Shanghai" });
let month = "";
let term = "";
let cursor = null;
let lastMonth = "";
let sequence = 0;

function element(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== null) item.textContent = text;
  if (className) item.className = className;
  return item;
}

async function getJSON(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("本地服务返回 " + response.status);
  return response.json();
}

function selectMonth(value) {
  month = value;
  chooser.value = value;
  for (const button of byId("months").querySelectorAll("button")) {
    const active = button.dataset.month === value;
    button.setAttribute("aria-current", String(active));
    if (active && value) button.closest("details").open = true;
  }
  term = search.value.trim();
  loadPosts(true);
}

function monthButton(value, label, count) {
  const button = element("button", label);
  button.type = "button";
  button.dataset.month = value;
  button.append(element("span", String(count)));
  button.setAttribute("aria-current", String(value === month));
  button.addEventListener("click", () => selectMonth(value));
  return button;
}

function showSummary(data) {
  byId("total").textContent = data.total.toLocaleString("zh-CN");
  byId("pictures").textContent = data.saved_images.toLocaleString("zh-CN");
  if (data.first && data.last) {
    const dates = [data.first, data.last].map(stamp => stamp.slice(0, 10).replaceAll("-", "."));
    byId("coverage").textContent = dates.join("  —  ");
  }
  if (data.checked_at) {
    byId("last-check").textContent = "最近检查 " + data.checked_at.slice(0, 16).replace("T", " ");
  }
  const nav = byId("months");
  const all = monthButton("", "全部月份", data.total);
  all.className = "all-months";
  nav.append(all);
  chooser.add(new Option("全部月份", ""));
  let currentYear = "";
  let group;
  for (const entry of data.months) {
    const [year, number] = entry.month.split("-");
    if (year !== currentYear) {
      group = element("details", null);
      group.open = !currentYear;
      group.append(element("summary", year + " 年"));
      nav.append(group);
      currentYear = year;
    }
    const label = Number(number) + " 月";
    group.append(monthButton(entry.month, label, entry.count));
    chooser.add(new Option(year + " 年 " + label + "（" + entry.count + " 篇）", entry.month));
  }
}

function article(post) {
  const card = element("article", null, "post");
  const meta = element("div", null, "post-meta");
  const stamp = post.published_at;
  const date = new Date(stamp + "+08:00");
  const time = element("time", Number(stamp.slice(5, 7)) + " 月 " + Number(stamp.slice(8, 10)) + " 日"
    + " · " + weekday.format(date) + " " + stamp.slice(11, 16));
  time.dateTime = stamp + "+08:00";
  const original = element("a", "查看原帖 ↗");
  original.href = post.source_url;
  original.target = "_blank";
  original.rel = "noopener noreferrer";
  meta.append(time, original);
  card.append(meta);
  if (post.title) card.append(element("h4", post.title));
  if (post.body) card.append(element("div", post.body, "post-body"));
  if (post.images.length) {
    const gallery = element("div", null, "gallery");
    post.images.forEach((url, index) => {
      const link = element("a", null);
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener";
      const img = element("img", null);
      img.loading = "lazy";
      img.alt = stamp.slice(0, 10) + " 配图 " + (index + 1) + "，打开原图";
      img.addEventListener("error", () => {
        link.textContent = "配图待下载 · 查看原帖 ↗";
        link.href = post.source_url;
        link.rel = "noopener noreferrer";
      }, { once: true });
      img.src = url;
      link.append(img);
      gallery.append(link);
    });
    card.append(gallery);
  }
  return card;
}

async function loadPosts(reset) {
  const ticket = ++sequence;
  const params = new URLSearchParams({ month, q: term });
  if (reset) {
    cursor = null;
    lastMonth = "";
    timeline.replaceChildren();
    byId("result-count").textContent = "";
    notice.textContent = "正在读取…";
    more.hidden = true;
  } else {
    params.set("cursor", cursor);
    more.disabled = true;
  }
  timeline.setAttribute("aria-busy", "true");
  try {
    const data = await getJSON("/api/posts?" + params.toString());
    if (ticket !== sequence) return;
    const fragment = document.createDocumentFragment();
    for (const post of data.posts) {
      const value = post.published_at.slice(0, 7);
      if (value !== lastMonth) {
        fragment.append(element("h3", value.slice(0, 4) + " 年 " + Number(value.slice(5)) + " 月", "month-heading"));
        lastMonth = value;
      }
      fragment.append(article(post));
    }
    timeline.append(fragment);
    cursor = data.cursor;
    more.hidden = !cursor;
    if (reset) byId("result-count").textContent = "共 " + data.total.toLocaleString("zh-CN") + " 篇";
    notice.textContent = reset && !data.total ? "没有找到符合条件的帖子。" : "";
  } catch (error) {
    if (ticket === sequence) notice.textContent = "读取失败，" + error.message + "。";
  } finally {
    if (ticket === sequence) {
      timeline.setAttribute("aria-busy", "false");
      more.disabled = false;
    }
  }
}

byId("search-form").addEventListener("submit", event => {
  event.preventDefault();
  term = search.value.trim();
  loadPosts(true);
});
search.addEventListener("input", () => {
  if (!search.value && term) {
    term = "";
    loadPosts(true);
  }
});
chooser.addEventListener("change", () => selectMonth(chooser.value));
more.addEventListener("click", () => loadPosts(false));

getJSON("/api/summary").then(data => {
  showSummary(data);
  return loadPosts(true);
}).catch(error => {
  notice.textContent = "无法打开本地档案，" + error.message + "。";
});
