// ===== 日時（home.html と admin.html で共通） =====
// 日時はすべてタイムゾーンなしの日本時間でやり取りする（例: 2026-12-01T09:00:00）。
// JavaScript の Date はブラウザーのタイムゾーンで時刻をずらしてしまうので、
// 「UTC の Date」として読み、計算や表示にも UTC 用のメソッドだけを使う。
// こうすると、パソコンのタイムゾーンが何であっても、保存した数字のまま扱える

// "2026-12-01T09:00:00" → Date（秒より細かい部分は無視する）
const parseDateTime = (value) => new Date(`${value.slice(0, 19)}Z`);
// Date → "2026-12-01T09:00:00"（API に送る形式）
const toDateTimeValue = (date) => date.toISOString().slice(0, 19);
// Date → "2026-12-01" と "09:00"（入力欄の形式）
const toDateValue = (date) => date.toISOString().slice(0, 10);
const toTimeValue = (date) => date.toISOString().slice(11, 16);

// Date → "2026/12/01 09:00"（画面に出す形式）
function formatDateTime(date) {
    return date.toLocaleString("ja-JP", {
        timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
}

// デモ用の時計（`make up DEMO=1`）で、アプリの時刻がパソコンの時計からずれている時間（ミリ秒）。
// demo_clock.js がサーバーに聞いて入れる。ふだんは 0
let demoClockOffset = 0;

// パソコンの時計の、今の日本時間。ここだけはタイムゾーンが必要（パソコンの時計は UTC の時刻を持っているため）
function realNowInJapan() {
    // sv-SE（スウェーデン語）の書式は "2026-12-01 21:00:00" になるので、そのまま読める
    const text = new Date().toLocaleString("sv-SE", { timeZone: "Asia/Tokyo" });
    return parseDateTime(text.replace(" ", "T"));
}

// アプリの今の日時（日本時間）。デモ用の時計を使っていれば、その時刻になる。
// ページを開いた直後は、demo_clock.js の demoClockReady を待ってから使う
function nowInJapan() {
    return new Date(realNowInJapan().getTime() + demoClockOffset);
}

// 終了時刻の 23:59 は「その日の終わりまで」とみなし、翌日 0:00 として保存する。
// こうすると 0:00〜23:59 が終日になる。表示するときは逆に、0:00 で終わる日程を
// 前の日の 23:59 までとして見せる（サーバーのエラーメッセージの format_range も同じ）
const ONE_MINUTE = 60 * 1000;
function endForSaving(dateValue, timeValue) {
    const end = parseDateTime(`${dateValue}T${timeValue}:00`);
    return timeValue === "23:59" ? new Date(end.getTime() + ONE_MINUTE) : end;
}
// start_dt、end_dt を持つもの（非番の日程、期間、抽選、任務）の、画面に出す終了日時
function endForDisplay(entry) {
    const end = parseDateTime(entry.end_dt);
    return end.getUTCHours() === 0 && end.getUTCMinutes() === 0 ? new Date(end.getTime() - ONE_MINUTE) : end;
}

// start_dt、end_dt を持つもの → "2026/12/01 09:00 〜 2026/12/01 23:59"
function formatRange(entry) {
    return `${formatDateTime(parseDateTime(entry.start_dt))} 〜 ${formatDateTime(endForDisplay(entry))}`;
}

// 非番の日程 → "2026/12/01 09:00 〜 2026/12/01 23:59　メモ"（メモがなければ日時だけ）
function formatEntry(entry) {
    return entry.details ? `${formatRange(entry)}　${entry.details}` : formatRange(entry);
}
