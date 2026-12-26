/* Charts on the insights page. RAW_DATA is set by insights.html. */

const $ = (id) => document.getElementById(id);

Chart.defaults.font.family = "'Public Sans', 'Segoe UI', sans-serif";
Chart.defaults.font.size = 13;
Chart.defaults.color = "#595c61";
Chart.defaults.animation = false;

// Print each bar's value at its end, so nothing depends on colour or hovering.
const barValues = {
    id: "barValues",
    afterDatasetsDraw(chart) {
        const { ctx } = chart;
        const sideways = chart.options.indexAxis === "y";
        ctx.save();
        ctx.fillStyle = "#1b1c1e";
        ctx.font = "13px " + Chart.defaults.font.family;
        ctx.textAlign = sideways ? "left" : "center";
        ctx.textBaseline = sideways ? "middle" : "bottom";
        chart.data.datasets.forEach((set, s) => {
            if (!chart.isDatasetVisible(s)) return;
            chart.getDatasetMeta(s).data.forEach((bar, i) => {
                if (set.data[i]) ctx.fillText(set.data[i], bar.x + (sideways ? 6 : 0), bar.y - (sideways ? 0 : 4));
            });
        });
        ctx.restore();
    },
};

const bars = (label, color, data) => ({ label, data, backgroundColor: color, borderRadius: 4, maxBarThickness: 18 });
const countAxis = { beginAtZero: true, suggestedMax: 3, ticks: { precision: 0 }, grid: { color: "#e7e7e7" }, border: { display: false } };
const nameAxis = { grid: { display: false }, border: { color: "#c2c2c2" } };

/* First views by week */

function monday(date) {
    const start = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    start.setDate(start.getDate() - ((start.getDay() + 6) % 7));
    return start;
}

const weeks = Array.from({ length: 12 }, (_, i) => {
    const week = monday(new Date());
    week.setDate(week.getDate() - 7 * (11 - i));
    return week;
});
const viewed = RAW_DATA.filter((a) => a.first_viewed);
const firstViews = viewed.map((a) => monday(new Date(a.first_viewed)).getTime());

new Chart($("weeklyChart"), {
    type: "bar",
    data: {
        labels: weeks.map((week) => week.toLocaleDateString([], { day: "numeric", month: "short" })),
        datasets: [bars("Applications first viewed", "#257de0", weeks.map((week) => firstViews.filter((t) => t === week.getTime()).length))],
    },
    options: {
        maintainAspectRatio: false,
        layout: { padding: { top: 20 } },
        interaction: { mode: "index", intersect: false },
        plugins: { legend: { display: false } },
        scales: { x: nameAxis, y: countAxis },
    },
    plugins: [barValues],
});

const waits = viewed.filter((a) => a.date_applied)
    .map((a) => (new Date(a.first_viewed) - new Date(a.date_applied)) / 86400000)
    .filter((days) => days >= 0);
if (waits.length) {
    const average = (waits.reduce((a, b) => a + b) / waits.length).toFixed(1);
    const returned = RAW_DATA.filter((a) => a.views > 1).length;
    $("viewingNote").textContent = `On average, the first view came ${average} days after applying. ${returned} of ${viewed.length} viewed applications had more than one visit.`;
}

/* Results by position: one hue, darker at each step closer to a call. */

const positions = new Map();
RAW_DATA.forEach((a) => {
    const counts = positions.get(a.position) || [0, 0, 0];
    counts[0] += 1;
    counts[1] += a.viewed ? 1 : 0;
    counts[2] += a.outcome === "got_call" ? 1 : 0;
    positions.set(a.position, counts);
});
const top8 = [...positions].sort((a, b) => b[1][0] - a[1][0]).slice(0, 8);
const count = (step) => top8.map(([, counts]) => counts[step]);
if (positions.size > 8) $("positionNote").textContent = "The 8 you apply for most, out of " + positions.size;
$("positionChart").parentElement.style.height = 80 + Math.max(top8.length, 2) * 64 + "px";

new Chart($("positionChart"), {
    type: "bar",
    data: {
        labels: top8.map(([name]) => name),
        datasets: [bars("Applied", "#84b9f3", count(0)), bars("Viewed", "#257de0", count(1)), bars("Got a call", "#0e3d7e", count(2))],
    },
    options: {
        indexAxis: "y",
        maintainAspectRatio: false,
        layout: { padding: { right: 24 } },
        interaction: { mode: "index", axis: "y", intersect: false },
        plugins: { legend: { position: "top", align: "start", labels: { boxWidth: 12, boxHeight: 12 } } },
        scales: { x: countAxis, y: nameAxis },
    },
    plugins: [barValues],
});
