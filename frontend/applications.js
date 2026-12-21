// ===== 任務の応募（マイページの「任務の応募」） =====
// 受付中の抽選ごとに、その期間の任務を表にして、応募・取り消しのボタンを出す。
// 応募できるかどうかはサーバーが決める（ここではサーバーが返した理由を表示するだけ）。
// dates.js を先に読み込んでおくこと

function createTaskApplications(root, { onChange } = {}) {
    const message = document.createElement("p");
    message.className = "form-message";
    message.setAttribute("role", "status");
    message.hidden = true;
    const list = document.createElement("div");
    list.className = "application-raffles";
    root.replaceChildren(message, list);

    let requestCount = 0;  // 古い読み込みの結果で、新しい表示を上書きしないため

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
        range.textContent = `抽選の受付: ${formatRange(raffle)}（終了日時を過ぎると応募・取り消しはできません）`;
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
        const table = document.createElement("table");
        table.innerHTML = "<thead><tr><th>任務</th><th>日時</th><th>ポイント</th><th>必要な人数</th>"
            + "<th class=\"align-right\">応募</th></tr></thead>";
        const body = document.createElement("tbody");
        for (const taskSet of raffle.task_sets) {
            const row = document.createElement("tr");
            row.dataset.taskSetId = taskSet.id;
            if (taskSet.application_id !== null) row.className = "applied";
            row.append(
                cell(taskSet.task_name, "application-task"),
                cell(formatRange(taskSet)),
                cell(`${taskSet.points} pt`, "points"),
                cell(`${taskSet.manpower_need} 人`),
                actionCell(raffle, taskSet),
            );
            body.append(row);
        }
        table.append(body);
        const scroll = document.createElement("div");
        scroll.className = "table-scroll";
        scroll.append(table);
        card.append(scroll);
        return card;
    }

    async function refresh() {
        const request = ++requestCount;
        let response;
        try {
            response = await fetch("/api/me/applications/open");
        } catch {
            showMessage("通信に失敗しました。時間をおいて再度お試しください。", true);
            return;
        }
        if (response.status === 401) {
            location.replace("/");
            return;
        }
        if (!response.ok) {
            showMessage(await errorText(response, "任務の一覧を読み込めませんでした。"), true);
            return;
        }
        const raffles = await response.json();
        if (request !== requestCount) return;
        if (raffles.length === 0) {
            const empty = document.createElement("div");
            empty.className = "empty-state";
            empty.innerHTML = "<div>☷</div><strong>受付中の抽選はありません</strong>"
                + "<p>抽選の受付が始まると、ここに任務が表示されます。</p>";
            list.replaceChildren(empty);
            return;
        }
        list.replaceChildren(...raffles.map(raffleCard));
    }

    // ページを開き直したときは、前の操作のメッセージを消して読み込み直す
    function open() {
        message.hidden = true;
        return refresh();
    }

    refresh();
    return { refresh, open };
}
