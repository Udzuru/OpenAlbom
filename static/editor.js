let authToken = localStorage.getItem("token") || null;
let currentUser = null;
let canvas;
let currentAlbum = null;
let pages = [{ objects: [] }];
let currentPage = 0;
let autosaveTimer = null;
const BASE_W = 420;
const BASE_H = 594;

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2500);
}

function escapeHtml(s) {
  return String(s).replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
}

async function apiFetch(url, opts) {
  opts = opts || {};
  const headers = Object.assign({}, opts.headers || {});
  if (authToken) headers["Authorization"] = "Bearer " + authToken;
  const res = await fetch(url, Object.assign({}, opts, { headers }));
  if (res.status === 401) {
    doLogout();
    throw new Error("unauthorized");
  }
  return res;
}

function showScreen(name) {
  ["auth", "dashboard", "editor"].forEach(function(s) {
    const el = document.getElementById(s + "-screen");
    if (el) el.classList.toggle("hidden", s !== name);
  });
}

function doLogout() {
  authToken = null;
  currentUser = null;
  localStorage.removeItem("token");
  showScreen("auth");
}

document.querySelectorAll(".tab").forEach(function(t) {
  t.onclick = function() {
    document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    const which = t.dataset.tab;
    document.getElementById("login-form").classList.toggle("hidden", which !== "login");
    document.getElementById("register-form").classList.toggle("hidden", which !== "register");
  };
});

document.getElementById("login-btn").onclick = async function() {
  const username = document.getElementById("login-username").value.trim();
  const password = document.getElementById("login-password").value;
  if (!username || !password) return showToast("Заполните оба поля");
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: username, password: password }),
  });
  if (res.status === 429) return showToast("Слишком много попыток, подождите");
  if (!res.ok) return showToast("Неверный логин или пароль");
  const data = await res.json();
  authToken = data.token;
  localStorage.setItem("token", authToken);
  currentUser = { id: data.id, username: data.username };
  await openDashboard();
};

document.getElementById("register-btn").onclick = async function() {
  const username = document.getElementById("register-username").value.trim();
  const p1 = document.getElementById("register-password").value;
  const p2 = document.getElementById("register-password2").value;
  if (p1.length < 6) return showToast("Пароль минимум 6 символов");
  if (p1 !== p2) return showToast("Пароли не совпадают");
  const res = await fetch("/api/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: username, password: p1 }),
  });
  if (res.status === 429) return showToast("Слишком много попыток");
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.detail || "Не удалось зарегистрироваться");
  }
  const data = await res.json();
  authToken = data.token;
  localStorage.setItem("token", authToken);
  currentUser = { id: data.id, username: data.username };
  await openDashboard();
  showToast("Добро пожаловать, " + data.username + "!");
};

document.getElementById("logout-btn").onclick = function() {
  if (confirm("Выйти из аккаунта?")) doLogout();
};

async function openDashboard() {
  showScreen("dashboard");
  const userEl = document.getElementById("user-display");
  userEl.textContent = currentUser.username + " · " + currentUser.id;
  userEl.onclick = function() {
    navigator.clipboard.writeText(currentUser.id).then(
      () => showToast("ID скопирован: " + currentUser.id),
      () => showToast("Ваш ID: " + currentUser.id)
    );
  };
  await loadDashboard();
}

async function loadDashboard() {
  const res = await apiFetch("/api/albums");
  const albums = await res.json();
  const grid = document.getElementById("albums-grid");
  grid.innerHTML = "";
  const empty = document.getElementById("albums-empty");
  if (!albums.length) {
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  for (const a of albums) {
    const card = document.createElement("div");
    card.className = "album-card";
    const isOwner = a.owner_id === currentUser.id;
    card.innerHTML =
      '<div class="album-title">' + escapeHtml(a.title) + '</div>' +
      '<div class="album-meta">' + (isOwner ? "👑 Ваш альбом" : "👥 От " + escapeHtml(a.owner_username)) + '</div>' +
      '<div class="album-meta">👥 ' + a.member_count + ' · ' + new Date(a.updated_at).toLocaleDateString("ru") + '</div>' +
      (isOwner ? '<button class="card-delete">Удалить</button>' : "");
    card.onclick = function(e) {
      if (e.target.classList.contains("card-delete")) return;
      openEditor(a.id);
    };
    const delBtn = card.querySelector(".card-delete");
    if (delBtn) {
      delBtn.onclick = async function(e) {
        e.stopPropagation();
        if (!confirm("Удалить альбом «" + a.title + "»? Это навсегда.")) return;
        const r = await apiFetch("/api/albums/" + a.id, { method: "DELETE" });
        if (r.ok) { showToast("Альбом удалён"); loadDashboard(); }
        else showToast("Не удалось удалить");
      };
    }
    grid.appendChild(card);
  }
}

document.getElementById("create-album-btn").onclick = async function() {
  const titleInput = document.getElementById("new-album-title");
  const title = titleInput.value.trim() || "Новый альбом";
  const res = await apiFetch("/api/albums", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: title }),
  });
  if (!res.ok) return showToast("Не удалось создать");
  const album = await res.json();
  titleInput.value = "";
  await openEditor(album.id);
};

async function openEditor(albumId) {
  const res = await apiFetch("/api/albums/" + albumId);
  if (!res.ok) return showToast("Альбом не найден");
  currentAlbum = await res.json();
  pages = JSON.parse(currentAlbum.pages_json || '[{"objects":[]}]');
  if (!pages.length) pages = [{ objects: [] }];
  currentPage = 0;
  document.getElementById("display-title").textContent = currentAlbum.title;
  showScreen("editor");
  if (!canvas) initCanvas();
  else handleResize();
  loadPage(0);
}

document.getElementById("back-btn").onclick = async function() {
  clearTimeout(autosaveTimer);
  await persist();
  showScreen("dashboard");
  await loadDashboard();
};

document.getElementById("save-btn").onclick = async function() {
  const ok = await persist();
  if (ok) showToast("Сохранено ✓");
};

document.getElementById("sync-btn").onclick = async function() {
  const res = await apiFetch("/api/albums/" + currentAlbum.id);
  if (!res.ok) { showToast("Нет доступа к альбому"); return; }
  const data = await res.json();
  pages = JSON.parse(data.pages_json);
  if (currentPage >= pages.length) currentPage = pages.length - 1;
  loadPage(currentPage);
  showToast("Обновлено ✓");
};

function fitScale() {
  const wrapper = document.querySelector(".canvas-wrapper");
  const maxW = wrapper.clientWidth - 20;
  const maxH = wrapper.clientHeight - 20;
  return Math.min(maxW / BASE_W, maxH / BASE_H, 1.3);
}

function initCanvas() {
  const scale = fitScale();
  canvas = new fabric.Canvas("album-canvas", {
    width: Math.round(BASE_W * scale),
    height: Math.round(BASE_H * scale),
    backgroundColor: "#ffffff",
    preserveObjectStacking: true,
  });
  canvas.setZoom(scale);
  ["object:modified", "object:added", "object:removed"].forEach(function(ev) {
    canvas.on(ev, scheduleAutosave);
  });
  window.addEventListener("resize", handleResize);
}

function handleResize() {
  if (!canvas) return;
  const scale = fitScale();
  canvas.setDimensions({
    width: Math.round(BASE_W * scale),
    height: Math.round(BASE_H * scale),
  });
  canvas.setZoom(scale);
  canvas.calcOffset();
  canvas.renderAll();
}

function snapshotCurrentPage() {
  if (!canvas) return;
  pages[currentPage] = canvas.toJSON();
}

function loadPage(index) {
  currentPage = index;
  document.getElementById("page-indicator").textContent =
    "Страница " + (currentPage + 1) + " / " + pages.length;
  canvas.clear();
  canvas.backgroundColor = "#ffffff";
  canvas.loadFromJSON(pages[currentPage], function() { canvas.renderAll(); });
}

async function persist() {
  if (!currentAlbum || !authToken) return false;
  snapshotCurrentPage();
  try {
    const res = await apiFetch("/api/albums/" + currentAlbum.id, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pages_json: JSON.stringify(pages) }),
    });
    return res.ok;
  } catch (e) { return false; }
}

function scheduleAutosave() {
  clearTimeout(autosaveTimer);
  autosaveTimer = setTimeout(async function() {
    const ok = await persist();
    if (ok) showToast("Автосохранение ✓");
  }, 1200);
}

document.getElementById("prev-page").onclick = function() {
  if (currentPage > 0) { snapshotCurrentPage(); loadPage(currentPage - 1); }
};
document.getElementById("next-page").onclick = function() {
  if (currentPage < pages.length - 1) { snapshotCurrentPage(); loadPage(currentPage + 1); }
};
document.getElementById("add-page").onclick = function() {
  snapshotCurrentPage();
  pages.push({ objects: [] });
  loadPage(pages.length - 1);
  showToast("Добавлен лист");
  scheduleAutosave();
};

document.getElementById("photo-upload").onchange = async function(e) {
  const file = e.target.files[0];
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) {
    showToast("Файл больше 10 МБ");
    e.target.value = "";
    return;
  }
  showToast("Загрузка...");
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await apiFetch("/api/upload", { method: "POST", body: fd });
    if (!res.ok) { showToast("Ошибка загрузки"); return; }
    const data = await res.json();
    fabric.Image.fromURL(data.url, function(img) {
      img.scaleToWidth(220);
      img.set({ left: 90, top: 120, cornerColor: "#ec4899", cornerSize: 12, transparentCorners: false });
      canvas.add(img);
      canvas.setActiveObject(img);
    });
  } catch (err) {}
  e.target.value = "";
};

document.getElementById("add-text-btn").onclick = function() {
  const text = new fabric.IText("Наша подпись ✨", {
    left: 100, top: 250, fontSize: 24, fill: "#1f2937", fontFamily: "sans-serif",
    cornerColor: "#ec4899", cornerSize: 12,
  });
  canvas.add(text);
  canvas.setActiveObject(text);
};

const drawer = document.getElementById("sticker-drawer");
document.getElementById("toggle-stickers-btn").onclick = function() { drawer.classList.toggle("hidden"); };
drawer.querySelectorAll("span").forEach(function(el) {
  el.onclick = function() {
    const sticker = new fabric.Text(el.textContent, {
      left: 160, top: 200, fontSize: 64,
      cornerColor: "#ec4899", cornerSize: 12,
    });
    canvas.add(sticker);
    canvas.setActiveObject(sticker);
    drawer.classList.add("hidden");
  };
});

document.getElementById("delete-obj-btn").onclick = function() {
  const active = canvas.getActiveObject();
  if (active) canvas.remove(active);
  else showToast("Выберите объект");
};

document.getElementById("export-pdf-btn").onclick = async function() {
  showToast("Собираем PDF...");
  snapshotCurrentPage();
  const savedPage = currentPage;
  const jsPDF = window.jspdf.jsPDF;
  const pdf = new jsPDF({ orientation: "portrait", unit: "mm", format: "a4" });
  for (let i = 0; i < pages.length; i++) {
    await new Promise(function(resolve) {
      canvas.clear();
      canvas.backgroundColor = "#ffffff";
      canvas.loadFromJSON(pages[i], function() {
        canvas.renderAll();
        const multiplier = Math.max(1, 2000 / canvas.getWidth());
        const imgData = canvas.toDataURL({ format: "jpeg", quality: 0.95, multiplier: multiplier });
        if (i > 0) pdf.addPage();
        pdf.addImage(imgData, "JPEG", 0, 0, 210, 297);
        resolve();
      });
    });
  }
  loadPage(savedPage);
  pdf.save("album_" + currentAlbum.id + ".pdf");
  showToast("PDF готов!");
};

const inviteModal = document.getElementById("invite-modal");

document.getElementById("members-btn").onclick = async function() {
  inviteModal.classList.remove("hidden");
  await renderMembers();
};

document.getElementById("close-invite").onclick = function() { inviteModal.classList.add("hidden"); };

async function renderMembers() {
  const res = await apiFetch("/api/albums/" + currentAlbum.id + "/members");
  if (!res.ok) return;
  const data = await res.json();
  const list = document.getElementById("members-list");
  list.innerHTML = "";
  for (const m of data.members) {
    const isOwner = m.user_id === data.owner_id;
    const isMe = m.user_id === currentUser.id;
    const row = document.createElement("div");
    row.className = "member-row";
    row.innerHTML = '<div class="member-info">' + (isOwner ? "👑" : "👤") + " " +
      escapeHtml(m.username) + ' <small>(' + m.user_id + ')' + (isMe ? " — вы" : "") + '</small></div>';
    if (!isOwner && (data.owner_id === currentUser.id || isMe)) {
      const btn = document.createElement("button");
      btn.className = "btn tiny danger";
      btn.textContent = isMe ? "Выйти" : "Удалить";
      btn.onclick = async function() {
        if (!confirm(isMe ? "Выйти из альбома?" : "Удалить участника?")) return;
        const r = await apiFetch("/api/albums/" + currentAlbum.id + "/members/" + m.user_id, { method: "DELETE" });
        if (r.ok) {
          if (isMe) {
            inviteModal.classList.add("hidden");
            showScreen("dashboard");
            await loadDashboard();
            showToast("Вы вышли из альбома");
          } else {
            await renderMembers();
            showToast("Участник удалён");
          }
        } else showToast("Не удалось");
      };
      row.appendChild(btn);
    }
    list.appendChild(row);
  }
}

document.getElementById("invite-btn").onclick = async function() {
  const input = document.getElementById("invite-input");
  const q = input.value.trim();
  if (!q) return;
  const res = await apiFetch("/api/albums/" + currentAlbum.id + "/members", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: q }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    return showToast(err.detail || "Не удалось пригласить");
  }
  const data = await res.json();
  input.value = "";
  showToast("Приглашён " + data.user.username + "!");
  await renderMembers();
};

window.addEventListener("DOMContentLoaded", async function() {
  document.getElementById("login-username").focus();
  if (authToken) {
    try {
      const res = await apiFetch("/api/auth/me");
      if (res.ok) {
        currentUser = await res.json();
        await openDashboard();
        return;
      }
    } catch (e) {}
  }
  showScreen("auth");
});
