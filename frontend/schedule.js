// 期間のスケジュール（管理者画面の「期間の管理」→「詳細」）。
// 申し込み期間・抽選の受付期間・任務の日時を、1 日ずつの列に横棒で並べ、その下に
// 「同時に必要な人数」のグラフ（階段の形）と「対応できる人数」（非番ではない人。点線）を、同じ時間の軸にそろえて表示する。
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

    // 同時に必要な人数が変わるところで区切った区間（{ from, to, total, tasks }）。人数が 0 の区間は入れない。
    // 任務の始まりで必要な人数を足し、終わりで引く。同じ時刻の変化はまとめて処理するので、
    // 9:00〜10:00 と 10:00〜11:00 のように端が接するだけの任務は、足されない（終了日時ちょうどは含まないため）
    function concurrentManpower(taskSets) {
        const changes = taskSets.flatMap((task) => [
            { time: parseDateTime(task.start_dt), task, delta: task.manpower_need },
            { time: parseDateTime(task.end_dt), task, delta: -task.manpower_need },
        ]).sort((a, b) => a.time - b.time);
        const segments = [];
        const active = new Set();
        let total = 0;
        changes.forEach((change, i) => {
            total += change.delta;
            if (change.delta > 0) active.add(change.task); else active.delete(change.task);
            const next = changes[i + 1];
            // 次の変化が同じ時刻なら、まだ区間を作らない
            if (next && next.time > change.time && total > 0) {
                segments.push({ from: change.time, to: next.time, total, tasks: [...active] });
            }
        });
        return segments;
    }

    // 対応できる人数（有効な一般ユーザーのうち、非番ではない人）が変わるところで区切った、from〜to の区間
    // （{ from, to, available }）。timeline は /api/unavailable/timeline の結果。
    // 非番の日時どうしが重なっている人も、1 人と数える。ほかの任務の担当は数えない（非番の日時だけを見る）
    function availability(timeline, from, to) {
        const members = new Set(timeline.members.map((member) => member.id));
        const changes = [{ time: from, delta: 0 }, { time: to, delta: 0 }];
        for (const entry of timeline.entries) {
            if (!members.has(entry.user_id)) continue;
            const start = new Date(Math.max(parseDateTime(entry.start_dt), from));
            const end = new Date(Math.min(parseDateTime(entry.end_dt), to));
            if (start < end) changes.push({ time: start, user: entry.user_id, delta: 1 }, { time: end, user: entry.user_id, delta: -1 });
        }
        changes.sort((a, b) => a.time - b.time);
        const busy = new Map();  // 非番の人 → その時刻に重なっている非番の日時の数
        const segments = [];
        changes.forEach((change, i) => {
            if (change.delta) {
                const count = (busy.get(change.user) ?? 0) + change.delta;
                if (count > 0) busy.set(change.user, count); else busy.delete(change.user);
            }
            const next = changes[i + 1];
            if (!next || next.time <= change.time) return;
            const available = members.size - busy.size;
            const last = segments.at(-1);
            // 人数が変わらなければ、前の区間をのばす
            if (last && last.available === available) last.to = next.time;
            else segments.push({ from: change.time, to: next.time, available });
        });
        return segments;
    }

    // from〜to の非番のタイムライン。API は一度に 31 日分までなので、分けて読み込む
    const TIMELINE_LIMIT = 31 * DAY;
    async function loadTimeline(from, to) {
        const members = new Map();
        const entries = new Map();  // 分けた境目にかかる非番の日時は、両方に入っているので ID でまとめる
        for (let start = from; start < to; start = new Date(start.getTime() + TIMELINE_LIMIT)) {
            const end = new Date(Math.min(start.getTime() + TIMELINE_LIMIT, to));
            const params = new URLSearchParams({ start: toDateTimeValue(start), end: toDateTimeValue(end) });
            const response = await fetch(`/api/unavailable/timeline?${params}`);
            if (!response.ok) throw new Error(`非番のタイムラインを読み込めませんでした（${response.status}）`);
            const body = await response.json();
            for (const member of body.members) members.set(member.id, member);
            for (const entry of body.entries) entries.set(entry.id, entry);
        }
        return { members: [...members.values()], entries: [...entries.values()] };
    }

    // 区間 → "2026/12/08 09:00 〜 2026/12/08 10:00"（0:00 で終わる区間は、ほかと同じく前の日の 23:59 と出す）
    const formatSegment = (segment) => formatRange({ start_dt: toDateTimeValue(segment.from), end_dt: toDateTimeValue(segment.to) });
    const segmentDetail = (segment) => segment.tasks.map((task) => `${task.task_name} ${task.manpower_need} 人`).join("、");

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

        // 1 行に横棒を並べる。kind は色を決める（period・raffle・task）。
        // bars は { item（start_dt と end_dt を持つ）, name（説明に出す名前）, text（棒の中の文字） } の配列
        function barRow(kind, rowName, bars) {
            const row = element("div", `timeline-row schedule-row ${kind}`);
            row.dataset.kind = kind;
            const lane = track();
            for (const { item, name, text } of bars) {
                const bar = element("button", "timeline-bar schedule-bar");
                bar.type = "button";
                Object.assign(bar.style, position(parseDateTime(item.start_dt), parseDateTime(item.end_dt)));
                const label = `${name}: ${formatRange(item)}`;
                bar.title = label;
                bar.setAttribute("aria-label", label);
                if (text) bar.append(element("span", "timeline-bar-text", text));
                bar.addEventListener("click", () => show(label));
                lane.append(bar);
            }
            row.append(element("div", "timeline-name", rowName), lane);
            grid.append(row);
        }

        barRow("period", "申し込み期間", [{ item: period, name: "申し込み期間", text: "" }]);
        // 同じ期間の抽選どうしは重ならないので、1 行にまとめる
        if (period.raffles.length) {
            barRow("raffle", "抽選", period.raffles.map((raffle, i) => ({ item: raffle, name: `抽選 ${i + 1} の受付`, text: `抽選 ${i + 1}` })));
        }
        for (const task of period.task_sets) {
            const name = `${task.task_name}（${task.manpower_need} 人）`;
            barRow("task", name, [{ item: task, name, text: `${task.manpower_need} 人` }]);
        }

        // グラフ: 同時に必要な人数（棒）と、対応できる人数（点線）。上の棒と同じ時間の軸に、区間ごとの高さで描く。
        // 対応できる人数は、あとから読み込む（読み込むまでは棒だけを出す）
        const segments = concurrentManpower(period.task_sets);
        const peakTotal = Math.max(0, ...segments.map((segment) => segment.total));
        const peak = segments.find((segment) => segment.total === peakTotal);
        let available = [];  // 対応できる人数の区間（読み込んだら入る）
        let scale = peakTotal;  // グラフの一番上の人数。棒と点線で同じものを使う
        const ratio = (count) => (scale ? count / scale : 0);

        // その区間で対応できる人数の、少ないときと多いとき（読み込む前は null）
        function availableDuring(segment) {
            const counts = available.filter((part) => part.from < segment.to && part.to > segment.from).map((part) => part.available);
            return counts.length ? { min: Math.min(...counts), max: Math.max(...counts) } : null;
        }
        const isShort = (segment) => segment.total > (availableDuring(segment)?.min ?? Infinity);
        function availableText(segment) {
            const counts = availableDuring(segment);
            if (counts === null) return "";
            return `${counts.min === counts.max ? counts.min : `${counts.min}〜${counts.max}`} 人${isShort(segment) ? "（足りません）" : ""}`;
        }
        function labelOf(segment) {
            const people = availableText(segment);
            return `${formatSegment(segment)}: ${segment.total} 人（${segmentDetail(segment)}）${people ? `、対応できる人: ${people}` : ""}`;
        }

        const histogramRow = element("div", "timeline-row schedule-histogram-row");
        const histogramName = element("div", "timeline-name schedule-histogram-name");
        histogramName.append(element("span", "", "同時に必要な人数"));
        histogramName.append(element("small", "", peak ? `一番多いとき: ${peakTotal} 人（${formatSegment(peak)}）` : "任務がありません"));
        const shortage = element("small", "schedule-histogram-shortage");
        shortage.hidden = true;
        histogramName.append(shortage);
        const histogram = element("div", "schedule-histogram");
        const scaleLabel = element("span", "schedule-histogram-scale");
        const tip = element("div", "schedule-histogram-tip");
        tip.hidden = true;
        const bars = segments.map((segment) => {
            const bar = element("button", "schedule-histogram-bar");
            bar.type = "button";
            Object.assign(bar.style, position(segment.from, segment.to));
            bar.dataset.total = segment.total;
            // 数は、一番多い区間にだけ書く（ほかは、カーソルを合わせるか、下の表で見る）
            if (segment.total === peakTotal) bar.append(element("span", "schedule-histogram-value", `${segment.total}`));
            bar.addEventListener("click", (event) => {
                event.stopPropagation();
                show(labelOf(segment));
            });
            histogram.append(bar);
            return bar;
        });
        // 高さ・説明・足りないときの色を、今の scale と available に合わせる
        function updateBars() {
            bars.forEach((bar, i) => {
                bar.style.height = `${ratio(segments[i].total) * 100}%`;
                bar.setAttribute("aria-label", labelOf(segments[i]));
                bar.classList.toggle("short", isShort(segments[i]));
            });
            scaleLabel.textContent = scale ? `${scale} 人` : "";
        }
        updateBars();
        if (now >= axisStart && now < axisEnd) {
            const line = element("span", "timeline-now");
            line.style.left = `${((now - axisStart) / span) * 100}%`;
            histogram.append(line);
        }
        histogram.append(scaleLabel, tip);

        // 対応できる人数の点線。人数が変わるところは、縦の点線でつなぐ
        function drawAvailability() {
            available.forEach((part, i) => {
                const line = element("span", "schedule-availability");
                Object.assign(line.style, position(part.from, part.to));
                line.style.bottom = `${ratio(part.available) * 100}%`;
                line.dataset.available = part.available;
                histogram.append(line);
                const next = available[i + 1];
                if (!next) return;
                const step = element("span", "schedule-availability-step");
                const [low, high] = [part.available, next.available].sort((x, y) => x - y);
                step.style.left = position(next.from, next.to).left;
                step.style.bottom = `${ratio(low) * 100}%`;
                step.style.height = `${(ratio(high) - ratio(low)) * 100}%`;
                histogram.append(step);
            });
        }

        // 短い任務の区間は細くて狙いにくいので、カーソルの位置（6px 以内）から一番近い区間を選ぶ
        function segmentAt(clientX) {
            const rect = histogram.getBoundingClientRect();
            const x = clientX - rect.left;
            const px = (date) => ((date - axisStart) / span) * rect.width;
            let found = -1;
            let nearest = 6;
            segments.forEach((segment, i) => {
                const distance = Math.max(px(segment.from) - x, x - px(segment.to), 0);
                if (distance < nearest) { found = i; nearest = distance; }
            });
            return { index: found, x, width: rect.width };
        }
        function highlight(index) {
            bars.forEach((bar, i) => bar.classList.toggle("active", i === index));
        }
        histogram.addEventListener("pointermove", (event) => {
            const { index, x, width } = segmentAt(event.clientX);
            highlight(index);
            if (index < 0) {
                tip.hidden = true;
                return;
            }
            tip.textContent = labelOf(segments[index]);
            tip.hidden = false;
            // 説明は、選んだ棒のすぐ上に出す（棒を隠さないように）。左右の端では、はみ出さないように内側に寄せる
            tip.style.bottom = `calc(${ratio(segments[index].total) * 100}% + 8px)`;
            const half = tip.offsetWidth / 2;
            tip.style.left = `${Math.min(Math.max(x, half), width - half)}px`;
        });
        histogram.addEventListener("pointerleave", () => {
            highlight(-1);
            tip.hidden = true;
        });
        // スマートフォンでは、押した位置の区間を、上のメッセージに出す
        histogram.addEventListener("click", (event) => {
            const { index } = segmentAt(event.clientX);
            if (index >= 0) show(labelOf(segments[index]));
        });
        histogramRow.append(histogramName, histogram);
        grid.append(histogramRow);

        const legend = element("div", "schedule-legend");
        for (const [kind, text] of [["period", "申し込み期間"], ["raffle", "抽選の受付"], ["task", "任務・必要な人数"],
            ["available", "対応できる人（非番ではない人）"]]) {
            const item = element("span", `schedule-legend-item ${kind}`);
            item.append(element("i", ""), document.createTextNode(text));
            legend.append(item);
        }

        // グラフの数を表で見る（色や棒の高さが読みにくい人のため）
        const table = element("details", "schedule-table");
        table.append(element("summary", "", "時間帯ごとの必要な人数を表で見る"));
        const tbody = element("tbody");
        tbody.id = "scheduleTableBody";
        function renderTable() {
            tbody.replaceChildren(...segments.map((segment) => {
                const tr = element("tr");
                if (isShort(segment)) tr.className = "short";
                tr.append(element("td", "", formatSegment(segment)), element("td", "", `${segment.total} 人`),
                    element("td", "", availableText(segment) || "—"), element("td", "", segmentDetail(segment)));
                return tr;
            }));
        }
        if (segments.length) {
            const tableNode = element("table");
            const thead = element("thead");
            thead.innerHTML = "<tr><th>日時</th><th>同時に必要な人数</th><th>対応できる人</th><th>任務</th></tr>";
            renderTable();
            tableNode.append(thead, tbody);
            table.append(tableNode);
        } else {
            table.append(element("p", "timeline-empty", "任務がありません。"));
        }

        // 対応できる人数は、任務のある時間（最初の任務の始まりから、最後の任務の終わりまで）だけ読み込む
        if (segments.length) {
            const from = segments[0].from;
            const to = new Date(Math.max(...segments.map((segment) => segment.to)));
            loadTimeline(from, to).then((timeline) => {
                if (!histogram.isConnected) return;  // 読み込んでいる間に、別の期間を表示した
                available = availability(timeline, from, to);
                scale = Math.max(peakTotal, ...available.map((part) => part.available));
                updateBars();
                drawAvailability();
                renderTable();
                const short = segments.filter(isShort);
                if (short.length) {
                    shortage.textContent = `対応できる人が足りない時間があります（赤い棒。${short.length} か所）`;
                    shortage.hidden = false;
                }
                histogram.dataset.availability = "loaded";
            }).catch(() => {
                if (!histogram.isConnected) return;
                shortage.textContent = "対応できる人数を読み込めませんでした";
                shortage.hidden = false;
                histogram.dataset.availability = "failed";
            });
        }

        const scroll = element("div", "timeline-scroll");
        scroll.append(grid);
        root.replaceChildren(legend, message, scroll, table,
            element("p", "timeline-legend", "棒にカーソルを合わせる（スマートフォンでは押す）と、日時と人数が表示されます。"
                + "点線は、その時間に非番ではない、有効な一般ユーザーの人数です（ほかの任務の担当は数えていません）。赤い線は今の時刻です。"));
    };
})();
