/* Dashboard. RAW_DATA is set by dashboard.html. */

const $ = (id) => document.getElementById(id);

// Text is always added as text, never as HTML, so nothing typed into a form can run here.
function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((child) => child !== null));
    return node;
}

const note = (text) => el("span", { className: "meta" }, text);
const percent = (part, whole) => (whole ? Math.round((part / whole) * 100) : 0) + "% of applications";
const shortDate = (date) => date.toLocaleDateString([], { day: "numeric", month: "short" });

const OUTCOMES = { pending: "Pending", got_call: "Got a call", rejected: "Rejected", no_response: "No response" };

// They looked, there's no outcome yet, and the owner hasn't followed up.
const needsFollowUp = (a) => a.viewed && a.outcome === "pending" && !a.followed_up;

/* Cells */

function postForm(action, id, ...children) {
    return el("form", { action, method: "post" }, el("input", { type: "hidden", name: "application_id", value: id }), ...children);
}

function fitText(a) {
    if (a.assessment_status === "failed") return "Resume fit: try again";
    if (a.total_score !== null) return "Resume fit: " + a.total_score + " / 100";
    return a.has_active_context ? "Check resume fit" : "Add job description";
}

function companyCell(a) {
    return el("div", {}, el("strong", {}, a.company_name),
        note(a.position), a.person_name ? note("Contact: " + a.person_name) : null,
        el("a", { href: "/admin/context/" + a.id, className: "meta" }, fitText(a)));
}

function visitsCell(a) {
    if (!a.viewed) return note("Not viewed");
    return el("div", {}, a.views + (a.views === 1 ? " visit" : " visits"),
        a.views > 1 ? note("High intent") : null, note("First on " + shortDate(new Date(a.first_viewed))));
}

function outcomeCell(a) {
    const select = el("select", { name: "outcome", className: "outcome-select", ariaLabel: "Outcome for " + a.company_name },
        ...Object.entries(OUTCOMES).map(([value, label]) => el("option", { value }, label)));
    select.value = a.outcome;
    select.addEventListener("change", () => select.form.submit());
    return postForm("/dashboard/update-outcome", a.id, select);
}

function followUpCell(a) {
    return postForm("/dashboard/update-follow-up", a.id,
        el("input", { type: "hidden", name: "followed_up", value: String(!a.followed_up) }),
        a.followed_up ? el("span", {}, "Done ") : null,
        el("button", { type: "submit", className: a.followed_up ? "plain" : "" }, a.followed_up ? "Undo" : "Mark done"));
}

function renderRows(body, data, emptyText) {
    const rows = data.map((a) => {
        const cells = {
            Company: companyCell(a),
            Applied: a.date_applied ? shortDate(new Date(a.date_applied + "T00:00")) : "–",
            Visits: visitsCell(a),
            Outcome: outcomeCell(a),
            "Follow-up": followUpCell(a),
        };
        return el("tr", {}, ...Object.entries(cells).map(([label, content]) => {
            const cell = el("td", {}, content);
            cell.dataset.label = label;
            return cell;
        }));
    });
    body.replaceChildren(...(rows.length ? rows : [el("tr", {}, el("td", { colSpan: 5 }, emptyText))]));
}

/* Page */

const FILTERS = ["filterSearch", "filterOutcome", "filterStatus"];

function refresh() {
    const [search, outcome, status] = FILTERS.map((id) => $(id).value.trim().toLowerCase());
    const data = RAW_DATA.filter((a) =>
        [a.company_name, a.position, a.person_name].join(" ").toLowerCase().includes(search)
        && (!outcome || a.outcome === outcome)
        && (!status || a.viewed === (status === "viewed")));

    const viewed = data.filter((a) => a.viewed).length;
    const calls = data.filter((a) => a.outcome === "got_call").length;
    $("statTotalApps").textContent = data.length;
    $("statViewedCount").textContent = viewed;
    $("statViewRate").textContent = percent(viewed, data.length);
    $("statCallsCount").textContent = calls;
    $("statCallRate").textContent = percent(calls, data.length);

    const filtered = FILTERS.some((id) => $(id).value);
    // Best resume fit first; the rest stay newest first.
    const due = data.filter(needsFollowUp).sort((a, b) => (b.total_score ?? -1) - (a.total_score ?? -1));
    renderRows($("followUpBody"), due, filtered ? "None match these filters." : "Nobody to follow up with right now.");
    renderRows($("appTableBody"), data.filter((a) => !needsFollowUp(a)),
        filtered ? "None match these filters." : "No other applications.");
}

FILTERS.forEach((id) => $(id).addEventListener("input", refresh));
refresh();
