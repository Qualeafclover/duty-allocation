// 記録。管理者の操作（ポイントの調整、アカウントや任務の種類の作成と有効・無効）と、drand の乱数についての記録を、
// 新しい順に見せる部品（API は backend/app/routers/logs.py の GET /api/logs。docs/database.md の「記録」）。
// ログインしている人なら誰でも、同じ内容を見られる。マイページ（home.html）と管理者画面（admin.html）の「記録」のページで使う。
// /dates.js を先に読み込む
//
//   const logs = createLogs(要素);
//   logs.open();  // ページを開くたびに呼ぶ。新しい記録から読み込み直す

// 記録の種類（log.event_name）の表示名。知らない種類は、そのまま出す
const LOG_EVENTS = {
    points_adjusted: "ポイントの調整",
    account_created: "アカウントの作成",
    account_activated: "アカウントを有効に",
    account_deactivated: "アカウントを無効に",
    task_type_created: "任務の種類の作成",
    task_type_activated: "任務の種類を有効に",
    task_type_deactivated: "任務の種類を無効に",
    drand_unreachable: "drand から取得できない",
    drand_recovered: "drand から取得できた",
    demo_randomness: "デモ用の乱数",
};

function createLogs(root) {
    const element = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    };
    const message = element("p", "form-message error");
    message.setAttribute("role", "alert");
    message.hidden = true;
    const content = element("div", "logs-content");
    const more = element("button", "secondary-btn logs-more", "もっと見る");
    more.type = "button";
    more.hidden = true;
    root.classList.add("logs");
    root.replaceChildren(message, content, more);

    let requestCount = 0;  // 古い読み込みの結果で、新しい表示を上書きしないため
    let oldestId = null;  // 表示している一番古い記録の ID（「もっと見る」で、これより古いものを読む）
    let rows = null;  // 表の tbody

    const showMessage = (text) => {
        message.textContent = text;
        message.hidden = !text;
    };

    async function load(beforeId) {
        const response = await fetch(beforeId ? `/api/logs?before_id=${beforeId}` : "/api/logs");
        if (response.status === 401) {
            location.replace("/");
            throw new Error("ログインしてください");
        }
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "記録を読み込めませんでした");
        return body;
    }

    function row(entry) {
        const tr = element("tr");
        tr.dataset.logId = entry.id;
        tr.dataset.event = entry.event_name;
        tr.append(element("td", "log-dt", formatDateTime(parseDateTime(entry.log_dt))),
            element("td", "log-event", LOG_EVENTS[entry.event_name] ?? entry.event_name),
            element("td", "log-details", entry.details ?? ""));
        return tr;
    }

    function addPage(page) {
        rows.append(...page.entries.map(row));
        if (page.entries.length) oldestId = page.entries[page.entries.length - 1].id;
        more.hidden = !page.more;
    }

    function render(page) {
        if (page.entries.length === 0) {
            const empty = element("div", "content-card empty-state");
            empty.append(element("div", "", "✎"), element("strong", "", "まだ記録はありません"),
                element("p", "", "管理者がポイントを調整したり、アカウントや任務の種類を作ったり、有効・無効を切り替えたりすると、ここに記録されます。"));
            content.replaceChildren(empty);
            more.hidden = true;
            return;
        }
        const card = element("article", "content-card");
        const table = element("table", "logs-table");
        table.innerHTML = "<thead><tr><th>日時</th><th>種類</th><th>内容</th></tr></thead>";
        rows = element("tbody");
        table.append(rows);
        const scroll = element("div", "table-scroll");
        scroll.append(table);
        card.append(scroll);
        content.replaceChildren(card);
        addPage(page);
    }

    async function open() {
        const count = ++requestCount;
        showMessage("");
        try {
            const page = await load(null);
            if (count !== requestCount) return;
            render(page);
        } catch (error) {
            if (count === requestCount) showMessage(error.message);
        }
    }

    more.addEventListener("click", async () => {
        const count = requestCount;
        more.disabled = true;
        showMessage("");
        try {
            const page = await load(oldestId);
            // 読み込んでいる間に、ページを開き直していたら（最初から読み込み直している）、使わない
            if (count === requestCount) addPage(page);
        } catch (error) {
            if (count === requestCount) showMessage(error.message);
        } finally {
            more.disabled = false;
        }
    });

    return { open };
}
