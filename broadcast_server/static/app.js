const loginOverlay = document.getElementById("login-overlay");
const loginForm = document.getElementById("login-form");
const loginInput = document.getElementById("login-input");
const loginBtn = document.getElementById("login-btn");
const loginError = document.getElementById("login-error");

const paneBroadcast = document.getElementById("pane-broadcast");
const panePrivate = document.getElementById("pane-private");
const msgBroadcast = document.getElementById("messages-broadcast");
const msgPrivate = document.getElementById("messages-private");
const cmdGroup = document.getElementById("cmd-group");
const unreadDot = document.getElementById("unread-dot");
const composerBox = document.getElementById("composer-box");
const composerContext = document.getElementById("composer-context");
const input = document.getElementById("prompt-input");
const connDot = document.getElementById("conn-dot");
const connText = document.getElementById("conn-text");
const backendInfo = document.getElementById("backend-info");
const footerOnline = document.getElementById("footer-online");
const footerModel = document.getElementById("footer-model");

let ws = null;
let isLoggedIn = false;
let pendingJoinName = null;
let activeMode = "broadcast";
let myName = "";
let publicAiContent = null;
let publicAiRaw = "";
let privateAiContent = null;
let privateAiRaw = "";
const privateTranscript = [];
const inputHistory = [];
let historyIdx = -1;

const HANDLE_COLORS = ["#4fd1c5", "#63b3ed", "#f6ad55", "#b794f4", "#68d391", "#f687b3"];

function colorForHandle(name) {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = name.charCodeAt(i) + ((hash << 5) - hash);
  }
  return HANDLE_COLORS[Math.abs(hash) % HANDLE_COLORS.length];
}

function renderPixelBanner(word) {
  const font = {
    A: ["0110", "1001", "1111", "1001", "1001"],
    B: ["1110", "1001", "1110", "1001", "1110"],
    C: ["0111", "1000", "1000", "1000", "0111"],
    D: ["1110", "1001", "1001", "1001", "1110"],
    E: ["1111", "1000", "1110", "1000", "1111"],
    O: ["0110", "1001", "1001", "1001", "0110"],
    R: ["1110", "1001", "1110", "1010", "1001"],
    S: ["0111", "1000", "0110", "0001", "1110"],
    T: ["11111", "00100", "00100", "00100", "00100"],
  };

  const cell = 10;
  const gap = 1;
  let cursorX = 0;
  const rects = [];

  for (const ch of word.toUpperCase()) {
    const glyph = font[ch];
    if (!glyph) {
      cursorX += 3;
      continue;
    }
    for (let r = 0; r < glyph.length; r++) {
      for (let c = 0; c < glyph[0].length; c++) {
        if (glyph[r][c] === "1") {
          const x = (cursorX + c) * (cell + gap);
          const y = r * (cell + gap);
          rects.push(
            `<rect x="${x}" y="${y}" width="${cell}" height="${cell}" rx="1.5" fill="url(#tui-grad)" stroke="#0d0e11" stroke-width="0.8" />`
          );
        }
      }
    }
    cursorX += glyph[0].length + 1;
  }

  const width = Math.max(1, (cursorX - 1) * (cell + gap));
  const height = 5 * (cell + gap);

  document.getElementById("pixel-logo").innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" width="${Math.min(width, 470)}" height="${height}" role="img" aria-label="${word}">
      <defs>
        <linearGradient id="tui-grad" x1="0%" y1="0%" x2="100%" y2="0%">
          <stop offset="0%" stop-color="#4fd1c5" />
          <stop offset="52%" stop-color="#63b3ed" />
          <stop offset="100%" stop-color="#9f7aea" />
        </linearGradient>
      </defs>
      ${rects.join("")}
    </svg>
  `;
}

function escapeHtml(str) {
  return str
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(md) {
  const codeBlocks = [];
  let text = md.replace(/```(\w*)\n([\s\S]*?)```/g, (_, _lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre><code>${escapeHtml(code.trimEnd())}</code></pre>`);
    return `@@CODEBLOCK_${idx}@@`;
  });

  text = escapeHtml(text);
  text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");

  const lines = text.split("\n");
  const out = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) {
      out.push("</ul>");
      inUl = false;
    }
    if (inOl) {
      out.push("</ol>");
      inOl = false;
    }
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (/^@@CODEBLOCK_\d+@@$/.test(trimmed)) {
      closeLists();
      out.push(trimmed);
      continue;
    }
    if (/^#{1,3}\s+/.test(trimmed)) {
      closeLists();
      out.push(`<h3>${trimmed.replace(/^#{1,3}\s+/, "")}</h3>`);
      continue;
    }
    if (/^[-*•]\s+/.test(trimmed)) {
      if (inOl) {
        out.push("</ol>");
        inOl = false;
      }
      if (!inUl) {
        out.push("<ul>");
        inUl = true;
      }
      out.push(`<li>${trimmed.replace(/^[-*•]\s+/, "")}</li>`);
      continue;
    }
    if (/^\d+\.\s+/.test(trimmed)) {
      if (inUl) {
        out.push("</ul>");
        inUl = false;
      }
      if (!inOl) {
        out.push("<ol>");
        inOl = true;
      }
      out.push(`<li>${trimmed.replace(/^\d+\.\s+/, "")}</li>`);
      continue;
    }

    closeLists();
    if (trimmed === "") continue;
    out.push(`<p>${line}</p>`);
  }
  closeLists();

  let html = out.join("");
  codeBlocks.forEach((block, i) => {
    html = html.replace(`@@CODEBLOCK_${i}@@`, block);
  });
  return html;
}

function nowHHMM() {
  return new Date().toTimeString().slice(0, 5);
}

function scrollPane(pane) {
  pane.scrollTop = pane.scrollHeight;
}

function setLoginBusy(busy) {
  loginBtn.disabled = busy;
  loginBtn.textContent = busy ? "Joining..." : "Join ↵";
}

function renderCommands() {
  const commands =
    activeMode === "broadcast"
      ? [
          { label: "/nick", action: "prefix", cmd: "/nick " },
          { label: "/ask", action: "prefix", cmd: "/ask " },
          { label: "/summarize", action: "run", cmd: "/summarize" },
          { label: "/stats", action: "run", cmd: "/stats" },
          { label: "/clear", action: "run", cmd: "/clear" },
        ]
      : [
          { label: "/ask", action: "prefix", cmd: "/ask " },
          { label: "/reset_memory", action: "run", cmd: "/reset_memory", purple: true },
          { label: "/stats", action: "run", cmd: "/stats" },
          { label: "/export", action: "run", cmd: "/export" },
          { label: "/clear", action: "run", cmd: "/clear" },
        ];

  cmdGroup.innerHTML = "";
  commands.forEach((item) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = item.purple ? "cmd-btn accent-purple" : "cmd-btn";
    btn.textContent = item.label;
    btn.addEventListener("click", () => {
      if (!isLoggedIn) {
        loginInput.focus();
        return;
      }
      if (item.action === "prefix") {
        input.value = item.cmd;
        input.focus();
      } else {
        executeInput(item.cmd);
        input.focus();
      }
    });
    cmdGroup.appendChild(btn);
  });
}

function updateComposerUI() {
  const labelName = myName || "me";
  if (activeMode === "broadcast") {
    composerBox.classList.remove("private-mode");
    composerContext.textContent = `${labelName}@broadcast ›`;
    input.placeholder = "Message everyone in Broadcast Room (or /ask <prompt>)...";
  } else {
    composerBox.classList.add("private-mode");
    composerContext.textContent = `${labelName}@private-ai ›`;
    input.placeholder = "Ask your private AI anything...";
  }
}

function switchMode(mode) {
  activeMode = mode;
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-mode") === mode);
  });
  paneBroadcast.classList.toggle("active", mode === "broadcast");
  panePrivate.classList.toggle("active", mode === "private");

  if (mode === "broadcast") {
    unreadDot.classList.remove("show");
    scrollPane(paneBroadcast);
  } else {
    scrollPane(panePrivate);
  }
  renderCommands();
  updateComposerUI();
  if (isLoggedIn) input.focus();
}

function appendNotice(container, pane, text) {
  const div = document.createElement("div");
  div.className = "sys-notice";
  div.textContent = text;
  container.appendChild(div);
  scrollPane(pane);
}

function appendBroadcastChat(sender, text) {
  const row = document.createElement("div");
  row.className = "msg-row";
  const color = colorForHandle(sender);
  row.innerHTML = `
    <div class="msg-body">
      <span class="sender-tag" style="color: ${color};">${escapeHtml(sender)}:</span>
      <div class="user-text">${escapeHtml(text)}</div>
    </div>
    <span class="timestamp">${nowHHMM()}</span>
  `;
  msgBroadcast.appendChild(row);
  scrollPane(paneBroadcast);
  if (activeMode !== "broadcast") {
    unreadDot.classList.add("show");
  }
}

function appendPrivatePrompt(text) {
  const row = document.createElement("div");
  row.className = "msg-row";
  row.innerHTML = `
    <div class="msg-body">
      <span class="prompt-glyph" style="color: #d6bcfa;">›</span>
      <div class="user-text">${escapeHtml(text)}</div>
    </div>
    <span class="timestamp">${nowHHMM()}</span>
  `;
  msgPrivate.appendChild(row);
  privateTranscript.push({ role: "User", text, time: nowHHMM() });
  scrollPane(panePrivate);
}

function startStream(container, pane, isPrivate) {
  const row = document.createElement("div");
  row.className = "msg-row";
  row.innerHTML = `
    <div class="msg-body">
      <span class="diamond ${isPrivate ? "purple" : ""}">✦</span>
      <div class="ai-content cursor-blink"></div>
    </div>
    <span class="timestamp">${nowHHMM()}</span>
  `;
  container.appendChild(row);
  const el = row.querySelector(".ai-content");
  if (isPrivate) {
    privateAiContent = el;
    privateAiRaw = "";
  } else {
    publicAiContent = el;
    publicAiRaw = "";
  }
  scrollPane(pane);
}

function finishStream(isPrivate) {
  if (isPrivate) {
    if (!privateAiContent) return;
    privateAiContent.classList.remove("cursor-blink");
    privateAiContent.innerHTML = renderMarkdown(privateAiRaw || "_(empty response)_");
    privateTranscript.push({ role: "Assistant", text: privateAiRaw, time: nowHHMM() });
    privateAiContent = null;
    privateAiRaw = "";
    scrollPane(panePrivate);
  } else {
    if (!publicAiContent) return;
    publicAiContent.classList.remove("cursor-blink");
    publicAiContent.innerHTML = renderMarkdown(publicAiRaw || "_(empty response)_");
    publicAiContent = null;
    publicAiRaw = "";
    scrollPane(paneBroadcast);
  }
}

function exportPrivateMarkdown() {
  if (!privateTranscript.length) {
    appendNotice(msgPrivate, panePrivate, "Nothing to export yet — ask a question first.");
    return;
  }
  const md = privateTranscript
    .map((m) => `### ${m.role} (${m.time})\n\n${m.text}`)
    .join("\n\n---\n\n");
  const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `private-ai-${Date.now()}.md`;
  a.click();
  URL.revokeObjectURL(url);
  appendNotice(msgPrivate, panePrivate, "Exported private AI session as Markdown (.md).");
}

function connect() {
  const proto = location.protocol === "https:" ? "wss://" : "ws://";
  ws = new WebSocket(proto + location.host);

  ws.onopen = () => {
    connDot.className = "conn-dot online";
    connText.textContent = location.host;
    if (!isLoggedIn && pendingJoinName) {
      ws.send(JSON.stringify({ type: "join", name: pendingJoinName }));
    }
  };

  ws.onclose = () => {
    connDot.className = "conn-dot offline";
    connText.textContent = "disconnected";
    finishStream(false);
    finishStream(true);
    if (!isLoggedIn) {
      setLoginBusy(false);
      loginError.textContent = "Disconnected from server. Try again or refresh.";
      return;
    }
    appendNotice(msgBroadcast, paneBroadcast, "Disconnected from server. Refresh to reconnect.");
    appendNotice(msgPrivate, panePrivate, "Disconnected from server. Refresh to reconnect.");
  };

  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === "join_error") {
      pendingJoinName = null;
      setLoginBusy(false);
      loginError.textContent = msg.text || "Unable to join with that username.";
      loginInput.focus();
      loginInput.select();
    } else if (msg.type === "welcome") {
      isLoggedIn = true;
      pendingJoinName = null;
      setLoginBusy(false);
      loginError.textContent = "";
      loginOverlay.classList.add("hidden");

      myName = msg.username || myName;
      const modelName = msg.model || "local-llm";
      backendInfo.textContent = `backend: ${modelName} (isolated per-user memory)`;
      footerModel.textContent = modelName;
      updateComposerUI();
      input.focus();
    } else if (msg.type === "presence") {
      const users = msg.usernames || [];
      footerOnline.textContent = `online (${msg.count || users.length}): ${users.join(", ") || "none"}`;
    } else if (msg.type === "system") {
      appendNotice(msgBroadcast, paneBroadcast, msg.text);
    } else if (msg.type === "private") {
      if (activeMode === "private") {
        appendNotice(msgPrivate, panePrivate, msg.text);
      } else {
        appendNotice(msgBroadcast, paneBroadcast, msg.text);
      }
    } else if (msg.type === "chat") {
      appendBroadcastChat(msg.sender, msg.text);
    } else if (msg.type === "ai_start") {
      startStream(msgBroadcast, paneBroadcast, false);
    } else if (msg.type === "ai_chunk") {
      if (!publicAiContent) startStream(msgBroadcast, paneBroadcast, false);
      publicAiRaw += msg.text;
      publicAiContent.innerHTML = renderMarkdown(publicAiRaw);
      scrollPane(paneBroadcast);
    } else if (msg.type === "ai_end") {
      finishStream(false);
    } else if (msg.type === "private_ai_start") {
      startStream(msgPrivate, panePrivate, true);
    } else if (msg.type === "private_ai_chunk") {
      if (!privateAiContent) startStream(msgPrivate, panePrivate, true);
      privateAiRaw += msg.text;
      privateAiContent.innerHTML = renderMarkdown(privateAiRaw);
      scrollPane(panePrivate);
    } else if (msg.type === "private_ai_end") {
      finishStream(true);
    }
  };
}

function executeInput(raw) {
  if (!isLoggedIn) {
    loginInput.focus();
    return;
  }
  const text = raw.trim();
  if (!text) return;

  inputHistory.push(text);
  historyIdx = inputHistory.length;

  if (text === "/clear") {
    if (activeMode === "private") {
      msgPrivate.innerHTML = "";
      privateTranscript.length = 0;
    } else {
      msgBroadcast.innerHTML = "";
    }
    return;
  }

  if (text === "/export") {
    exportPrivateMarkdown();
    return;
  }

  if (!ws || ws.readyState !== WebSocket.OPEN) {
    appendNotice(
      activeMode === "private" ? msgPrivate : msgBroadcast,
      activeMode === "private" ? panePrivate : paneBroadcast,
      "Not connected to server."
    );
    return;
  }

  if (text === "/reset_memory" || text === "/reset") {
    ws.send(JSON.stringify({ type: "private_reset" }));
    return;
  }

  if (text === "/stats") {
    ws.send(JSON.stringify({ type: "chat", text: "/stats" }));
    return;
  }

  if (text === "/nick" || text.startsWith("/nick ")) {
    const newName = text.slice(5).trim();
    ws.send(JSON.stringify({ type: "nick", name: newName }));
    return;
  }

  if (activeMode === "private") {
    const prompt = text.startsWith("/ask ") ? text.slice(5).trim() : text;
    if (!prompt) return;
    appendPrivatePrompt(prompt);
    ws.send(JSON.stringify({ type: "private_ask", text: prompt }));
  } else {
    ws.send(JSON.stringify({ type: "chat", text }));
  }
}

loginForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const chosen = loginInput.value.trim();
  if (!chosen) {
    loginError.textContent = "Please enter a username.";
    loginInput.focus();
    return;
  }
  if (/\s/.test(chosen) || chosen.startsWith("/")) {
    loginError.textContent = "Username cannot contain spaces or start with '/'.";
    loginInput.focus();
    return;
  }

  loginError.textContent = "";
  setLoginBusy(true);
  pendingJoinName = chosen;

  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "join", name: chosen }));
  } else if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
    connect();
  }
});

composerBox.addEventListener("submit", (e) => {
  e.preventDefault();
  const val = input.value;
  input.value = "";
  executeInput(val);
});

document.querySelectorAll(".mode-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchMode(btn.getAttribute("data-mode"));
  });
});

input.addEventListener("keydown", (e) => {
  if (!inputHistory.length) return;
  if (e.key === "ArrowUp") {
    e.preventDefault();
    historyIdx = Math.max(0, historyIdx - 1);
    input.value = inputHistory[historyIdx] || "";
  } else if (e.key === "ArrowDown") {
    e.preventDefault();
    historyIdx = Math.min(inputHistory.length, historyIdx + 1);
    input.value = inputHistory[historyIdx] || "";
  }
});

document.getElementById("terminal-window").addEventListener("click", (e) => {
  if (!isLoggedIn) {
    if (e.target.tagName !== "BUTTON") loginInput.focus();
    return;
  }
  if (window.getSelection().toString() === "" && e.target.tagName !== "BUTTON") {
    input.focus();
  }
});

renderPixelBanner("BROADCAST");
renderCommands();
connect();