// ===== 任務の応募（マイページの「任務の応募」） =====
// 受付中の抽選ごとに、その期間の任務を表にして、応募・取り消しのボタンを出す。
// 応募できるかどうかはサーバーが決める（ここではサーバーが返した理由を表示するだけ）。
// mine を渡すと、そこに「自分の応募と担当」（抽選の結果も含む）を表示する。終わった任務は、
// showFinished（チェックボックス）がオンのときだけ出す。
// upcoming を渡すと、そこに「これからの抽選・期間」（まだ応募できない）を、期間ごとに表示する。
// allowWithdrawal は、管理者の「詳細設定」で辞退を受け付けているか（満員の任務の説明を変える）。
// dates.js を先に読み込んでおくこと

// 「自分の応募と担当」の状態（サーバーの application_state）→ 画面に出す名前と、バッジの色
const APPLICATION_STATES = {
    applied: ["応募中", "applied"],
    waiting: ["結果待ち", "waiting"],
    selected: ["当選", "won"],
    assigned: ["割り当て", "won"],
    rejected: ["落選", "lost"],
    // 時間が重なるほかの任務の担当が決まったので、この応募は抽選から外れた
    disqualified: ["対象外", "excluded"],
    completed: ["完了", "completed"],
    withdrawn: ["辞退", "lost"],
};

// 任務の「人数」の列（マイページの「任務の応募」と、管理者画面の「期間の管理」で同じものを出す）。
// 前の抽選などで担当がもう決まった人（held）がいれば、残りの人数を出す。必要な人数に届いていれば「満員」。
// 満員でも応募はできる（受付中に辞退する人がいれば、当選することがある）。
// allowWithdrawal は、管理者の「詳細設定」で辞退を受け付けているか（満員の説明を変える）
function taskPeopleCell(taskSet, allowWithdrawal = true) {
    const td = document.createElement("td");
    td.className = "application-people";
    const remaining = taskSet.manpower_need - taskSet.held;
    if (taskSet.held === 0) {
        td.textContent = `${taskSet.manpower_need} 人`;
        return td;
    }
    const main = document.createElement("span");
    const note = document.createElement("small");
    if (remaining > 0) {
        main.textContent = `残り ${remaining} 人`;
        note.textContent = `必要な人数 ${taskSet.manpower_need} 人のうち ${taskSet.held} 人決定`;
    } else {
        td.classList.add("full");
        main.textContent = "今は満員";
        note.textContent = allowWithdrawal
            ? `必要な人数 ${taskSet.manpower_need} 人が決まっています。辞退する人がいれば、当選することがあります`
            : `必要な人数 ${taskSet.manpower_need} 人が決まっています。今は辞退を受け付けていないので、空きは出ません`;
    }
    td.append(main, note);
    return td;
}

function createTaskApplications(root, { mine, showFinished, upcoming, allowWithdrawal = true, onChange } = {}) {
    const message = document.createElement("p");
    message.className = "form-message";
    message.setAttribute("role", "status");
    message.hidden = true;
    const list = document.createElement("div");
    list.className = "application-raffles";
    root.replaceChildren(message, list);

    let requestCount = 0;  // 古い読み込みの結果で、新しい表示を上書きしないため
    let myApplications = [];  // 「自分の応募と担当」。チェックボックスを切り替えたら、読み込み直さずに描き直す

    function showMessage(text, error = false) {
        message.textContent = text;
        message.classList.toggle("error", error);
        message.classList.toggle("success", !error);
        message.hidden = false;
    }

    async function errorText(response, fallback) {
        const body = await response.json().catch(() => ({}));
        return typeof body.detail === "string" ? body.detail : fallback;
    }

    // 応募・取り消しを送り、結果を表示して一覧を読み込み直す
    async function send(url, options, done, failed) {
        try {
            const response = await fetch(url, options);
            if (response.status === 401) {
                location.replace("/");
                return;
            }
            if (response.ok) {
                showMessage(done);
            } else {
                showMessage(await errorText(response, failed), true);
            }
        } catch {
            showMessage("通信に失敗しました。時間をおいて再度お試しください。", true);
        }
        await refresh();
        onChange?.();
    }

    function cell(text, className) {
        const td = document.createElement("td");
        td.textContent = text;
        if (className) td.className = className;
        return td;
    }

    function actionCell(raffle, taskSet) {
        const td = document.createElement("td");
        td.className = "application-action";
        const button = document.createElement("button");
        button.type = "button";
        if (taskSet.application_id !== null) {
            const badge = document.createElement("span");
            badge.className = "status-badge applied";
            badge.textContent = "応募中";
            button.className = "secondary-btn";
            button.textContent = "取り消す";
            button.addEventListener("click", () => {
                button.disabled = true;
                send(`/api/me/applications/${taskSet.application_id}`, { method: "DELETE" },
                    `「${taskSet.task_name}」への応募を取り消しました。`, "応募を取り消せませんでした。");
            });
            td.append(badge, button);
        } else {
            button.className = "primary-btn";
            button.textContent = "応募する";
            if (taskSet.conflict) {
                // 応募できない任務はグレーアウトし、理由を出す（サーバーでも断る）
                button.disabled = true;
                const reason = document.createElement("small");
                reason.className = "application-conflict";
                reason.textContent = taskSet.conflict;
                td.append(button, reason);
            } else {
                button.addEventListener("click", () => {
                    button.disabled = true;
                    send("/api/me/applications", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ raffle_id: raffle.id, task_set_id: taskSet.id }),
                    }, `「${taskSet.task_name}」に応募しました。`, "応募できませんでした。");
                });
                td.append(button);
            }
        }
        return td;
    }

    function raffleCard(raffle) {
        const card = document.createElement("article");
        card.className = "application-raffle";
        card.dataset.raffleId = raffle.id;
        const head = document.createElement("div");
        head.className = "table-toolbar";
        const title = document.createElement("div");
        const name = document.createElement("h2");
        name.textContent = raffle.period_name;
        const range = document.createElement("p");
        range.textContent = raffle.waiting_for_previous
            ? `抽選の受付: ${formatRange(raffle)}。前の抽選の結果を待っています（結果が出たら応募できます）`
            : `抽選の受付: ${formatRange(raffle)}（終了日時を過ぎると応募・取り消しはできません）`;
        title.append(name, range);
        head.append(title);
        card.append(head);

        if (raffle.task_sets.length === 0) {
            const empty = document.createElement("p");
            empty.className = "application-empty";
            empty.textContent = "この期間には、まだ任務がありません。";
            card.append(empty);
            return card;
        }
        card.append(taskTable(raffle.task_sets, (row, taskSet) => {
            if (taskSet.application_id !== null) row.className = "applied";
            row.append(actionCell(raffle, taskSet));
        }));
        return card;
    }

    // 任務の表。addAction を渡すと、右端に「応募」の列を足す（addAction は行に列を足す関数）
    function taskTable(taskSets, addAction) {
        const table = document.createElement("table");
        table.innerHTML = "<thead><tr><th>任務</th><th>日時</th><th>ポイント</th><th>人数</th>"
            + (addAction ? "<th class=\"align-right\">応募</th>" : "") + "</tr></thead>";
        const body = document.createElement("tbody");
        for (const taskSet of taskSets) {
            const row = document.createElement("tr");
            row.dataset.taskSetId = taskSet.id;
            row.append(
                cell(taskSet.task_name, "application-task"),
                cell(formatRange(taskSet)),
                cell(`${taskSet.points} pt`, "points"),
                taskPeopleCell(taskSet, allowWithdrawal),
            );
            addAction?.(row, taskSet);
            body.append(row);
        }
        table.append(body);
        const scroll = document.createElement("div");
        scroll.className = "table-scroll";
        scroll.append(table);
        return scroll;
    }

    // これからの抽選・期間（まだ応募できない）。期間ごとに、これからの抽選の日時と、任務を見せる
    function upcomingCard(period) {
        const card = document.createElement("article");
        card.className = "application-upcoming";
        card.dataset.periodId = period.id;
        const head = document.createElement("div");
        head.className = "table-toolbar";
        const title = document.createElement("div");
        const name = document.createElement("h2");
        name.textContent = period.name;
        const range = document.createElement("p");
        range.textContent = `期間: ${formatRange(period)}`;
        title.append(name, range);
        head.append(title);
        card.append(head);

        // 抽選の受付の日時と、お知らせを、表の上にまとめて出す
        const details = document.createElement("ul");
        details.className = "upcoming-details";
        function addLine(text, className) {
            const item = document.createElement("li");
            item.textContent = text;
            if (className) item.className = className;
            details.append(item);
            return item;
        }
        for (const raffle of period.raffles) {
            addLine(`抽選の受付: ${formatRange(raffle)}`).dataset.raffleId = raffle.id;
        }
        if (period.raffles.length === 0) {
            addLine("この期間には抽選がありません。期間終了後、すべての任務は可能な限りポイントの少ない人へ割り当てます。");
        }
        if (period.task_sets.length === 0) addLine("この期間には、まだ任務がありません。", "muted");
        // 期間が始まるまでは、管理者が抽選や任務を足したり、任務を削除したりできる（docs/database.md の「期間が始まったら変えない」）
        if (!period.has_started) addLine("期間が始まるまでは、抽選や任務が追加されたり、任務が削除されたりすることがあります。", "muted");
        card.append(details);
        if (period.task_sets.length > 0) card.append(taskTable(period.task_sets));
        return card;
    }

    // 当選した任務の「辞退する」と、辞退の「取り消す」のボタン。できるかどうかと締め切りは、サーバーが決める
    // （withdraw_until・undo_until。同じ期間の抽選の受付の終了日時）
    function withdrawalActions(application) {
        const url = `/api/me/applications/${application.id}/withdrawal`;
        const label = `「${application.task_name}」（${formatRange(application)}）`;
        const until = application.withdraw_until || application.undo_until;
        if (!until) return [];
        const deadline = formatDateTime(parseDateTime(until));
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary-btn";
        const note = document.createElement("small");
        note.className = "withdrawal-note";
        if (application.withdraw_until) {
            button.textContent = "辞退する";
            button.addEventListener("click", () => {
                if (!confirm(`${label}を辞退しますか？\n空いた枠は、受付中の抽選でほかの人が当選することがあります。\n`
                    + `${deadline} までなら、辞退を取り消せます。`)) return;
                button.disabled = true;
                send(url, { method: "POST" }, `${label}を辞退しました。${deadline} までなら取り消せます。`,
                    "辞退できませんでした。");
            });
            note.textContent = `${deadline} まで\n辞退できます`;
        } else {
            button.textContent = "辞退を取り消す";
            button.addEventListener("click", () => {
                button.disabled = true;
                send(url, { method: "DELETE" }, `${label}の辞退を取り消しました。`, "辞退を取り消せませんでした。");
            });
            note.textContent = `${deadline} まで\n取り消せます`;
        }
        return [button, note];
    }

    // 自分の応募と担当。終わった任務は「終わった任務も表示」がオンのときだけ出す
    function renderMine() {
        if (!mine) return;
        const rows = myApplications.filter((a) => showFinished?.checked || !a.has_ended);
        const hiddenCount = myApplications.length - rows.length;
        if (rows.length === 0) {
            mine.replaceChildren(hiddenCount
                ? emptyState("✓", "これからの任務の応募はありません",
                    `終わった任務が ${hiddenCount} 件あります。「終わった任務も表示」で見られます。`)
                : emptyState("✓", "まだ応募していません", "抽選に応募すると、ここに状態と結果が表示されます。"));
            return;
        }
        const table = document.createElement("table");
        table.innerHTML = "<thead><tr><th>任務</th><th>日時</th><th>ポイント</th><th>抽選</th>"
            + "<th class=\"align-right\">状態</th></tr></thead>";
        const body = document.createElement("tbody");
        for (const application of rows) {
            const row = document.createElement("tr");
            row.dataset.applicationId = application.id;
            if (application.has_ended) row.className = "finished";
            const raffle = cell(application.period_name, "application-raffle-cell");
            const detail = document.createElement("small");
            detail.textContent = application.raffle_id === null
                ? "期間終了後の割り当て"
                : `抽選の受付: ${formatRange({ start_dt: application.raffle_start_dt, end_dt: application.raffle_end_dt })}`;
            raffle.append(detail);
            if (application.raffle_drawn) {
                // 結果が出た抽選は、全員のくじと結果を「抽選の結果」のページで見られる
                const link = document.createElement("a");
                link.className = "results-link";
                link.href = `#results=${application.raffle_id}`;
                link.textContent = "抽選の結果を見る";
                raffle.append(link);
            } else if (application.raffle_id === null) {
                // 強制割り当ては、どう決めたかを「強制割り当ての結果」のページで見られる
                const link = document.createElement("a");
                link.className = "results-link forced-link";
                link.href = `#forced=${application.period_id}`;
                link.textContent = "強制割り当ての結果を見る";
                raffle.append(link);
            }
            const [label, color] = APPLICATION_STATES[application.state];
            const state = document.createElement("td");
            state.className = "application-action";
            const badge = document.createElement("span");
            badge.className = `status-badge ${color}`;
            badge.dataset.state = application.state;
            badge.textContent = label;
            if (application.state === "disqualified") {
                badge.title = "時間が重なるほかの任務の担当が決まったので、この応募は抽選から外れました";
            }
            state.append(badge, ...withdrawalActions(application));
            row.append(
                cell(application.task_name, "application-task"),
                cell(formatRange(application)),
                cell(`${application.points} pt`, "points"),
                raffle,
                state,
            );
            body.append(row);
        }
        table.append(body);
        const scroll = document.createElement("div");
        scroll.className = "table-scroll";
        scroll.append(table);
        mine.replaceChildren(scroll);
    }

    function emptyState(icon, title, text) {
        const empty = document.createElement("div");
        empty.className = "empty-state";
        const mark = document.createElement("div");
        mark.textContent = icon;
        const strong = document.createElement("strong");
        strong.textContent = title;
        const p = document.createElement("p");
        p.textContent = text;
        empty.append(mark, strong, p);
        return empty;
    }

    // 一覧を読み込む。{ data }、{ error: 画面に出すメッセージ }、{ loggedOut: true } のどれかを返す
    async function fetchList(url) {
        try {
            const response = await fetch(url);
            if (response.status === 401) {
                location.replace("/");
                return { loggedOut: true };
            }
            if (!response.ok) return { error: await errorText(response, "任務の一覧を読み込めませんでした。") };
            return { data: await response.json() };
        } catch {
            return { error: "通信に失敗しました。時間をおいて再度お試しください。" };
        }
    }

    async function refresh() {
        const request = ++requestCount;
        const lists = await Promise.all([
            fetchList("/api/me/applications/open"),
            mine ? fetchList("/api/me/applications") : { data: [] },
            upcoming ? fetchList("/api/me/applications/upcoming") : { data: [] },
        ]);
        if (lists.some((result) => result.loggedOut) || request !== requestCount) return;
        const error = lists.find((result) => result.error)?.error;
        if (error) {
            showMessage(error, true);
            return;
        }
        const [openList, mineList, upcomingList] = lists;
        list.replaceChildren(...(openList.data.length ? openList.data.map(raffleCard) : [
            emptyState("☷", "受付中の抽選はありません", "抽選の受付が始まると、ここに任務が表示されます。")]));
        upcoming?.replaceChildren(...(upcomingList.data.length ? upcomingList.data.map(upcomingCard) : [
            emptyState("◷", "これからの抽選・期間はありません", "管理者が期間や抽選を登録すると、ここに表示されます。")]));
        myApplications = mineList.data;
        renderMine();
    }

    // ページを開き直したときは、前の操作のメッセージを消して読み込み直す
    function open() {
        message.hidden = true;
        return refresh();
    }

    showFinished?.addEventListener("change", renderMine);
    refresh();
    return { refresh, open };
}
