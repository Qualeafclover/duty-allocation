const $ = (id) => document.getElementById(id);
let me = null;
let users = [];
let tasks = [];
let admins = [];  // マスター管理者のときだけ読み込む
let savedSettings = {};  // 保存されている詳細設定（読み込み時と保存後に更新する）
let modalType = null;
let modalUser = null;  // ポイントを調整する相手

async function api(path, options = {}) {
    const response = await fetch(path, {
        ...options,
        headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers },
    });
    if (response.status === 401) { location.replace("/"); throw new Error("ログインしてください"); }
    if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(typeof body.detail === "string" ? body.detail : "入力内容を確認してください");
    }
    return response.status === 204 ? null : response.json();
}

function toast(message, isError = false) {
    const node = $("toast");
    node.textContent = message;
    node.classList.toggle("error", isError);
    node.classList.remove("hidden");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => node.classList.add("hidden"), 3000);
}

// タイムゾーンなしの日本時間（"2026-12-01T09:00:00"）を "2026/12/01 09:00" の形にする。
// ブラウザーのタイムゾーンで読まないよう、UTC として読んで UTC のまま表示する（home.html の parseDateTime と同じ考え方）
function formatDateTime(value) {
    return new Date(`${value.slice(0, 19)}Z`).toLocaleString("ja-JP", {
        timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
}

const PAGES = { dashboard: "ダッシュボード", users: "ユーザー管理", tasks: "任務種類の管理", settings: "詳細設定", admins: "管理者の管理", account: "アカウント設定" };
const isMaster = () => me?.role === "master";

function showPage(page) {
    document.querySelectorAll(".page").forEach((node) => node.classList.toggle("active", node.id === `page-${page}`));
    document.querySelectorAll(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.page === page));
    $("breadcrumbCurrent").textContent = PAGES[page];
    history.replaceState(null, "", `#${page}`);
    $("sidebar").classList.remove("open");
}

// 「有効」「無効」の表示
function statusCell(isActive) {
    const cell = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = isActive ? "status-badge active" : "status-badge inactive";
    badge.textContent = isActive ? "有効" : "無効";
    cell.append(badge);
    return cell;
}

// 有効なら「無効にする」、無効なら「有効にする」ボタン
function toggleButton(isActive, onClick) {
    const button = document.createElement("button");
    button.className = isActive ? "deactivate-btn" : "activate-btn";
    button.textContent = isActive ? "無効にする" : "有効にする";
    button.addEventListener("click", onClick);
    return button;
}

function renderUsers() {
    const query = $("userSearch").value.trim().toLocaleLowerCase();
    const showInactive = $("userShowInactive").checked;
    // 管理者は、ふだんはほかの管理者を見る必要がないので、「管理者も表示」をオンにしたときだけ表示する
    const showAdmins = $("userShowAdmins").checked;
    const filtered = users.filter((user) =>
        (showInactive || user.is_active) &&
        (showAdmins || user.role === "user") &&
        `${user.name} ${user.login_id}`.toLocaleLowerCase().includes(query));
    $("userTableCount").textContent = filtered.length;
    $("userTableBody").replaceChildren();
    $("userEmpty").classList.toggle("hidden", filtered.length > 0);
    for (const user of filtered) {
        const row = document.createElement("tr");
        if (!user.is_active) row.className = "inactive";
        const identity = document.createElement("td");
        identity.innerHTML = `<div class="user-cell"><span class="user-avatar"></span><strong></strong></div>`;
        identity.querySelector(".user-avatar").textContent = user.name.slice(0, 1);
        identity.querySelector("strong").textContent = user.name;
        const login = document.createElement("td"); login.textContent = user.login_id;
        // 管理者はポイントを使わないので表示しない
        const points = document.createElement("td");
        if (user.role === "admin") { points.className = "muted"; points.textContent = "—"; }
        else { points.className = "points"; points.textContent = `${user.task_points} pt`; }
        const status = statusCell(user.is_active);
        const actions = document.createElement("td"); actions.className = "align-right";
        // ポイントを調整できるのは、有効な一般ユーザーだけ
        if (user.role === "user" && user.is_active) {
            const adjust = document.createElement("button");
            adjust.className = "adjust-btn";
            adjust.textContent = "ポイント調整";
            adjust.addEventListener("click", () => openModal("points", user));
            actions.append(adjust);
        }
        // 非番日程は一般ユーザーだけが登録する。無効のユーザーの日程も確認・削除できるようにする
        if (user.role === "user") {
            const unavailable = document.createElement("button");
            unavailable.className = "unavailable-btn";
            unavailable.textContent = "非番日程";
            unavailable.addEventListener("click", () => openUnavailable(user));
            actions.append(unavailable);
        }
        // 管理者の有効・無効はマスター管理者が切り替えるので、一般ユーザーにだけボタンを出す
        if (user.role === "user") actions.append(toggleButton(user.is_active, () => setUserActive(user, !user.is_active)));
        row.append(identity, login, points, status, actions); $("userTableBody").append(row);
    }
    // ダッシュボードの数。一般ユーザーと管理者を分けて数える（/api/users にマスター管理者は入っていない）
    $("userCount").textContent = users.filter((user) => user.is_active && user.role === "user").length;
    $("adminCount").textContent = users.filter((user) => user.is_active && user.role === "admin").length;
}

function renderTasks() {
    const query = $("taskSearch").value.trim().toLocaleLowerCase();
    const showInactive = $("taskShowInactive").checked;
    const filtered = tasks.filter((task) =>
        (showInactive || task.is_active) && task.name.toLocaleLowerCase().includes(query));
    $("taskTableCount").textContent = filtered.length;
    $("taskTableBody").replaceChildren();
    $("taskEmpty").classList.toggle("hidden", filtered.length > 0);
    for (const task of filtered) {
        const row = document.createElement("tr");
        if (!task.is_active) row.className = "inactive";
        const name = document.createElement("td"); name.textContent = task.name;
        const points = document.createElement("td"); points.textContent = `${task.points} pt`;
        const status = statusCell(task.is_active);
        const actions = document.createElement("td"); actions.className = "align-right";
        actions.append(toggleButton(task.is_active, () => setTaskActive(task, !task.is_active)));
        row.append(name, points, status, actions); $("taskTableBody").append(row);
    }
    $("taskCount").textContent = tasks.filter((task) => task.is_active).length;
}

// 管理者の一覧（マスター管理者の画面）
function renderAdmins() {
    const query = $("adminSearch").value.trim().toLocaleLowerCase();
    const showInactive = $("adminShowInactive").checked;
    const filtered = admins.filter((admin) =>
        (showInactive || admin.is_active) &&
        `${admin.name} ${admin.login_id}`.toLocaleLowerCase().includes(query));
    $("adminTableCount").textContent = filtered.length;
    $("adminTableBody").replaceChildren();
    $("adminEmpty").classList.toggle("hidden", filtered.length > 0);
    for (const admin of filtered) {
        const row = document.createElement("tr");
        if (!admin.is_active) row.className = "inactive";
        const identity = document.createElement("td");
        identity.innerHTML = `<div class="user-cell"><span class="user-avatar"></span><strong></strong></div>`;
        identity.querySelector(".user-avatar").textContent = admin.name.slice(0, 1);
        identity.querySelector("strong").textContent = admin.name;
        const login = document.createElement("td"); login.textContent = admin.login_id;
        const actions = document.createElement("td"); actions.className = "align-right";
        const reset = document.createElement("button");
        reset.className = "adjust-btn";
        reset.textContent = "パスワード再設定";
        reset.addEventListener("click", () => openModal("adminPassword", admin));
        actions.append(reset, toggleButton(admin.is_active, () => setAdminActive(admin, !admin.is_active)));
        row.append(identity, login, statusCell(admin.is_active), actions); $("adminTableBody").append(row);
    }
}

const settingInputs = () => [...$("settingsForm").querySelectorAll("input[type=checkbox]")];

// 詳細設定のチェックボックスに、保存されている値を入れる。
// 読み込み時と保存後だけ呼ぶ（refresh で呼ぶと、保存していない変更が消えてしまうため）
function renderSettings(settings) {
    savedSettings = settings;
    for (const input of settingInputs()) {
        if (input.name in settings) input.checked = settings[input.name];
    }
    markUnsavedSettings();
}

// 保存していない変更がある項目に赤い線を付け、変更があるときだけ「設定を保存」を表示する
function markUnsavedSettings() {
    let changed = false;
    for (const input of settingInputs()) {
        const unsaved = input.checked !== savedSettings[input.name];
        input.closest(".setting-row").classList.toggle("unsaved", unsaved);
        if (unsaved) changed = true;
    }
    $("settingsActions").hidden = !changed;
}

async function refresh() {
    [users, tasks, admins] = await Promise.all([
        api("/api/users"), api("/api/tasks"), isMaster() ? api("/api/master/admins") : [],
    ]);
    renderUsers(); renderTasks(); renderAdmins();
}

function openModal(type, user = null) {
    modalType = type;
    modalUser = user;
    const labels = {
        user: ["NEW USER", "新規ユーザー", "ユーザーを登録"],
        task: ["NEW TASK", "任務を追加", "任務を登録"],
        points: ["ADJUST POINTS", "ポイントを調整", "調整する"],
        admin: ["NEW ADMIN", "管理者を追加", "管理者を登録"],
        adminPassword: ["RESET PASSWORD", "パスワードを再設定", "再設定する"],
    };
    [$("modalEyebrow").textContent, $("modalTitle").textContent, $("saveModal").textContent] = labels[type];
    const fields = $("modalFields"); fields.replaceChildren();
    const definitions = {
        user: [["name", "表示名", "text", "例: 山田 太郎"], ["login_id", "ユーザーID", "text", "ログインに使うID"], ["password", "初期パスワード", "password", "8文字以上"]],
        task: [["name", "任務名", "text", "例: 共有スペースの清掃"], ["points", "ポイント", "number", "1以上"]],
        points: [["points", "調整するポイント", "number", "例: 5（加算）、-3（減算）"], ["reason", "理由（任意）", "text", "例: 当番を代わってもらったため"]],
        admin: [["name", "表示名", "text", "例: 山田 太郎"], ["login_id", "ユーザーID", "text", "ログインに使うID"], ["password", "初期パスワード", "password", "8文字以上"]],
        adminPassword: [["password", "新しいパスワード", "password", "8文字以上"]],
    }[type];
    for (const [id, label, inputType, placeholder] of definitions) {
        const wrap = document.createElement("div"); wrap.className = "field";
        const caption = document.createElement("label"); caption.htmlFor = `field-${id}`; caption.textContent = label;
        const input = document.createElement("input"); input.id = `field-${id}`; input.name = id; input.type = inputType; input.placeholder = placeholder; input.required = true;
        if (id === "password") input.minLength = 8;
        if (id === "points") { input.min = "1"; input.step = "1"; input.value = "1"; }
        wrap.append(caption, input);
        if (id === "password") {
            const note = document.createElement("small");
            note.textContent = type === "adminPassword"
                ? `${user.name}（${user.login_id}）の新しいパスワードです。再設定すると、この管理者はすべての端末からログアウトします。`
                : "ログイン時に使用するパスワードです。";
            wrap.append(note);
        }
        if (type === "points" && id === "points") {
            // 負の数で減算する。初期値は空にして、加算か減算かを毎回入力してもらう
            input.min = "-100000"; input.max = "100000"; input.value = "";
            const note = document.createElement("small");
            note.textContent = `${user.name}（${user.login_id}）の現在のポイント: ${user.task_points} pt。正の数で加算、負の数で減算します（0 未満にはできません）。`;
            wrap.append(note);
        }
        if (id === "reason") {
            input.required = false; input.maxLength = 200;
            const note = document.createElement("small");
            note.textContent = "今後追加する記録機能のための入力欄です。現在は保存されません。";
            wrap.append(note);
        }
        fields.append(wrap);
    }
    $("formError").textContent = "";
    $("modalBackdrop").classList.remove("hidden");
    fields.querySelector("input")?.focus();
}

function closeModal() { $("modalBackdrop").classList.add("hidden"); $("modalForm").reset(); }

// ===== ユーザーの非番日程 =====
// 日時はタイムゾーンなしの日本時間（"2026-12-01T09:00:00"）。ブラウザーのタイムゾーンでずれないよう、
// マイページと同じく「UTC の Date」として読み、UTC のまま表示する
// 表示は上の formatDateTime を使う
const parseDateTime = (value) => new Date(`${value.slice(0, 19)}Z`);
// 今の日本時間（過去の日程に印を付けるため）
const nowInJapan = () => parseDateTime(new Date().toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" }).replace(" ", "T"));
// マイページと同じく、0:00 で終わる日程は前の日の 23:59 までとして見せる（"2026-12-01T23:59:00" の形で返す）
function endForDisplay(value) {
    const end = parseDateTime(value);
    if (end.getUTCHours() !== 0 || end.getUTCMinutes() !== 0) return value;
    return new Date(end.getTime() - 60 * 1000).toISOString().slice(0, 19);
}

let unavailableUser = null;  // 非番日程を表示しているユーザー

async function openUnavailable(user) {
    unavailableUser = user;
    $("unavailableTitle").textContent = `${user.name}（${user.login_id}）の非番日程`;
    $("adminUnavailableList").replaceChildren();
    $("unavailableBackdrop").classList.remove("hidden");
    await loadUnavailable(user);
}

async function loadUnavailable(user) {
    let entries;
    try { entries = await api(`/api/users/${user.id}/unavailable`); }
    catch (error) { toast(error.message, true); return; }
    // 読み込みのあいだに別のユーザーを開いていたら、古い結果は表示しない
    if (unavailableUser !== user) return;
    const now = nowInJapan();
    const list = $("adminUnavailableList");
    list.replaceChildren();
    for (const entry of entries) {
        const item = document.createElement("li");
        const start = parseDateTime(entry.start_dt);
        const status = parseDateTime(entry.end_dt) <= now ? "終了" : start < now ? "進行中" : "";
        if (status === "終了") item.className = "past";
        const label = document.createElement("span");
        label.className = "unavailable-label";
        label.textContent = `${status ? `［${status}］` : ""}${formatDateTime(entry.start_dt)} 〜 ${formatDateTime(endForDisplay(entry.end_dt))}${entry.details ? `　${entry.details}` : ""}`;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "deactivate-btn";
        remove.textContent = "削除";
        remove.addEventListener("click", () => deleteUnavailable(user, entry, label.textContent));
        const actions = document.createElement("span");
        actions.className = "unavailable-actions";
        actions.append(remove);
        item.append(label, actions);
        list.append(item);
    }
    if (!entries.length) {
        const item = document.createElement("li");
        item.textContent = "登録された日程はありません。";
        list.append(item);
    }
}

async function deleteUnavailable(user, entry, label) {
    if (!confirm(`${user.name} さんの次の非番日程を削除しますか？\n${label}\n削除すると元に戻せません。`)) return;
    try {
        await api(`/api/users/${user.id}/unavailable/${entry.id}`, { method: "DELETE" });
        toast("非番日程を削除しました");
    } catch (error) { toast(error.message, true); }
    await loadUnavailable(user);
}

function closeUnavailable() { $("unavailableBackdrop").classList.add("hidden"); unavailableUser = null; }

async function setUserActive(user, isActive) {
    if (!isActive && !confirm(`「${user.name}」を無効にしますか？\nこのユーザーはログインできなくなります。`)) return;
    try {
        await api(`/api/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ is_active: isActive }) });
        await refresh();
        toast(isActive ? "ユーザーを有効にしました" : "ユーザーを無効にしました");
    } catch (error) { toast(error.message, true); }
}

async function setAdminActive(admin, isActive) {
    if (!isActive && !confirm(`管理者「${admin.name}」を無効にしますか？\nこの管理者はログインできなくなります。`)) return;
    try {
        await api(`/api/master/admins/${admin.id}`, { method: "PATCH", body: JSON.stringify({ is_active: isActive }) });
        await refresh();
        toast(isActive ? "管理者を有効にしました" : "管理者を無効にしました");
    } catch (error) { toast(error.message, true); }
}

async function setTaskActive(task, isActive) {
    if (!isActive && !confirm(`「${task.name}」を無効にしますか？`)) return;
    try {
        await api(`/api/tasks/${task.id}`, { method: "PATCH", body: JSON.stringify({ is_active: isActive }) });
        await refresh();
        toast(isActive ? "任務を有効にしました" : "任務を無効にしました");
    } catch (error) { toast(error.message, true); }
}

document.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => showPage(button.dataset.page)));
document.querySelectorAll("[data-go]").forEach((button) => button.addEventListener("click", () => showPage(button.dataset.go)));
$("mobileMenu").addEventListener("click", () => $("sidebar").classList.toggle("open"));
$("userSearch").addEventListener("input", renderUsers);
$("taskSearch").addEventListener("input", renderTasks);
$("userShowInactive").addEventListener("change", renderUsers);
$("userShowAdmins").addEventListener("change", renderUsers);
$("taskShowInactive").addEventListener("change", renderTasks);
$("addUserBtn").addEventListener("click", () => openModal("user"));
$("addTaskBtn").addEventListener("click", () => openModal("task"));
$("adminSearch").addEventListener("input", renderAdmins);
$("adminShowInactive").addEventListener("change", renderAdmins);
$("addAdminBtn").addEventListener("click", () => openModal("admin"));
$("closeModal").addEventListener("click", closeModal);
$("cancelModal").addEventListener("click", closeModal);
$("modalBackdrop").addEventListener("click", (event) => { if (event.target === $("modalBackdrop")) closeModal(); });
$("closeUnavailable").addEventListener("click", closeUnavailable);
$("unavailableBackdrop").addEventListener("click", (event) => { if (event.target === $("unavailableBackdrop")) closeUnavailable(); });
$("modalForm").addEventListener("submit", async (event) => {
    event.preventDefault(); $("saveModal").disabled = true; $("formError").textContent = "";
    const values = Object.fromEntries(new FormData(event.currentTarget));
    if ("points" in values) values.points = Number(values.points);
    // 理由はまだ保存しないので、サーバーには送らない（記録機能を作るときに送るようにする）
    delete values.reason;
    // 送信中に別のモーダルが開かれても変わらないよう、先に決めておく
    const [path, message] = {
        user: () => ["/api/users", "ユーザーを登録しました"],
        task: () => ["/api/tasks", "任務を登録しました"],
        admin: () => ["/api/master/admins", "管理者を登録しました"],
        adminPassword: () => [`/api/master/admins/${modalUser.id}/password`, `${modalUser.name} さんのパスワードを再設定しました`],
        points: () => [
            `/api/users/${modalUser.id}/points`,
            values.points > 0
                ? `${modalUser.name} さんに ${values.points} pt を加算しました`
                : `${modalUser.name} さんから ${-values.points} pt を減算しました`,
        ],
    }[modalType]();
    try {
        await api(path, { method: "POST", body: JSON.stringify(values) });
        closeModal(); await refresh(); toast(message);
    } catch (error) { $("formError").textContent = error.message; }
    finally { $("saveModal").disabled = false; }
});
$("settingsForm").addEventListener("change", () => {
    $("settingsMessage").hidden = true;
    markUnsavedSettings();
});
$("settingsForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const message = $("settingsMessage");
    message.hidden = true;
    $("saveSettings").disabled = true;
    // チェックボックスは、オフだと FormData に入らないので、1 つずつ読む
    const values = Object.fromEntries(
        [...form.querySelectorAll("input[type=checkbox]")].map((input) => [input.name, input.checked]));
    try {
        renderSettings(await api("/api/settings", { method: "PUT", body: JSON.stringify(values) }));
        message.textContent = "✓ 設定を保存しました。";
        message.classList.remove("error"); message.classList.add("success");
    } catch (error) {
        message.textContent = error.message;
        message.classList.remove("success"); message.classList.add("error");
    } finally {
        message.hidden = false;
        $("saveSettings").disabled = false;
    }
});
$("passwordForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    // event.currentTarget は最初の await のあと null になるので、先に変数へ入れておく
    const form = event.currentTarget;
    const button = form.querySelector("button[type=submit]");
    const message = $("passwordMessage");
    message.hidden = true;
    button.disabled = true;
    try {
        await api("/api/me/password", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(form))) });
        form.reset();
        message.textContent = "✓ パスワードを変更しました。ほかの端末やブラウザーからはログアウトしました。次回のログインから新しいパスワードをお使いください。";
        message.classList.remove("error"); message.classList.add("success");
    } catch (error) {
        message.textContent = error.message;
        message.classList.remove("success"); message.classList.add("error");
    } finally {
        message.hidden = false;
        button.disabled = false;
    }
});
$("logoutButton").addEventListener("click", async () => { await fetch("/api/logout", { method: "POST" }); location.replace("/"); });

async function initialize() {
    try {
        const response = await fetch("/api/me");
        if (!response.ok) { location.replace("/"); return; }
        me = await response.json();
        if (me.role !== "admin" && !isMaster()) { location.replace("/home.html"); return; }
        if (isMaster()) {
            // マスター管理者は、管理者と同じ画面に「管理者の管理」が加わる
            document.querySelector('.nav-item[data-page="admins"]').hidden = false;
            document.querySelector(".brand strong").textContent = "マスター管理コンソール";
            document.querySelector(".brand small").textContent = "MASTER ADMIN PANEL";
            document.querySelector(".admin-pill").lastChild.textContent = " マスター管理者モード";
            document.querySelector(".breadcrumb").firstChild.textContent = "マスター管理者 ";
        }
        document.querySelector(".admin-card strong").textContent = me.name;
        document.querySelector(".admin-card small").textContent = me.login_id;
        $("previousLogin").textContent = me.previous_login_dt ? formatDateTime(me.previous_login_dt) : "初めてのログインです";
        $("today").textContent = new Date().toLocaleDateString("ja-JP", { timeZone: "Asia/Tokyo", year: "numeric", month: "long", day: "numeric", weekday: "short" });
        const [settings] = await Promise.all([api("/api/settings"), refresh()]);
        renderSettings(settings);
        document.querySelector("#page-dashboard").classList.add("active");
        const initial = location.hash.slice(1);
        if (initial in PAGES && (initial !== "admins" || isMaster())) showPage(initial);
    } catch (error) { toast(error.message, true); }
}
initialize();
