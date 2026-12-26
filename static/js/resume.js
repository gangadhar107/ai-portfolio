/* Reads a resume PDF in the browser. The file is never uploaded; only the text is saved. */

const file = document.getElementById("resume_file");
const text = document.getElementById("resume_text");
const report = document.getElementById("resumeReport");

const PDFJS = "/static/vendor/pdfjs/";
const MAX_FILE_MB = 10;

async function readPdf(chosen) {
    // Loaded only when a file is chosen, because it's large.
    const pdfjs = await import(PDFJS + "pdf.min.js");
    pdfjs.GlobalWorkerOptions.workerSrc = PDFJS + "pdf.worker.min.js";
    const task = pdfjs.getDocument({ data: await chosen.arrayBuffer() });
    try {
        const pdf = await task.promise;
        const pages = [];
        for (let n = 1; n <= pdf.numPages; n++) {
            const content = await (await pdf.getPage(n)).getTextContent();
            pages.push(content.items.map((item) => item.str + (item.hasEOL ? "\n" : "")).join(""));
        }
        return { text: pages.join("\n\n").trim(), pages: pages.length };
    } finally {
        await task.destroy();
    }
}

function findProblems(value) {
    const words = value.split(/\s+/).filter(Boolean).length;
    if (words < 50) return ["Almost no text could be read. The resume may be an image or a scan, and an applicant tracking system may not be able to read it either. Export it again from Word or Google Docs."];
    const problems = [];
    if (!/[\w.+-]+@[\w-]+\.\w/.test(value)) problems.push("No email address was found as text. Write it out in full instead of using only an icon or a link.");
    const phones = value.match(/\+?\(?\d[\d \t().-]{8,}\d/g) || [];
    if (!phones.some((p) => p.replace(/\D/g, "").length >= 10)) problems.push("No phone number was found as text.");
    if (value.length > text.maxLength) problems.push("The text is longer than " + text.maxLength.toLocaleString() + " characters, so the end was cut off.");
    return problems;
}

function show(message, problems = []) {
    const line = document.createElement("p");
    line.textContent = message;
    const list = document.createElement("ul");
    list.className = "steps";
    problems.forEach((problem) => {
        const item = document.createElement("li");
        item.textContent = problem;
        list.append(item);
    });
    report.replaceChildren(line, ...(problems.length ? [list] : []));
    report.hidden = false;
}

file.addEventListener("change", async () => {
    const chosen = file.files[0];
    if (!chosen) return;
    if (chosen.size > MAX_FILE_MB * 1024 * 1024) {
        show("That file is larger than " + MAX_FILE_MB + " MB. A resume is usually well under 1 MB.");
        return;
    }
    show("Reading the PDF…");
    try {
        const result = await readPdf(chosen);
        const problems = findProblems(result.text);
        text.value = result.text.slice(0, text.maxLength);
        const words = result.text.split(/\s+/).filter(Boolean).length;
        const name = document.getElementById("file_name");
        if (name) name.value = chosen.name;
        show(`Read ${words} words from ${result.pages} ${result.pages === 1 ? "page" : "pages"}. `
            + (words < 50 ? "" : "The box below shows what a computer reads. Check that it’s complete and in the right order, then save."), problems);
    } catch (error) {
        console.error(error);
        show("This file couldn’t be read. Check that it’s a PDF and has no password, or paste the text instead.");
    }
});
