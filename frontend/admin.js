const $ = (id) => document.getElementById(id);
let me = null;
let users = [];
let tasks = [];
let raffleSets = [];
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

function showPage(page) {
    document.querySelectorAll(".page").forEach((node) => node.classList.toggle("active", node.id === `page-${page}`));
    document.querySelectorAll(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.page === page));
    const labels = { dashboard: "ダッシュボード", users: "ユーザー管理", tasks: "任務種類の管理", raffle: "抽選" };
    $("breadcrumbCurrent").textContent = labels[page];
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
    const filtered = users.filter((user) =>
        (showInactive || user.is_active) &&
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
        // 自分自身は無効にできないので、ボタンを出さない
        if (user.id !== me.id) actions.append(toggleButton(user.is_active, () => setUserActive(user, !user.is_active)));
        row.append(identity, login, points, status, actions); $("userTableBody").append(row);
    }
    $("userCount").textContent = users.filter((user) => user.is_active).length;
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

async function refresh() {
    [users, tasks, raffleSets] = await Promise.all([api("/api/users"), api("/api/tasks"), api("/api/raffle/sets")]);
    renderUsers(); renderTasks(); renderRaffleSets();
}

// --- 抽選 ---

// API の日時はタイムゾーンなしの日本時間（例: 2026-12-07T00:00:00）。
// new Date() で読むとブラウザーのタイムゾーンで解釈されるので、文字列のまま分解する
function splitDateTime(value) {
    const [date, time] = value.split("T");
    const [year, month, day] = date.split("-").map(Number);
    return { year, month, day, time: time.slice(0, 5) };
}

const pad = (n) => String(n).padStart(2, "0");

// 期間は [開始, 終了) なので、両端が 0:00 なら終わりの日を含む形（終了の前日まで）で表示する
function formatRange(start, end) {
    const s = splitDateTime(start), e = splitDateTime(end);
    if (s.time === "00:00" && e.time === "00:00") {
        const last = new Date(Date.UTC(e.year, e.month - 1, e.day - 1));
        return `${s.year}/${pad(s.month)}/${pad(s.day)}〜${pad(last.getUTCMonth() + 1)}/${pad(last.getUTCDate())}`;
    }
    return `${s.year}/${pad(s.month)}/${pad(s.day)} ${s.time}〜${pad(e.month)}/${pad(e.day)} ${e.time}`;
}

function renderRaffleSets() {
    const select = $("raffleSet");
    const selected = select.value;
    select.replaceChildren();
    raffleSets.forEach((set, index) => {
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = `${set.task_type_name}（受付 ${formatRange(set.start_dt, set.end_dt)}・全${set.round_count}回）`;
        select.append(option);
    });
    if (selected && Number(selected) < raffleSets.length) select.value = selected;
    const empty = raffleSets.length === 0;
    $("raffleForm").classList.toggle("hidden", empty);
    $("raffleEmpty").classList.toggle("hidden", !empty);
}

const EXCLUDE_REASONS = { unavailable: "都合の悪い期間と重なる", already_won: "前の回で当選済み" };

function badge(className, label) {
    const span = document.createElement("span");
    span.className = `status-badge ${className}`;
    span.textContent = label;
    return span;
}

function raffleRow(person, rank, resultBadge) {
    const row = document.createElement("tr");
    const cells = [rank, person.name, person.login_id, `${person.task_points} pt`].map((text) => {
        const cell = document.createElement("td"); cell.textContent = text; return cell;
    });
    cells[3].className = "points";
    const result = document.createElement("td"); result.append(resultBadge);
    row.append(...cells, result);
    return row;
}

function renderRaffleResult(result) {
    const container = $("raffleResult");
    container.replaceChildren();
    const summary = document.createElement("p");
    summary.className = "raffle-summary";
    summary.innerHTML = "<strong></strong>（受付 <span></span>）　乱数シード: <strong></strong>";
    const [name, seed] = summary.querySelectorAll("strong");
    name.textContent = result.task_type_name;
    summary.querySelector("span").textContent = formatRange(result.start_dt, result.end_dt);
    seed.textContent = result.seed;
    container.append(summary);

    result.rounds.forEach((round) => {
        const card = document.createElement("div");
        card.className = "content-card raffle-round";
        const toolbar = document.createElement("div");
        toolbar.className = "table-toolbar";
        toolbar.innerHTML = "<div><h2><span></span><small></small></h2><p></p></div>";
        toolbar.querySelector("h2 span").textContent = round.period_name;
        toolbar.querySelector("h2 small").textContent = formatRange(round.start_dt, round.end_dt);
        toolbar.querySelector("p").textContent = round.skipped
            ? `募集 ${round.manpower_need} 人`
            : `募集 ${round.manpower_need} 人・当選 ${round.winners.length} 人` + (round.shortage ? `（${round.shortage} 人不足）` : "");
        card.append(toolbar);

        if (round.skipped) {
            const warning = document.createElement("p");
            warning.className = "raffle-warning";
            warning.textContent = "この回の期間が受付期間からはみ出しているため、抽選していません。";
            card.append(warning);
            container.append(card);
            return;
        }

        const winnerIds = new Set(round.winners.map((w) => w.id));
        const scroll = document.createElement("div"); scroll.className = "table-scroll";
        const table = document.createElement("table");
        table.innerHTML = "<thead><tr><th>順位</th><th>ユーザー</th><th>ユーザーID</th><th>ポイント</th><th>結果</th></tr></thead><tbody></tbody>";
        const body = table.querySelector("tbody");
        round.candidates.forEach((person, index) => {
            const won = winnerIds.has(person.id);
            body.append(raffleRow(person, index + 1, badge(won ? "won" : "lost", won ? "当選" : "落選")));
        });
        round.excluded.forEach((person) => {
            body.append(raffleRow(person, "—", badge("excluded", `除外: ${EXCLUDE_REASONS[person.reason] ?? person.reason}`)));
        });
        if (round.candidates.length + round.excluded.length === 0) {
            body.innerHTML = '<tr><td colspan="5" class="muted">応募者がいません</td></tr>';
        }
        scroll.append(table); card.append(scroll); container.append(card);
    });
}

function openModal(type, user = null) {
    modalType = type;
    modalUser = user;
    const labels = {
        user: ["NEW USER", "新規ユーザー", "ユーザーを登録"],
        task: ["NEW TASK", "任務を追加", "任務を登録"],
        points: ["ADJUST POINTS", "ポイントを調整", "調整する"],
    };
    [$("modalEyebrow").textContent, $("modalTitle").textContent, $("saveModal").textContent] = labels[type];
    const fields = $("modalFields"); fields.replaceChildren();
    const definitions = {
        user: [["name", "表示名", "text", "例: 山田 太郎"], ["login_id", "ユーザーID", "text", "ログインに使うID"], ["password", "初期パスワード", "password", "8文字以上"]],
        task: [["name", "任務名", "text", "例: 共有スペースの清掃"], ["points", "ポイント", "number", "1以上"]],
        points: [["points", "調整するポイント", "number", "例: 5（加算）、-3（減算）"], ["reason", "理由（任意）", "text", "例: 当番を代わってもらったため"]],
    }[type];
    for (const [id, label, inputType, placeholder] of definitions) {
        const wrap = document.createElement("div"); wrap.className = "field";
        const caption = document.createElement("label"); caption.htmlFor = `field-${id}`; caption.textContent = label;
        const input = document.createElement("input"); input.id = `field-${id}`; input.name = id; input.type = inputType; input.placeholder = placeholder; input.required = true;
        if (id === "password") input.minLength = 8;
        if (id === "points") { input.min = "1"; input.step = "1"; input.value = "1"; }
        wrap.append(caption, input);
        if (id === "password") { const note = document.createElement("small"); note.textContent = "ログイン時に使用するパスワードです。"; wrap.append(note); }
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

async function setUserActive(user, isActive) {
    if (!isActive && !confirm(`「${user.name}」を無効にしますか？\nこのユーザーはログインできなくなります。`)) return;
    try {
        await api(`/api/users/${user.id}`, { method: "PATCH", body: JSON.stringify({ is_active: isActive }) });
        await refresh();
        toast(isActive ? "ユーザーを有効にしました" : "ユーザーを無効にしました");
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
$("taskShowInactive").addEventListener("change", renderTasks);
$("addUserBtn").addEventListener("click", () => openModal("user"));
$("addTaskBtn").addEventListener("click", () => openModal("task"));
$("closeModal").addEventListener("click", closeModal);
$("cancelModal").addEventListener("click", closeModal);
$("modalBackdrop").addEventListener("click", (event) => { if (event.target === $("modalBackdrop")) closeModal(); });
$("modalForm").addEventListener("submit", async (event) => {
    event.preventDefault(); $("saveModal").disabled = true; $("formError").textContent = "";
    const values = Object.fromEntries(new FormData(event.currentTarget));
    if (modalType !== "user") values.points = Number(values.points);
    // 理由はまだ保存しないので、サーバーには送らない（記録機能を作るときに送るようにする）
    delete values.reason;
    // 送信中に別のモーダルが開かれても変わらないよう、先に決めておく
    const [path, message] = {
        user: () => ["/api/users", "ユーザーを登録しました"],
        task: () => ["/api/tasks", "任務を登録しました"],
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
$("raffleForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const set = raffleSets[Number($("raffleSet").value)];
    if (!set) return;
    const seedText = $("raffleSeed").value.trim();
    const body = { task_type_id: set.task_type_id, start_dt: set.start_dt, end_dt: set.end_dt };
    if (seedText !== "") body.seed = Number(seedText);
    $("raffleButton").disabled = true;
    try {
        renderRaffleResult(await api("/api/raffle/draw", { method: "POST", body: JSON.stringify(body) }));
    } catch (error) { toast(error.message, true); }
    finally { $("raffleButton").disabled = false; }
});
$("logoutButton").addEventListener("click", async () => { await fetch("/api/logout", { method: "POST" }); location.replace("/"); });

async function initialize() {
    try {
        const response = await fetch("/api/me");
        if (!response.ok) { location.replace("/"); return; }
        me = await response.json();
        if (me.role !== "admin") { location.replace("/home.html"); return; }
        document.querySelector(".admin-card strong").textContent = me.name;
        document.querySelector(".admin-card small").textContent = me.login_id;
        $("today").textContent = new Date().toLocaleDateString("ja-JP", { timeZone: "Asia/Tokyo", year: "numeric", month: "long", day: "numeric", weekday: "short" });
        await refresh();
        document.querySelector("#page-dashboard").classList.add("active");
        const initial = location.hash.slice(1);
        if (["dashboard", "users", "tasks", "raffle"].includes(initial)) showPage(initial);
    } catch (error) { toast(error.message, true); }
}
initialize();
