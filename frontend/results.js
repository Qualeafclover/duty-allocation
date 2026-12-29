// 抽選と強制割り当ての結果。結果が出た抽選・強制割り当ての、全員の名前・くじ・結果を見せる部品
// （API は backend/app/routers/results.py。くじの計算は docs/database.md の「当選者の決め方」「強制割り当ての決め方」）。
// マイページ（home.html）と管理者画面（admin.html）の「抽選の結果」「強制割り当ての結果」のページで使う。
// /dates.js を先に読み込む
//
//   const results = createRaffleResults(要素, { meId });  // meId を渡すと、自分の行を目立たせる
//   results.open(抽選の ID);  // ページを開くたびに呼ぶ。ID を省くと、選んでいた抽選（なければ一番新しい抽選）
//   const forced = createForcedResults(要素, { meId });  // 強制割り当て。open(期間の ID) も同じ
//
// 表示している抽選は、アドレスの #results=抽選の ID に、強制割り当ては #forced=期間の ID に入れる（リンクで開ける）

function resultsElement(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

async function getResultsJson(url) {
    const response = await fetch(url);
    if (response.status === 401) {
        location.replace("/");
        throw new Error("ログインしてください");
    }
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "読み込めませんでした");
    return body;
}

const formatResultsDt = (value) => formatDateTime(parseDateTime(value));

// 使った乱数。drand のページでも同じ値を見られる（デモ用の乱数のときは、違うと知らせる）。note は、いつ決めたラウンドか
function resultsRandomnessCard(result, note) {
    const element = resultsElement;
    const card = element("article", "content-card results-randomness");
    const head = element("div", "table-toolbar");
    const title = element("div");
    title.append(element("h2", "", "使った乱数"),
        element("p", "", `drand のラウンド ${result.round_number}（${formatResultsDt(result.avail_dt)} に公開）。${note}`));
    const link = element("a", "secondary-btn", "drand で見る");
    link.href = result.drand_url;
    link.target = "_blank";
    link.rel = "noopener";
    head.append(title, link);
    const body = element("div", "results-card-body");
    body.append(element("code", "results-randomness-value", result.randomness));
    if (result.is_demo) {
        body.append(element("p", "results-demo",
            "これはデモ用の乱数です。drand から取得できなかったので、サーバーが作りました。drand のページの値とは違います。"));
    }
    card.append(head, body);
    return card;
}

// くじの欄。押すと、SHA-256 を計算する文字列が出る
function resultsTicketCell(entry) {
    const element = resultsElement;
    const td = element("td", "results-ticket");
    const details = element("details");
    details.append(element("summary", "", entry.hash));
    const source = element("div", "results-source");
    source.append(element("small", "", "確かめる文字列"), element("code", "", entry.text));
    details.append(source);
    td.append(details);
    return td;
}

// 結果の一覧から選ぶ部分と、メッセージと、中身を作る。id は select の id の頭
function resultsFrame(root, className, labelText) {
    const element = resultsElement;
    const picker = element("div", "field results-picker");
    const label = element("label", "", labelText);
    const select = element("select", "results-select");
    select.id = `${className}-select-${Math.random().toString(36).slice(2, 8)}`;
    label.htmlFor = select.id;
    picker.append(label, select);
    picker.hidden = true;
    const message = element("p", "form-message error");
    message.setAttribute("role", "alert");
    message.hidden = true;
    const content = element("div", "results-content");
    root.classList.add("raffle-results", className);
    root.replaceChildren(picker, message, content);
    const showMessage = (text) => {
        message.textContent = text;
        message.hidden = !text;
    };
    return { picker, select, content, showMessage };
}

function createRaffleResults(root, { meId } = {}) {
    const element = resultsElement;
    const getJson = getResultsJson;
    const { picker, select, content, showMessage } = resultsFrame(root, "raffle-results", "抽選");

    let requestCount = 0;  // 古い読み込みの結果で、新しい表示を上書きしないため

    const RESULTS = { selected: ["当選", "won"], rejected: ["落選", "lost"] };

    const raffleName = (raffle) => `${raffle.period_name} の抽選 ${raffle.number}`;
    const formatDt = formatResultsDt;

    // どの抽選か、いつ結果を出したか
    function summaryCard(result) {
        const card = element("article", "content-card results-summary");
        const head = element("div", "table-toolbar");
        const title = element("div");
        title.append(element("h2", "", raffleName(result)),
            element("p", "", `抽選の受付: ${formatRange(result)}。結果を出した日時: ${formatDt(result.drawn_dt)}`));
        head.append(title);
        card.append(head);
        return card;
    }

    function howToCheck() {
        const details = element("details", "content-card results-how");
        details.append(element("summary", "", "くじの確かめ方"));
        const steps = element("ol");
        for (const text of [
            "確かめたい人の「くじ」を押すと、「確かめる文字列」が出ます（使った乱数:任務の番号:ユーザーの番号）。",
            "その文字列を、SHA-256 を計算するページ（インターネットで「SHA-256 計算」と検索）に貼り付けます。",
            "結果の最初の 13 文字が、「くじ」の欄と同じになります。",
            "その 13 文字を 16 進数として数に直し、0.5 を足して 16 の 13 乗（4503599627370496）で割ったものが点数（u。0〜1）です。",
            "任務ごとに、点数の高い順に、募集した人数まで当選です。任務は始まる順に処理し、時間が重なるほかの任務の担当が決まった人は、そのあとの任務の抽選から外れます（対象外）。",
        ]) steps.append(element("li", "", text));
        details.append(steps);
        return details;
    }

    // 点数（u。0〜1）を棒で見せる。長いほど当たり
    function uCell(entry) {
        const td = element("td", "results-u");
        const track = element("span", "results-u-track");
        const bar = element("span", "results-u-bar");
        bar.style.width = `${entry.u * 100}%`;
        track.append(bar);
        td.append(track, element("span", "", entry.u.toFixed(6)));
        return td;
    }

    function taskCard(task) {
        const card = element("article", "content-card results-task");
        card.dataset.taskSetId = task.id;
        const head = element("div", "table-toolbar");
        const title = element("div");
        const held = task.manpower_need - task.seats;
        const counts = [`募集 ${task.seats} 人（必要な人数 ${task.manpower_need} 人${held > 0 ? `、前の抽選までに ${held} 人決定` : ""}）`,
            `抽選に出た人 ${task.entries.length} 人`];
        if (task.disqualified.length) counts.push(`対象外 ${task.disqualified.length} 人`);
        title.append(element("h2", "", task.task_name),
            element("p", "", `${formatRange(task)}・${task.points} pt`),
            element("p", "results-counts", counts.join("・")));
        head.append(title);
        card.append(head);

        if (task.entries.length === 0 && task.disqualified.length === 0) {
            card.append(element("p", "results-none", "この抽選では、応募はありませんでした。"));
            return card;
        }
        if (task.entries.length) {
            const table = element("table", "results-table");
            table.innerHTML = "<thead><tr><th>順位</th><th>名前</th><th>くじ（SHA-256 の最初の 13 文字）</th>"
                + "<th>点数（u）</th><th class=\"align-right\">結果</th></tr></thead>";
            const body = element("tbody");
            let cutoffShown = false;
            for (const entry of task.entries) {
                const row = element("tr");
                row.dataset.userId = entry.user_id;
                row.dataset.result = entry.result;
                if (entry.result === "selected") row.classList.add("won");
                // 当選の最後の人と、落選の最初の人の間に線を引く
                if (entry.result === "rejected" && !cutoffShown) {
                    row.classList.add("cutoff");
                    cutoffShown = true;
                }
                const name = element("td", "results-name", entry.name);
                if (entry.user_id === meId) {
                    row.classList.add("mine");
                    name.append(element("small", "", "あなた"));
                }
                const [text, color] = RESULTS[entry.result];
                const result = element("td", "align-right");
                result.append(element("span", `status-badge ${color}`, entry.withdrawn ? `${text}（あとで辞退）` : text));
                row.append(element("td", "results-rank", `${entry.rank}`), name, resultsTicketCell(entry), uCell(entry), result);
                body.append(row);
            }
            table.append(body);
            const scroll = element("div", "table-scroll");
            scroll.append(table);
            card.append(scroll);
        }
        if (task.disqualified.length) {
            const list = element("ul", "results-disqualified");
            for (const out of task.disqualified) {
                const item = element("li");
                item.dataset.userId = out.user_id;
                item.append(element("span", "status-badge excluded", "対象外"), element("strong", "", out.name),
                    element("span", "", out.reason ?? "時間が重なるほかの任務の担当が決まったため"));
                if (out.user_id === meId) item.classList.add("mine");
                list.append(item);
            }
            card.append(list);
        }
        return card;
    }

    async function show(raffleId, count) {
        history.replaceState(null, "", `#results=${raffleId}`);
        try {
            const result = await getJson(`/api/raffles/${raffleId}/results`);
            if (count !== requestCount) return;
            content.replaceChildren(summaryCard(result), resultsRandomnessCard(result, "受付が始まる前に決めておいたラウンドです。"),
                howToCheck(), ...result.tasks.map(taskCard));
            content.dataset.raffleId = raffleId;
        } catch (error) {
            if (count !== requestCount) return;
            content.replaceChildren();
            showMessage(error.message);
        }
    }

    select.addEventListener("change", () => {
        showMessage("");
        show(select.value, ++requestCount);
    });

    // ページを開くたびに、結果が出た抽選の一覧を読み込み直す（開いている間に結果が出ることがあるため）
    async function open(raffleId) {
        const count = ++requestCount;
        showMessage("");
        try {
            const raffles = await getJson("/api/raffles/results");
            if (count !== requestCount) return;
            const id = raffleId ? `${raffleId}` : (select.value || (raffles.length ? `${raffles[0].id}` : null));
            select.replaceChildren(...raffles.map((raffle) => {
                const option = element("option", "", `${raffleName(raffle)}（受付: ${formatRange(raffle)}）`);
                option.value = raffle.id;
                return option;
            }));
            picker.hidden = raffles.length === 0;
            if (id === null) {
                const empty = element("div", "content-card empty-state");
                empty.append(element("div", "", "◎"), element("strong", "", "まだ結果が出た抽選はありません"),
                    element("p", "", "抽選の受付が終わると、drand の乱数が公開されたあとに、ここに結果が出ます。"));
                content.replaceChildren(empty);
                return;
            }
            // 一覧にない抽選（まだ結果が出ていないなど）は、開こうとして、理由を出す
            if ([...select.options].some((option) => option.value === id)) select.value = id;
            await show(id, count);
        } catch (error) {
            if (count === requestCount) showMessage(error.message);
        }
    }

    return { open };
}

// 強制割り当ての結果（docs/database.md の「強制割り当ての決め方」）。
// 任務ごとに誰を割り当てたかと、全員のポイントの、割り当ての前とあとを見せる
function createForcedResults(root, { meId } = {}) {
    const element = resultsElement;
    const { picker, select, content, showMessage } = resultsFrame(root, "forced-results", "期間");

    let requestCount = 0;  // 古い読み込みの結果で、新しい表示を上書きしないため

    const formatPoints = (points) => `${points} pt`;

    function nameCell(person) {
        const td = element("td", "results-name", person.name);
        if (person.user_id === meId) td.append(element("small", "", "あなた"));
        return td;
    }

    // どの期間か、何枠埋めたか
    function summaryCard(result) {
        const card = element("article", "content-card results-summary");
        const head = element("div", "table-toolbar");
        const title = element("div");
        title.append(element("h2", "", `${result.name} の強制割り当て`),
            element("p", "", `申し込み期間: ${formatRange(result)}。割り当てた日時: ${formatResultsDt(result.forced_dt)}`));
        const counts = element("p", "results-counts");
        if (result.seats === 0) {
            counts.textContent = "抽選で、すべての枠が埋まりました。強制割り当てで埋める枠はありませんでした。";
        } else if (result.people.length === 0) {
            counts.textContent = `募集した枠 ${result.seats}。有効な一般ユーザーがいなかったので、割り当てていません。`;
        } else {
            counts.textContent = `募集した枠 ${result.seats} のうち ${result.filled} 枠を割り当てました`;
        }
        title.append(counts);
        if (result.filled < result.seats) {
            title.append(element("p", "forced-unfilled-note",
                `埋まらなかった枠が ${result.seats - result.filled} あります（割り当てられる人がいなかったため）。`));
        }
        head.append(title);
        card.append(head);
        return card;
    }

    function howItWorks() {
        const details = element("details", "content-card results-how");
        details.append(element("summary", "", "決め方と、確かめ方"));
        const steps = element("ol");
        for (const text of [
            "抽選で埋まらなかった枠を、そのときの有効な一般ユーザーに割り当てます（応募していない人にも）。非番と重なる人、時間が重なるほかの任務の担当がある人、その任務の担当がもう決まっている人には割り当てません。1 人に、時間が重なる任務を 2 つ割り当てることもありません。",
            "まず、埋まる枠がいちばん多くなるようにします。",
            "その中で、ポイントがいちばん平らになるようにします。割り当てたあとの全員のポイントを 2 乗して足したもの（2 乗の合計）が、いちばん小さくなる割り当てです。ポイントの少ない人に割り当てるほど小さくなります。期間全体を見て決めるので、非番の人は、非番でない時間の任務に回ります。",
            "同じくらいよい割り当てがいくつもあるときは、上の乱数で決めます。任務と人の組ごとに、文字列「使った乱数:forced:期間の番号:任務の番号:ユーザーの番号」の SHA-256 の最初の 8 文字を数に直し、割り当てる組のその数の合計が、いちばん小さいものを選びます。乱数は期間を作ったときに決めたラウンドのものなので、誰にも選べません。",
            "計算はソルバー（OR-Tools）で行い、ふつうは、いちばんよい割り当てだと確かめてから保存します。とても大きな期間で、時間内に確かめきれないときは、それまでに見つかったいちばんよい割り当てを使います。ソルバーは、先に簡単な方法（余裕の少ない任務から順に、ポイントの少ない人に割り当てる）で作った予備の割り当てから探し始めるので、結果がそれより悪くなることはありません。",
            "「割り当ての前」は、強制割り当てをしたときのポイント（確定したポイントと、当選したがまだ完了していない任務のポイントの合計）です。あとでポイントが変わっても、ここは変わりません。これに、割り当てた任務のポイントを足すと「割り当てたあと」になります。",
        ]) steps.append(element("li", "", text));
        details.append(steps);
        return details;
    }

    // 任務ごとの結果。埋まらなかった枠は赤で出す（管理者が気づけるように）
    function tasksCard(result, names) {
        const card = element("article", "content-card forced-tasks");
        const head = element("div", "table-toolbar");
        const title = element("div");
        title.append(element("h2", "", "任務ごとの結果"),
            element("p", "", "「強制割り当てで募集」は、必要な人数から、抽選で担当が決まった人数を引いたものです。"));
        head.append(title);
        const table = element("table", "results-table");
        table.innerHTML = "<thead><tr><th>任務</th><th>日時</th><th>ポイント</th><th>必要な人数</th><th>抽選で決定</th>"
            + "<th>強制割り当てで募集</th><th>割り当てた人</th><th class=\"align-right\">埋まらなかった枠</th></tr></thead>";
        const body = element("tbody");
        for (const task of result.tasks) {
            const row = element("tr");
            row.dataset.taskSetId = task.id;
            const assigned = element("td", "forced-assigned");
            for (const userId of task.selected) {
                const tag = element("span", "forced-person", names.get(userId));
                if (userId === meId) tag.classList.add("mine");
                assigned.append(tag);
            }
            if (!task.selected.length) assigned.textContent = "—";
            const unfilled = element("td", "align-right forced-unfilled-cell", `${task.unfilled}`);
            if (task.unfilled > 0) unfilled.classList.add("unfilled");
            row.append(element("td", "application-task", task.task_name), element("td", "", formatRange(task)),
                element("td", "", formatPoints(task.points)), element("td", "", `${task.manpower_need} 人`),
                element("td", "", `${task.raffle_held} 人`), element("td", "", `${task.seats} 人`), assigned, unfilled);
            body.append(row);
        }
        table.append(body);
        const scroll = element("div", "table-scroll");
        scroll.append(table);
        card.append(head, scroll);
        return card;
    }

    // 全員のポイントの、割り当ての前とあと（前の少ない順）
    function peopleCard(result, tasksById) {
        const card = element("article", "content-card forced-people");
        const head = element("div", "table-toolbar");
        const title = element("div");
        title.append(element("h2", "", "全員のポイント（割り当ての前の少ない順）"),
            element("p", "forced-spread",
                `全員のポイントの 2 乗の合計: 割り当ての前 ${result.spread_before} → 割り当てたあと ${result.spread_after}`));
        head.append(title);
        card.append(head);
        if (!result.people.length) {
            card.append(element("p", "results-none", "強制割り当てのときに、有効な一般ユーザーはいませんでした。"));
            return card;
        }
        const table = element("table", "results-table");
        table.innerHTML = "<thead><tr><th>名前</th><th>割り当ての前</th><th>割り当てた任務</th>"
            + "<th class=\"align-right\">割り当てたあと</th></tr></thead>";
        const body = element("tbody");
        for (const person of result.people) {
            const row = element("tr");
            row.dataset.userId = person.user_id;
            if (person.tasks.length) row.classList.add("won");
            if (person.user_id === meId) row.classList.add("mine");
            const before = element("td", "forced-before", formatPoints(person.points_before));
            if (person.pending_points) {
                // 内訳: 確定したポイントと、当選したがまだ完了していない任務のポイント
                before.append(element("small", "", `確定 ${person.points} + 未完了 ${person.pending_points}`));
            }
            const tasks = element("td", "forced-tasks-cell",
                person.tasks.map((id) => `${tasksById.get(id).task_name}（+${tasksById.get(id).points}）`).join("、") || "—");
            row.append(nameCell(person), before, tasks,
                element("td", "align-right forced-after", formatPoints(person.points_after)));
            body.append(row);
        }
        table.append(body);
        const scroll = element("div", "table-scroll");
        scroll.append(table);
        card.append(scroll);
        return card;
    }

    async function show(periodId, count) {
        history.replaceState(null, "", `#forced=${periodId}`);
        try {
            const result = await getResultsJson(`/api/forced/${periodId}/results`);
            if (count !== requestCount) return;
            const tasksById = new Map(result.tasks.map((task) => [task.id, task]));
            const names = new Map(result.people.map((person) => [person.user_id, person.name]));
            content.replaceChildren(summaryCard(result),
                resultsRandomnessCard(result, "期間を作ったときに決めておいたラウンドです。"), howItWorks(),
                tasksCard(result, names), peopleCard(result, tasksById));
            content.dataset.periodId = periodId;
        } catch (error) {
            if (count !== requestCount) return;
            content.replaceChildren();
            showMessage(error.message);
        }
    }

    select.addEventListener("change", () => {
        showMessage("");
        show(select.value, ++requestCount);
    });

    // ページを開くたびに、強制割り当てを終えた期間の一覧を読み込み直す
    async function open(periodId) {
        const count = ++requestCount;
        showMessage("");
        try {
            const periods = await getResultsJson("/api/forced/results");
            if (count !== requestCount) return;
            const id = periodId ? `${periodId}` : (select.value || (periods.length ? `${periods[0].id}` : null));
            select.replaceChildren(...periods.map((period) => {
                const option = element("option", "", `${period.name}（申し込み期間: ${formatRange(period)}）`);
                option.value = period.id;
                return option;
            }));
            picker.hidden = periods.length === 0;
            if (id === null) {
                const empty = element("div", "content-card empty-state");
                empty.append(element("div", "", "◈"), element("strong", "", "まだ強制割り当てを終えた期間はありません"),
                    element("p", "", "期間が終わり、抽選の結果がすべて出ると、埋まらなかった枠を割り当てて、ここに結果が出ます。"));
                content.replaceChildren(empty);
                return;
            }
            if ([...select.options].some((option) => option.value === id)) select.value = id;
            await show(id, count);
        } catch (error) {
            if (count === requestCount) showMessage(error.message);
        }
    }

    return { open };
}
