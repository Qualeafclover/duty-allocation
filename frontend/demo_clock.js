// ===== デモ用の時計（`make up DEMO=1` で起動したときだけ使える） =====
// サーバーの /api/demo-clock があれば、
// - dates.js の nowInJapan() が、アプリの時刻（デモ用の時計の時刻）を返すようにする
// - ページの一番上に、アプリの時刻の帯を出す
// - data-demo-link のついた要素（ログイン画面の「デモ用の時計」「データベースを見る」ボタン）を表示する
// /api/demo-clock がない（404）ときは何もしない。
// dates.js のあと、ほかのページのスクリプトより前に読み込む。時計のページ（time.html）でも、ここの関数を使う

// サーバーから時計の状態を読み直す間隔。ほかのタブで時刻を変えたときも、この間隔で追いつく
const DEMO_CLOCK_SYNC = 30 * 1000;

// データベースを見るツール（pgweb）の URL。ポートは docker-compose.yml の dbviewer の ports と合わせる。
// ホスト名は、今開いているページと同じにする（127.0.0.1 と localhost のどちらで開いても使えるように）
const DB_VIEWER_URL = `${location.protocol}//${location.hostname}:8081`;

// 時計の状態（{ now, real_now, offset_seconds }）。使えないときは null
async function fetchDemoClock() {
    try {
        const response = await fetch("/api/demo-clock");
        return response.ok ? await response.json() : null;
    } catch {
        return null;
    }
}

// サーバーのアプリの時刻に、nowInJapan() を合わせる（パソコンの時計がずれていても、サーバーに合う）
function applyDemoClock(state) {
    demoClockOffset = parseDateTime(state.now).getTime() - realNowInJapan().getTime();
}

// 時計の状態を読み込んで nowInJapan() を合わせ終わったら解決する Promise（使えないときは null になる）。
// 今の日時を使うページは、最初に表示する前にこれを待つ
const demoClockReady = fetchDemoClock().then((state) => {
    if (state) applyDemoClock(state);
    return state;
});

// Date → "2026/12/01 09:00:00"（秒まで）
function formatDateTimeWithSeconds(date) {
    return date.toLocaleString("ja-JP", {
        timeZone: "UTC", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
}

// ずらしている時間 → "実際より 1 日 2 時間進んでいます"（分より細かい部分は四捨五入）
function describeDemoOffset(seconds) {
    const minutes = Math.round(Math.abs(seconds) / 60);
    if (minutes === 0) return "実際の時刻と同じです";
    const days = Math.floor(minutes / (24 * 60));
    const hours = Math.floor((minutes % (24 * 60)) / 60);
    const parts = [days && `${days} 日`, hours && `${hours} 時間`, minutes % 60 && `${minutes % 60} 分`];
    return `実際より ${parts.filter(Boolean).join(" ")}${seconds > 0 ? "進んで" : "遅れて"}います`;
}

// 時計の状態を読み直し、受け取ったら callback(state) を呼ぶ。
// 一定の間隔のほか、ほかのタブや「戻る」ボタンでこのページに戻ってきたときにも読み直す
function keepDemoClockInSync(callback) {
    const sync = async () => {
        const state = await fetchDemoClock();
        if (!state) return;
        applyDemoClock(state);
        callback(state);
    };
    setInterval(sync, DEMO_CLOCK_SYNC);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) sync(); });
    window.addEventListener("pageshow", (event) => { if (event.persisted) sync(); });
}

// ページの一番上の帯（時計のページ以外）
demoClockReady.then((state) => {
    if (!state || document.body.dataset.demoClockPage !== undefined) return;

    for (const link of document.querySelectorAll("[data-demo-link]")) link.hidden = false;
    const banner = document.createElement("div");
    banner.className = "demo-clock-banner";
    banner.id = "demo-clock-banner";
    banner.innerHTML = '<span>デモ用の時計</span> <strong></strong> <span class="demo-clock-offset"></span> '
        + '<a href="/time.html">時計を変える</a>'
        + '<a data-db-viewer-link target="_blank" rel="noopener">データベースを見る</a>';
    document.body.prepend(banner);
    for (const link of document.querySelectorAll("[data-db-viewer-link]")) link.href = DB_VIEWER_URL;

    let offset = state.offset_seconds;
    const render = () => {
        banner.querySelector("strong").textContent = formatDateTime(nowInJapan());
        banner.querySelector(".demo-clock-offset").textContent = `（${describeDemoOffset(offset)}）`;
    };
    render();
    setInterval(render, 1000);
    keepDemoClockInSync((latest) => { offset = latest.offset_seconds; render(); });
});
