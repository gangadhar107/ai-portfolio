/* Shared by the private pages. */

// An error shown in reply to a form takes the address of the form's own page. Otherwise
// reloading or going back to it makes the browser ask to send the form again.
const formError = document.querySelector("[data-page-url]");
if (formError) history.replaceState(null, "", formError.dataset.pageUrl);

// Show times in the owner's own time zone.
function showLocalTimes(root) {
    root.querySelectorAll("time[datetime*='T']").forEach((t) => {
        t.textContent = new Date(t.dateTime).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    });
}
showLocalTimes(document);

// Slow forms say what they're doing, and can't be sent twice.
document.addEventListener("submit", (event) => {
    const button = event.target.querySelector("button[data-busy]");
    if (!button) return;
    button.dataset.label = button.textContent;
    button.textContent = button.dataset.busy;
    button.disabled = true;
});

// Undo that when the browser's back button restores the page.
window.addEventListener("pageshow", () => {
    document.querySelectorAll("button[data-label]").forEach((button) => {
        button.textContent = button.dataset.label;
        button.disabled = false;
    });
});

const refLink = document.getElementById("refLink");
if (refLink) {
    refLink.addEventListener("click", async () => {
        await navigator.clipboard.writeText(refLink.dataset.link);
        refLink.textContent = "Copied";
    });
}

/* Add an application */

// The application is already saved, so its link shows at once and the check follows.
async function checkFit(status) {
    const id = status.dataset.application;
    const page = "/admin/context/" + id;
    let message = "The fit check didn’t finish.";
    try {
        const response = await fetch("/admin/assess-fit", {
            method: "POST",
            headers: { Accept: "application/json" },
            body: new URLSearchParams({ application_id: id }),
        });
        const answer = await response.json();
        if (answer.ok) {
            const html = await (await fetch(page)).text();
            const result = new DOMParser().parseFromString(html, "text/html").getElementById("fitResult");
            showLocalTimes(result);
            document.getElementById("fitResult").replaceChildren(...result.childNodes);
            status.textContent = "Fit check finished. The result is below.";
            return;
        }
        message = answer.message;
    } catch (error) {
        console.error(error);
    }
    const link = document.createElement("a");
    link.href = page;
    link.textContent = "Open this application’s fit page";
    status.replaceChildren(message + " ", link);
}

const fitStatus = document.getElementById("fitStatus");
if (fitStatus) checkFit(fitStatus);

const channel = document.getElementById("outreach_channel");
if (channel) {
    const showContactFields = () => {
        document.querySelectorAll("[data-channels]").forEach((field) => {
            field.hidden = !field.dataset.channels.split(" ").includes(channel.value);
        });
    };
    channel.addEventListener("change", showContactFields);
    window.addEventListener("pageshow", showContactFields);

    // Fill in the type of role from the position, unless the owner has chosen one.
    const ROLE_WORDS = [
        [/founder/i, "founders_office"],
        [/product manager|\bapm\b/i, "apm"],
        [/product analyst/i, "product_analyst"],
        [/business analyst/i, "business_analyst"],
        [/data analyst/i, "data_analyst"],
        [/\b(ai|ml|llm|genai)\b|machine learning/i, "ai_engineer"],
    ];
    const role = document.getElementById("role_category");
    let chosen = false;
    role.addEventListener("change", () => { chosen = true; });
    document.getElementById("position").addEventListener("input", (event) => {
        if (chosen) return;
        const match = ROLE_WORDS.find(([words]) => words.test(event.target.value));
        role.value = match ? match[1] : "";
    });
}
