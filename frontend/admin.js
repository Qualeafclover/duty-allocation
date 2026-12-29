const $ = (id) => document.getElementById(id);
let me = null;
let users = [];
let tasks = [];
let admins = [];  // マスター管理者のときだけ読み込む
let periods = [];  // 期間。それぞれに抽選（raffles）と任務（task_sets）が入っている
let selectedPeriodId = null;  // 「詳細」で抽選と任務を表示している期間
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

const PAGES = { dashboard: "ダッシュボード", users: "ユーザー管理", tasks: "任務種類の管理", periods: "期間の管理", results: "抽選の結果", forced: "強制割り当ての結果", timeline: "非番タイムライン", logs: "記録", settings: "詳細設定", admins: "管理者の管理", account: "アカウント設定" };
const isMaster = () => me?.role === "master";

// 引数は、抽選の結果のページで開く抽選の ID、強制割り当ての結果のページで開く期間の ID（省くと、選んでいたもの）
function showPage(page, argument) {
    document.querySelectorAll(".page").forEach((node) => node.classList.toggle("active", node.id === `page-${page}`));
    document.querySelectorAll(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.page === page));
    $("breadcrumbCurrent").textContent = PAGES[page];
    history.replaceState(null, "", `#${page}`);
    $("sidebar").classList.remove("open");
    // 開くたびに読み込み直して、最新の日程を見せる
    if (page === "timeline") unavailableTimeline.refresh();
    // 開いている間に結果が出ることがあるので、開くたびに読み込み直す
    if (page === "results") raffleResults.open(argument);
    if (page === "forced") forcedResults.open(argument);
    // 開いている間に記録が増えるので、開くたびに読み込み直す
    if (page === "logs") logs.open();
    // 抽選の状態や、担当が決まった人数は変わるので、開くたびに読み込み直す
    if (page === "periods") refreshPeriods();
}

// アドレスの #ページ名（#results=12 なら、抽選の結果のページで抽選 12 を開く）。開けないページなら null
function pageFromHash() {
    const [name, argument] = location.hash.slice(1).split("=");
    return name in PAGES && (name !== "admins" || isMaster()) ? [name, argument] : null;
}

// 抽選の一覧の「結果を見る」のリンク（#results=12）などで、アドレスが変わったとき
window.addEventListener("hashchange", () => {
    const page = pageFromHash();
    if (page) showPage(...page);
});

const unavailableTimeline = createUnavailableTimeline($("unavailableTimeline"));
const raffleResults = createRaffleResults($("raffleResults"));
const forcedResults = createForcedResults($("forcedResults"));
const logs = createLogs($("logs"));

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

// 期間の一覧。新しい期間が上
function renderPeriods() {
    $("periodTableCount").textContent = periods.length;
    $("periodTableBody").replaceChildren();
    $("periodEmpty").classList.toggle("hidden", periods.length > 0);
    for (const period of periods) {
        const row = document.createElement("tr");
        if (period.id === selectedPeriodId) row.className = "selected";
        const name = document.createElement("td"); name.textContent = period.name;
        const range = document.createElement("td"); range.textContent = formatRange(period);
        const raffles = document.createElement("td"); raffles.textContent = `${period.raffles.length} 回`;
        const taskSets = document.createElement("td"); taskSets.textContent = `${period.task_sets.length} 件`;
        const actions = document.createElement("td"); actions.className = "align-right";
        const detail = document.createElement("button");
        detail.className = "adjust-btn detail-btn";
        detail.textContent = "詳細";
        detail.addEventListener("click", () => { selectedPeriodId = period.id; renderPeriods(); });
        actions.append(detail);
        row.append(name, range, raffles, taskSets, actions); $("periodTableBody").append(row);
    }
    renderPeriodDetail();
}

// 選んだ期間の抽選と任務
// 抽選の結果の列。結果が出ていれば「抽選の結果」のページへのリンク、まだなら今の状態
// （一般ユーザーの「任務の応募」と同じく、前の抽選の結果を待っているあいだは、受付の期間の中でも応募できない）
function raffleResultCell(raffle) {
    const td = document.createElement("td");
    if (raffle.drawn_dt) {
        const link = document.createElement("a");
        link.className = "results-link";
        link.href = `#results=${raffle.id}`;
        link.textContent = "結果を見る";
        td.append(link);
        return td;
    }
    const now = nowInJapan();
    if (now < parseDateTime(raffle.start_dt)) td.textContent = "受付前";
    else if (now >= parseDateTime(raffle.end_dt)) td.textContent = "結果待ち";
    else td.textContent = raffle.waiting_for_previous ? "前の抽選の結果待ち（まだ応募できません）" : "受付中";
    return td;
}

// 強制割り当ての状態。終わっていれば「強制割り当ての結果」のページへのリンクと、埋まらなかった枠の数
function renderForcedState(period) {
    const node = $("periodForced");
    node.replaceChildren();
    if (period.forced_dt) {
        const unfilled = period.task_sets.reduce((sum, taskSet) => sum + Math.max(taskSet.manpower_need - taskSet.held, 0), 0);
        node.append(`${formatDateTime(parseDateTime(period.forced_dt))} に割り当てました。`);
        const note = document.createElement("span");
        note.textContent = unfilled ? `埋まらなかった枠が ${unfilled} あります。` : "すべての枠が埋まりました。";
        if (unfilled) note.className = "unfilled";
        const link = document.createElement("a");
        link.className = "results-link forced-link";
        link.href = `#forced=${period.id}`;
        link.textContent = "結果を見る";
        node.append(note, link);
    } else if (nowInJapan() < parseDateTime(period.end_dt)) {
        node.textContent = `期間の終わり（${formatDateTime(parseDateTime(period.end_dt))}）のあとに割り当てます。`;
    } else if (period.raffles.some((raffle) => !raffle.drawn_dt)) {
        node.textContent = "抽選の結果がすべて出るのを待っています。";
    } else if (!period.has_randomness) {
        node.textContent = `期間の乱数（drand のラウンド ${period.round_number ?? "—"}）を待っています。`;
    } else {
        node.textContent = "まもなく割り当てます。";
    }
}

// 強制割り当てを終えた期間の、任務の人数の列（担当が決まった人数と、埋まらなかった枠）
function forcedPeopleCell(taskSet) {
    const td = document.createElement("td");
    td.className = "application-people";
    const remaining = taskSet.manpower_need - taskSet.held;
    const main = document.createElement("span");
    main.textContent = remaining > 0 ? `埋まらなかった ${remaining} 人` : `${taskSet.manpower_need} 人（全員決定）`;
    if (remaining > 0) td.classList.add("full");
    const note = document.createElement("small");
    note.textContent = `必要な人数 ${taskSet.manpower_need} 人のうち ${taskSet.held} 人決定`;
    td.append(main, note);
    return td;
}

function renderPeriodDetail() {
    const period = periods.find((item) => item.id === selectedPeriodId);
    $("periodDetail").hidden = !period;
    if (!period) return;
    $("periodDetailTitle").textContent = period.name;
    $("periodDetailRange").textContent = `申し込み期間: ${formatRange(period)}`;
    // 期間が始まったら、抽選と任務は追加できない（サーバーでも断る）
    const started = parseDateTime(period.start_dt) <= nowInJapan();
    $("periodLocked").hidden = !started;
    $("addRaffleBtn").hidden = started;
    $("addTaskSetBtn").hidden = started;
    const cell = (text) => { const td = document.createElement("td"); td.textContent = text; return td; };
    $("raffleTableBody").replaceChildren(...period.raffles.map((raffle) => {
        const row = document.createElement("tr");
        // 画面と API から作った抽選には、必ず drand のラウンドがある。データベースに直接入れた抽選（テストなど）には
        // ないことがあるので、そのときは「—」にする（ここで止まると、任務の一覧やスケジュールが表示されなくなる）
        const avail = raffle.avail_dt ? formatDateTime(parseDateTime(raffle.avail_dt)) : "—";
        row.append(cell(formatRange(raffle)), cell(raffle.round_number ?? "—"), cell(avail), raffleResultCell(raffle));
        return row;
    }));
    $("raffleEmpty").classList.toggle("hidden", period.raffles.length > 0);
    renderForcedState(period);
    $("taskSetTableBody").replaceChildren(...period.task_sets.map((taskSet) => {
        const row = document.createElement("tr");
        const actions = cell("");
        actions.className = "align-right";
        // 期間が始まる前だけ、任務を削除できる（サーバーでも確かめる）
        if (!started) {
            const remove = document.createElement("button");
            remove.className = "deactivate-btn delete-task-set-btn";
            remove.textContent = "削除";
            remove.addEventListener("click", () => deleteTaskSet(period, taskSet));
            actions.append(remove);
        } else {
            actions.classList.add("muted");
            actions.textContent = "—";
        }
        // 人数は、一般ユーザーの画面と同じ表示（applications.js の taskPeopleCell）。強制割り当てのあとは、埋まらなかった枠
        const people = period.forced_dt ? forcedPeopleCell(taskSet) : taskPeopleCell(taskSet, savedSettings.allow_withdrawal !== false);
        row.append(cell(taskSet.task_name), cell(formatRange(taskSet)), people, actions);
        return row;
    }));
    $("taskSetEmpty").classList.toggle("hidden", period.task_sets.length > 0);
    renderPeriodSchedule($("periodSchedule"), period);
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

async function refreshPeriods() {
    try {
        periods = await api("/api/periods");
        renderPeriods();
    } catch {
        // 読み込めなければ、前の一覧のまま（ほかの操作のエラー表示に任せる）
    }
}

async function refresh() {
    [users, tasks, admins, periods] = await Promise.all([
        api("/api/users"), api("/api/tasks"), isMaster() ? api("/api/master/admins") : [], api("/api/periods"),
    ]);
    renderUsers(); renderTasks(); renderAdmins(); renderPeriods();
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
        period: ["NEW PERIOD", "期間を追加", "期間を登録"],
        raffle: ["NEW RAFFLE", "抽選を追加", "抽選を登録"],
        taskSet: ["NEW TASK", "任務を追加", "任務を登録"],
    };
    [$("modalEyebrow").textContent, $("modalTitle").textContent, $("saveModal").textContent] = labels[type];
    const fields = $("modalFields"); fields.replaceChildren();
    const definitions = {
        user: [["name", "表示名", "text", "例: 山田 太郎"], ["login_id", "ユーザーID", "text", "ログインに使うID"], ["password", "初期パスワード", "password", "8文字以上"]],
        task: [["name", "任務名", "text", "例: 共有スペースの清掃"], ["points", "ポイント", "number", "1以上"]],
        points: [["points", "調整するポイント", "number", "例: 5（加算）、-3（減算）"], ["reason", "理由（任意）", "text", "例: 当番を代わってもらったため"]],
        admin: [["name", "表示名", "text", "例: 山田 太郎"], ["login_id", "ユーザーID", "text", "ログインに使うID"], ["password", "初期パスワード", "password", "8文字以上"]],
        adminPassword: [["password", "新しいパスワード", "password", "8文字以上"]],
        // 日時は日付と時刻に分けて入力する。4 つ目は時刻の初期値（開始は 00:00、終了は 23:59）
        period: [["name", "期間名", "text", "例: 12月第2週の申し込み"], ["start_dt", "申し込みの開始日時", "datetime", "00:00"], ["end_dt", "申し込みの終了日時", "datetime", "23:59"]],
        raffle: [["start_dt", "受付の開始日時", "datetime", "00:00"], ["end_dt", "受付の終了日時", "datetime", "23:59"]],
        taskSet: [["task_type_id", "任務の種類", "select", ""], ["manpower_need", "必要な人数", "number", "1以上"], ["start_dt", "開始日時", "datetime", "00:00"], ["end_dt", "終了日時", "datetime", "23:59"]],
    }[type];
    const period = periods.find((item) => item.id === selectedPeriodId);
    // 文字数の上限。サーバー（backend の各 API の max_length）と同じ数にしておく。
    // これより長くは入力できないようにし、項目名に上限を、入力欄の下に今の文字数を出す
    const maxLengths = { name: type === "task" ? 150 : 100, login_id: 100, password: 200, reason: 200 };
    for (const [id, label, inputType, placeholder] of definitions) {
        const wrap = document.createElement("div"); wrap.className = "field";
        const caption = document.createElement("label"); caption.htmlFor = `field-${id}`; caption.textContent = label;
        const input = document.createElement(inputType === "select" ? "select" : "input");
        input.id = `field-${id}`; input.name = id; input.required = true;
        let control = input;
        if (inputType === "datetime") {
            // 日付（field-start_dt）と時刻（field-start_dt-time）。送るときに 1 つにまとめる
            input.type = "date"; input.name = `${id}_date`;
            const time = document.createElement("input");
            time.type = "time"; time.id = `field-${id}-time`; time.name = `${id}_time`; time.value = placeholder; time.required = true;
            time.setAttribute("aria-label", `${label}（時刻）`);
            control = document.createElement("div"); control.className = "datetime-pair";
            control.append(input, time);
        } else if (inputType === "select") {
            // 任務の種類は、有効なものだけ選べる
            const active = tasks.filter((task) => task.is_active);
            input.replaceChildren(...active.map((task) => new Option(`${task.name}（${task.points} pt）`, task.id)));
            if (!active.length) input.append(new Option("有効な任務の種類がありません", ""));
        } else { input.type = inputType; input.placeholder = placeholder; }
        if (id === "manpower_need") { input.min = "1"; input.step = "1"; input.value = "1"; }
        if (id === "password") input.minLength = 8;
        const maxLength = inputType === "number" ? undefined : maxLengths[id];
        if (maxLength) {
            input.maxLength = maxLength;
            // 「理由（任意）」は「理由（任意・200文字まで）」にする（マイページの公開メモと同じ書き方）
            caption.textContent = label.endsWith("（任意）")
                ? label.replace("（任意）", `（任意・${maxLength}文字まで）`) : `${label}（${maxLength}文字まで）`;
            if (id === "password") input.placeholder = `8〜${maxLength}文字`;
        }
        if (id === "points") { input.min = "1"; input.step = "1"; input.value = "1"; }
        wrap.append(caption, control);
        // パスワード以外は、今の文字数を「12 / 100」の形で出す。上限に達したら赤くする
        if (maxLength && id !== "password") {
            const count = document.createElement("small"); count.className = "char-count";
            const update = () => {
                count.textContent = `${input.value.length} / ${maxLength}`;
                count.classList.toggle("full", input.value.length >= maxLength);
            };
            input.addEventListener("input", update); update();
            wrap.append(count);
        }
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
        if (type === "raffle" && id === "end_dt") {
            const note = document.createElement("small");
            note.textContent = `期間（${formatRange(period)}）の中で、ほかの抽選と重ならないようにします。終了日時のあとに最初に公開される drand の乱数を使います。`;
            wrap.append(note);
        }
        if (type === "period" && id === "start_dt") {
            const note = document.createElement("small");
            note.textContent = "期間が始まると、抽選と任務は追加できなくなります。始まる前に、すべて登録してください。";
            wrap.append(note);
        }
        if (type === "taskSet" && id === "start_dt") {
            const note = document.createElement("small");
            note.textContent = `期間が終わったあと（${formatDateTime(parseDateTime(period.end_dt))} 以降）に始まるようにします。`
                + "期間が終わってから、最後の抽選の結果と強制割り当てが決まるまで少し時間がかかります。"
                + "結果をメンバーに知らせる時間も考えて、期間の終わりの直後に始めるのはおすすめしません。";
            wrap.append(note);
        }
        if (id === "end_dt") {
            const note = document.createElement("small");
            note.textContent = "終了時刻の 23:59 は、その日の終わり（次の日の 0:00）までとして登録します。";
            wrap.append(note);
        }
        if (id === "reason") {
            input.required = false;
            const note = document.createElement("small");
            note.textContent = "今後追加する記録機能のための入力欄です。現在は保存されません。";
            wrap.append(note);
        }
        fields.append(wrap);
    }
    // 開始日を選んだら、終了日が空か開始日より前のときは、同じ日にする
    $("field-start_dt")?.addEventListener("change", (event) => {
        const endDate = $("field-end_dt");
        if (!endDate.value || endDate.value < event.target.value) endDate.value = event.target.value;
    });
    $("formError").textContent = "";
    $("modalBackdrop").classList.remove("hidden");
    fields.querySelector("input, select")?.focus();
}

function closeModal() { $("modalBackdrop").classList.add("hidden"); $("modalForm").reset(); }

// ===== ユーザーの非番日程 =====
// 日時の関数（parseDateTime、formatEntry、nowInJapan など）は /dates.js にある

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
        label.textContent = `${status ? `［${status}］` : ""}${formatEntry(entry)}`;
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

async function deleteTaskSet(period, taskSet) {
    if (!confirm(`「${taskSet.task_name}」（${formatRange(taskSet)}、${taskSet.manpower_need} 人）を削除しますか？\n削除すると元に戻せません。`)) return;
    try {
        await api(`/api/periods/${period.id}/task_sets/${taskSet.id}`, { method: "DELETE" });
        await refresh();
        toast("任務を削除しました");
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
$("addPeriodBtn").addEventListener("click", () => openModal("period"));
$("addRaffleBtn").addEventListener("click", () => openModal("raffle"));
$("addTaskSetBtn").addEventListener("click", () => openModal("taskSet"));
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
    for (const key of ["points", "task_type_id", "manpower_need"]) {
        if (key in values) values[key] = Number(values[key]);
    }
    // 日付と時刻を、タイムゾーンなしの日本時間 "2026-12-01T09:00:00" の形にまとめて送る。
    // 終了時刻の 23:59 は「その日の終わりまで」とみなし、次の日の 0:00 にする（dates.js の endForSaving）
    for (const key of ["start_dt", "end_dt"]) {
        if (!(`${key}_date` in values)) continue;
        const date = values[`${key}_date`], time = values[`${key}_time`];
        values[key] = toDateTimeValue(key === "end_dt" ? endForSaving(date, time) : parseDateTime(`${date}T${time}:00`));
        delete values[`${key}_date`]; delete values[`${key}_time`];
    }
    // 送信中に別のモーダルが開かれても変わらないよう、先に決めておく
    const [path, message] = {
        user: () => ["/api/users", "ユーザーを登録しました"],
        task: () => ["/api/tasks", "任務を登録しました"],
        period: () => ["/api/periods", "期間を登録しました"],
        raffle: () => [`/api/periods/${selectedPeriodId}/raffles`, "抽選を登録しました"],
        taskSet: () => [`/api/periods/${selectedPeriodId}/task_sets`, "任務を登録しました"],
        admin: () => ["/api/master/admins", "管理者を登録しました"],
        adminPassword: () => [`/api/master/admins/${modalUser.id}/password`, `${modalUser.name} さんのパスワードを再設定しました`],
        points: () => [
            `/api/users/${modalUser.id}/points`,
            values.points > 0
                ? `${modalUser.name} さんに ${values.points} pt を加算しました`
                : `${modalUser.name} さんから ${-values.points} pt を減算しました`,
        ],
    }[modalType]();
    const type = modalType;
    try {
        const created = await api(path, { method: "POST", body: JSON.stringify(values) });
        // 登録した期間の詳細を表示して、続けて抽選と任務を登録できるようにする
        if (type === "period") selectedPeriodId = created.id;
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
        // デモ用の時計を使っていれば、その時刻（nowInJapan()）が分かってから表示する
        await demoClockReady;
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
        $("previousLogin").textContent = me.previous_login_dt ? formatDateTime(parseDateTime(me.previous_login_dt)) : "初めてのログインです";
        $("today").textContent = nowInJapan().toLocaleDateString("ja-JP", { timeZone: "UTC", year: "numeric", month: "long", day: "numeric", weekday: "short" });
        const [settings] = await Promise.all([api("/api/settings"), refresh()]);
        renderSettings(settings);
        document.querySelector("#page-dashboard").classList.add("active");
        const initial = pageFromHash();
        if (initial) showPage(...initial);
    } catch (error) { toast(error.message, true); }
}
initialize();
