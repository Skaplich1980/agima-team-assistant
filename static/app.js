// статик\апп.жс
// Логика фронтенда: пресеты → /api/ask → ответ → история 5 → копирование.
"use strict";

const API = { presets: "/api/presets", ask: "/api/ask" };
const HISTORY_KEY = "assistant_history_v1";
const HISTORY_LIMIT = 5;

let activePreset = "free";

const el = {
  presets: document.getElementById("presets"),
  form: document.getElementById("ask-form"),
  question: document.getElementById("question"),
  askBtn: document.getElementById("ask-btn"),
  status: document.getElementById("status"),
  answer: document.getElementById("answer"),
  metaModel: document.getElementById("meta-model"),
  metaTokens: document.getElementById("meta-tokens"),
  copyBtn: document.getElementById("copy-btn"),
  answerText: document.getElementById("answer-text"),
  pointsTitle: document.getElementById("points-title"),
  keyPoints: document.getElementById("key-points"),
  error: document.getElementById("error"),
  historyList: document.getElementById("history-list"),
};

function clearChildren(node) { while (node.firstChild) node.removeChild(node.firstChild); }
function setText(node, text) { node.textContent = text; }
function show(n) { n.classList.remove("hidden"); }
function hide(n) { n.classList.add("hidden"); }
function truncate(s, n) { return s.length > n ? s.slice(0, n) + "…" : s; }

function formatTokens(tokens) {
  if (!tokens) return "";
  return `${(tokens.input || 0) + (tokens.output || 0)} токенов`;
}

// --- пресеты ---
async function loadPresets() {
  try {
    const resp = await fetch(API.presets);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    renderPresets(await resp.json());
  } catch (err) {
    showError(`Не удалось загрузить пресеты: ${err.message}`);
  }
}

function renderPresets(presets) {
  clearChildren(el.presets);
  presets.forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.id = p.id;
    btn.textContent = p.title;
    btn.title = p.description;
    btn.addEventListener("click", () => {
      activePreset = p.id;
      el.question.placeholder = p.placeholder || "Опишите задачу или вопрос";
      updatePresetButtons();
    });
    el.presets.appendChild(btn);
  });
  updatePresetButtons();
}

function updatePresetButtons() {
  el.presets.querySelectorAll("button").forEach((b) =>
    b.classList.toggle("active", b.dataset.id === activePreset));
}

// --- запрос ---
async function handleAsk() {
  const question = el.question.value.trim();
  if (!question || el.askBtn.disabled) return;

  setLoading(true);
  hide(el.error);
  hide(el.answer);

  const started = Date.now();
  setText(el.status, "AI думает…");
  const timer = setInterval(() => {
    setText(el.status, `AI думает… ${((Date.now() - started) / 1000).toFixed(0)} с`);
  }, 1000);

  try {
    const resp = await fetch(API.ask, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, preset: activePreset }),
    });
    clearInterval(timer);

    if (resp.status === 503) throw new Error("LLM недоступен: проверьте ключ в .env.");
    if (resp.status === 502) throw new Error("Модель вернула некорректный ответ. Попробуйте ещё раз.");
    if (resp.status === 422) throw new Error("Некорректный запрос: проверьте текст вопроса.");
    if (!resp.ok) throw new Error(`Ошибка сервера (${resp.status}).`);

    const data = await resp.json();
    renderAnswer(data, question);
    saveToHistory(question, activePreset, data);
  } catch (err) {
    clearInterval(timer);
    showError(err.message);
  } finally {
    setLoading(false);
  }
}

function setLoading(on) {
  el.askBtn.disabled = on;
  el.question.disabled = on;
  setText(el.status, on ? "AI думает…" : "");
}

function renderAnswer(data, question) {
  setText(el.answerText, data.answer);
  setText(el.metaModel, data.model ? data.model.split("/").pop() : "");
  el.metaModel.title = data.model || "";
  setText(el.metaTokens, formatTokens(data.tokens_used));

  clearChildren(el.keyPoints);
  const points = data.key_points || [];
  if (points.length) {
    show(el.pointsTitle);
    points.forEach((p) => {
      const li = document.createElement("li");
      li.textContent = p;
      el.keyPoints.appendChild(li);
    });
  } else {
    hide(el.pointsTitle);
  }
  show(el.answer);
}

function showError(msg) { setText(el.error, msg); show(el.error); }

// --- копирование (с fallback для http без secure context) ---
async function handleCopy() {
  const text = el.answerText.textContent || "";
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
  }
  const orig = el.copyBtn.textContent;
  setText(el.copyBtn, "Скопировано");
  setTimeout(() => setText(el.copyBtn, orig), 1200);
}

// --- история 5 (localStorage) ---
function loadHistory() {
  try { return JSON.parse(localStorage.getItem(HISTORY_KEY)) || []; }
  catch { return []; }
}

function saveToHistory(question, preset, data) {
  let list = loadHistory();
  list.unshift({
    ts: Date.now(), question, preset,
    answer: data.answer, key_points: data.key_points || [],
    model: data.model || null, tokens_used: data.tokens_used || null,
  });
  list = list.slice(0, HISTORY_LIMIT);
  localStorage.setItem(HISTORY_KEY, JSON.stringify(list));
  renderHistory();
}

function renderHistory() {
  const list = loadHistory();
  clearChildren(el.historyList);
  if (!list.length) {
    const li = document.createElement("li");
    li.textContent = "История пуста.";
    el.historyList.appendChild(li);
    return;
  }
  list.forEach((entry) => {
    const li = document.createElement("li");
    const q = document.createElement("span");
    q.className = "q";
    q.textContent = truncate(entry.question, 80);
    q.title = "Показать ответ";
    q.addEventListener("click", () => {
      renderAnswer(entry, entry.question);
      el.question.value = entry.question;
      activePreset = entry.preset;
      updatePresetButtons();
    });
    const again = document.createElement("button");
    again.type = "button";
    again.textContent = "↻";
    again.title = "Спросить снова";
    again.addEventListener("click", () => {
      el.question.value = entry.question;
      activePreset = entry.preset;
      updatePresetButtons();
      handleAsk();
    });
    const m = document.createElement("span");
    m.className = "h-model";
    m.textContent = entry.model ? entry.model.split("/").pop() : "";
    m.title = entry.model || "";
    li.appendChild(q);
    li.appendChild(m);
    li.appendChild(again);
    el.historyList.appendChild(li);
  });
}

// --- init ---
function init() {
  el.form.addEventListener("submit", (e) => { e.preventDefault(); handleAsk(); });
  el.question.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); handleAsk(); }
  });
  el.copyBtn.addEventListener("click", handleCopy);
  loadPresets();
  renderHistory();
}

document.addEventListener("DOMContentLoaded", init);
