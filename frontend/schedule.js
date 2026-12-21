// 期間のスケジュール（管理者画面の「期間の管理」→「詳細」）。
// 申し込み期間・抽選の受付期間・任務の日時を、1 日ずつの列に横棒で並べ、その下に
// 「日ごとの必要な人数」のヒストグラムを同じ列にそろえて表示する。
//
// 日時の扱いは timeline.js と同じ（タイムゾーンなしの日本時間を「UTC の Date」として読む）。
// /dates.js を先に読み込む
(() => {
    const DAY = 24 * 60 * 60 * 1000;
    const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];

    const dayLabel = (date) => `${date.getUTCMonth() + 1}/${date.getUTCDate()}（${WEEKDAYS[date.getUTCDay()]}）`;
    const startOfDay = (date) => new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    // 1 日ずつの必要な人数。その日に一部でもかかる任務の必要な人数を足す
    // （2 日にまたがる任務は、両方の日に数える。その日に必要な人数なので）
    function dailyManpower(taskSets, axisStart, days) {
        return Array.from({ length: days }, (_, i) => {
            const from = new Date(axisStart.getTime() + i * DAY);
            const to = new Date(from.getTime() + DAY);
            const tasks = taskSets.filter((task) => parseDateTime(task.start_dt) < to && parseDateTime(task.end_dt) > from);
            return { day: from, tasks, total: tasks.reduce((sum, task) => sum + task.manpower_need, 0) };
        });
    }

    // root の中に、period（start_dt、end_dt、raffles、task_sets を持つ）のスケジュールを作る
    window.renderPeriodSchedule = (root, period) => {
        const now = nowInJapan();
        const shownEnds = [period, ...period.task_sets].map((item) => endForDisplay(item));
        // 期間の開始日から、期間の終わりと最後の任務の終わりの、遅いほうの日まで
        const axisStart = startOfDay(parseDateTime(period.start_dt));
        const axisEnd = new Date(startOfDay(new Date(Math.max(...shownEnds))).getTime() + DAY);
        const days = Math.round((axisEnd - axisStart) / DAY);
        const span = axisEnd - axisStart;
        const position = (from, to) => ({ left: `${((from - axisStart) / span) * 100}%`, width: `${((to - from) / span) * 100}%` });

        const message = element("p", "form-message");
        message.hidden = true;
        const show = (text) => { message.textContent = text; message.className = "form-message"; message.hidden = false; };

        const grid = element("div", "timeline schedule");
        grid.style.setProperty("--days", days);
        // 1 日の列が狭くなりすぎないよう、日数が多いときは横にスクロールする
        grid.style.minWidth = `${Math.max(680, 180 + days * 56)}px`;

        // 見出しの行: 日付
        const head = element("div", "timeline-row timeline-head");
        head.append(element("div", "timeline-name", "日付"));
        const dayCells = element("div", "timeline-days");
        for (let i = 0; i < days; i++) {
            const day = new Date(axisStart.getTime() + i * DAY);
            const cell = element("div", "timeline-day", dayLabel(day));
            if (day.getUTCDay() === 0) cell.classList.add("sunday");
            if (day.getUTCDay() === 6) cell.classList.add("saturday");
            if (now >= day && now < new Date(day.getTime() + DAY)) cell.classList.add("today");
            dayCells.append(cell);
        }
        head.append(dayCells);
        grid.append(head);

        function track() {
            const node = element("div", "timeline-track");
            if (now >= axisStart && now < axisEnd) {
                const line = element("span", "timeline-now");
                line.style.left = `${((now - axisStart) / span) * 100}%`;
                node.append(line);
            }
            return node;
        }

        // 1 行に 1 本の横棒。kind は色を決める（period・raffle・task）
        function barRow(kind, name, item, text) {
            const row = element("div", `timeline-row schedule-row ${kind}`);
            row.dataset.kind = kind;
            const lane = track();
            const bar = element("button", "timeline-bar schedule-bar");
            bar.type = "button";
            Object.assign(bar.style, position(parseDateTime(item.start_dt), parseDateTime(item.end_dt)));
            const label = `${name}: ${formatRange(item)}${text ? `（${text}）` : ""}`;
            bar.title = label;
            bar.setAttribute("aria-label", label);
            if (text) bar.append(element("span", "timeline-bar-text", text));
            bar.addEventListener("click", () => show(label));
            lane.append(bar);
            row.append(element("div", "timeline-name", name), lane);
            grid.append(row);
        }

        barRow("period", "申し込み期間", period, "");
        period.raffles.forEach((raffle, i) => barRow("raffle", `抽選 ${i + 1}`, raffle, "受付"));
        for (const task of period.task_sets) barRow("task", `${task.task_name}（${task.manpower_need} 人）`, task, `${task.manpower_need} 人`);

        // ヒストグラム: 日ごとの必要な人数
        const counts = dailyManpower(period.task_sets, axisStart, days);
        const max = Math.max(0, ...counts.map((count) => count.total));
        const histogramRow = element("div", "timeline-row schedule-histogram-row");
        const histogramName = element("div", "timeline-name schedule-histogram-name");
        histogramName.append(element("span", "", "必要な人数（日ごと）"));
        histogramName.append(element("small", "", max ? `一番多い日: ${max} 人` : "任務がありません"));
        const histogram = element("div", "schedule-histogram");
        for (const count of counts) {
            const column = element("div", "schedule-histogram-column");
            if (count.total) {
                const detail = count.tasks.map((task) => `${task.task_name} ${task.manpower_need} 人`).join("、");
                const label = `${dayLabel(count.day)}: ${count.total} 人（${detail}）`;
                const bar = element("button", "schedule-histogram-bar");
                bar.type = "button";
                bar.style.height = `${(count.total / max) * 100}%`;
                bar.title = label;
                bar.setAttribute("aria-label", label);
                bar.dataset.total = count.total;
                bar.addEventListener("click", () => show(label));
                // 数は、一番多い日にだけ書く（ほかの日は、カーソルを合わせるか、下の表で見る）
                if (count.total === max) column.append(element("span", "schedule-histogram-value", `${count.total}`));
                column.append(bar);
            }
            histogram.append(column);
        }
        histogramRow.append(histogramName, histogram);
        grid.append(histogramRow);

        const legend = element("div", "schedule-legend");
        for (const [kind, text] of [["period", "申し込み期間"], ["raffle", "抽選の受付"], ["task", "任務・必要な人数"]]) {
            const item = element("span", `schedule-legend-item ${kind}`);
            item.append(element("i", ""), document.createTextNode(text));
            legend.append(item);
        }

        // ヒストグラムの数を表で見る（色や棒の高さが読みにくい人のため）
        const table = element("details", "schedule-table");
        table.append(element("summary", "", "日ごとの必要な人数を表で見る"));
        const rows = counts.filter((count) => count.total);
        if (rows.length) {
            const body = rows.map((count) => {
                const tr = element("tr");
                tr.append(element("td", "", dayLabel(count.day)), element("td", "", `${count.total} 人`),
                    element("td", "", count.tasks.map((task) => `${task.task_name} ${task.manpower_need} 人`).join("、")));
                return tr;
            });
            const tableNode = element("table");
            const thead = element("thead");
            thead.innerHTML = "<tr><th>日付</th><th>必要な人数</th><th>任務</th></tr>";
            const tbody = element("tbody");
            tbody.id = "scheduleTableBody";
            tbody.append(...body);
            tableNode.append(thead, tbody);
            table.append(tableNode);
        } else {
            table.append(element("p", "timeline-empty", "任務がありません。"));
        }

        const scroll = element("div", "timeline-scroll");
        scroll.append(grid);
        root.replaceChildren(legend, message, scroll, table,
            element("p", "timeline-legend", "棒にカーソルを合わせる（スマートフォンでは押す）と、日時と人数が表示されます。赤い線は今の時刻です。"));
    };
})();
