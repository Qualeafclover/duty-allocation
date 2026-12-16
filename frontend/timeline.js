// 全員の非番日程のタイムライン。マイページ（home.html）と管理者画面（admin.html）で使う。
// 1 週間（月曜〜日曜）ずつ、メンバーごとの行に非番の時間を横棒で表示する。
//
// 日時はタイムゾーンなしの日本時間（"2026-12-14T09:00:00"）でやり取りする。ブラウザーのタイムゾーンで
// ずれないよう、ほかの画面と同じく「UTC の Date」として読み、計算や表示にも UTC 用のメソッドだけを使う
(() => {
    const DAY = 24 * 60 * 60 * 1000;
    const WEEK = 7 * DAY;
    const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];
    // メンバーごとの棒の色の数（style.css の .timeline-row[data-color] と合わせる）
    const MEMBER_COLORS = 8;

    const parse = (value) => new Date(`${value.slice(0, 19)}Z`);
    const toValue = (date) => date.toISOString().slice(0, 19);
    const pad = (number) => String(number).padStart(2, "0");
    const dayLabel = (date) => `${date.getUTCMonth() + 1}/${date.getUTCDate()}（${WEEKDAYS[date.getUTCDay()]}）`;
    const timeLabel = (date) => `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`;

    function nowInJapan() {
        // sv-SE（スウェーデン語）の書式は "2026-12-01 21:00:00" になるので、そのまま読める
        return parse(new Date().toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" }).replace(" ", "T"));
    }

    // その日を含む週の月曜日の 0:00
    function weekStart(date) {
        const day = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()));
        return new Date(day.getTime() - ((day.getUTCDay() + 6) % 7) * DAY);
    }

    // 画面と同じく、0:00 で終わる日程は前の日の 23:59 までとして見せる
    function rangeLabel(start, end) {
        const shownEnd = end.getUTCHours() === 0 && end.getUTCMinutes() === 0 ? new Date(end.getTime() - 60 * 1000) : end;
        const sameDay = start.toISOString().slice(0, 10) === shownEnd.toISOString().slice(0, 10);
        return `${dayLabel(start)} ${timeLabel(start)} 〜 ${sameDay ? "" : `${dayLabel(shownEnd)} `}${timeLabel(shownEnd)}`;
    }

    // 同じ人の日程が重なっているとき（ルールをオフにしている場合）は、段を分けて重ならないように並べる
    function stack(entries) {
        const lanes = [];  // 段ごとの、最後の日程の終わり
        return entries.map((entry) => {
            let lane = lanes.findIndex((end) => end <= entry.start);
            if (lane === -1) { lane = lanes.length; lanes.push(0); }
            lanes[lane] = entry.end;
            return { ...entry, lane };
        });
    }

    function element(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    // root の中にタイムラインを作る。meId を渡すと、その人の行を「あなた」として目立たせる
    window.createUnavailableTimeline = (root, { meId = null } = {}) => {
        let start = weekStart(nowInJapan());
        let request = 0;  // 古い読み込みの結果で、新しい表示を上書きしないための番号

        const toolbar = element("div", "timeline-toolbar");
        const prev = element("button", "secondary-btn", "‹ 前の週");
        const today = element("button", "secondary-btn", "今週");
        const next = element("button", "secondary-btn", "次の週 ›");
        const label = element("strong", "timeline-week");
        label.setAttribute("aria-live", "polite");
        for (const button of [prev, today, next]) button.type = "button";
        toolbar.append(prev, label, today, next);
        const message = element("p", "form-message");
        message.hidden = true;
        const scroll = element("div", "timeline-scroll");
        const legend = element("p", "timeline-legend",
            "棒にカーソルを合わせる（スマートフォンでは押す）と、日時と公開メモが表示されます。");
        root.replaceChildren(toolbar, message, scroll, legend);

        function render({ members, entries }) {
            const end = new Date(start.getTime() + WEEK);
            const now = nowInJapan();
            label.textContent = `${start.getUTCFullYear()}年 ${dayLabel(start)} 〜 ${dayLabel(new Date(end.getTime() - DAY))}`;

            const grid = element("div", "timeline");
            // 見出しの行: 曜日と日付
            const head = element("div", "timeline-row timeline-head");
            head.append(element("div", "timeline-name", "メンバー"));
            const days = element("div", "timeline-days");
            for (let i = 0; i < 7; i++) {
                const day = new Date(start.getTime() + i * DAY);
                const cell = element("div", "timeline-day", dayLabel(day));
                if (day.getUTCDay() === 0) cell.classList.add("sunday");
                if (day.getUTCDay() === 6) cell.classList.add("saturday");
                if (now >= day && now < new Date(day.getTime() + DAY)) cell.classList.add("today");
                days.append(cell);
            }
            head.append(days);
            grid.append(head);

            // 自分の行を一番上にする
            const ordered = [...members].sort((a, b) => (b.id === meId) - (a.id === meId));
            for (const member of ordered) {
                const row = element("div", "timeline-row");
                row.dataset.userId = member.id;
                // ID で色を決めるので、同じ人は週や画面が変わっても同じ色。ID が続く人どうしは違う色になる
                row.dataset.color = member.id % MEMBER_COLORS;
                const name = element("div", "timeline-name", member.name);
                if (member.id === meId) {
                    row.classList.add("me");
                    name.append(element("span", "you-tag", "あなた"));
                }
                const track = element("div", "timeline-track");
                // 今の時刻の線
                if (now >= start && now < end) {
                    const line = element("span", "timeline-now");
                    line.style.left = `${((now - start) / WEEK) * 100}%`;
                    track.append(line);
                }
                const own = stack(entries
                    .filter((entry) => entry.user_id === member.id)
                    .map((entry) => ({ ...entry, start: parse(entry.start_dt), end: parse(entry.end_dt) })));
                const lanes = Math.max(1, ...own.map((entry) => entry.lane + 1));
                track.style.setProperty("--lanes", lanes);
                for (const entry of own) {
                    const from = Math.max(entry.start, start);
                    const to = Math.min(entry.end, end);
                    const text = `${member.name}: ${rangeLabel(entry.start, entry.end)}${entry.details ? `\n${entry.details}` : ""}`;
                    const bar = element("button", "timeline-bar");
                    bar.type = "button";
                    if (entry.end <= now) bar.classList.add("past");
                    // 週の外に続いている日程は、端を平らにして続いていることを示す
                    if (entry.start < start) bar.classList.add("continues-before");
                    if (entry.end > end) bar.classList.add("continues-after");
                    bar.style.left = `${((from - start) / WEEK) * 100}%`;
                    bar.style.width = `${((to - from) / WEEK) * 100}%`;
                    bar.style.setProperty("--lane", entry.lane);
                    bar.title = text;
                    bar.setAttribute("aria-label", text);
                    bar.append(element("span", "timeline-bar-text", entry.details || rangeLabel(entry.start, entry.end)));
                    // スマートフォンでは title が出ないので、押したら下に表示する
                    bar.addEventListener("click", () => { message.textContent = text; message.className = "form-message"; message.hidden = false; });
                    track.append(bar);
                }
                row.append(name, track);
                grid.append(row);
            }
            if (!members.length) grid.append(element("p", "timeline-empty", "メンバーがいません。"));
            scroll.replaceChildren(grid);
        }

        async function refresh() {
            const current = ++request;
            const end = new Date(start.getTime() + WEEK);
            const params = new URLSearchParams({ start: toValue(start), end: toValue(end) });
            let response;
            try {
                response = await fetch(`/api/unavailable/timeline?${params}`);
            } catch {
                if (current === request) showError("通信に失敗しました。時間をおいて再度お試しください。");
                return;
            }
            if (response.status === 401) { location.replace("/"); return; }
            if (current !== request) return;
            if (!response.ok) {
                const body = await response.json().catch(() => ({}));
                showError(typeof body.detail === "string" ? body.detail : "タイムラインを読み込めませんでした。");
                return;
            }
            message.hidden = true;
            render(await response.json());
        }

        function showError(text) {
            message.textContent = text;
            message.className = "form-message error";
            message.hidden = false;
        }

        function move(weeks) {
            start = new Date(start.getTime() + weeks * WEEK);
            message.hidden = true;
            refresh();
        }
        prev.addEventListener("click", () => move(-1));
        next.addEventListener("click", () => move(1));
        today.addEventListener("click", () => { start = weekStart(nowInJapan()); message.hidden = true; refresh(); });

        return { refresh };
    };
})();
