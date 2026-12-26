/* First-party page tracking. Not loaded on the owner's own browsers (see site.html).
   Every send carries the whole state of this page view, so a lost or repeated send does no harm. */
(function () {
    const IDLE_AFTER_MS = 60000;
    const FLUSH_EVERY_S = 15;

    const params = new URLSearchParams(location.search);
    const state = {
        view_id: crypto.randomUUID(),
        path: location.pathname,
        referrer: document.referrer.slice(0, 500),
        ref: (params.get("ref") || "").slice(0, 32),
        utm_source: (params.get("utm_source") || "").slice(0, 100),
        utm_medium: (params.get("utm_medium") || "").slice(0, 100),
        utm_campaign: (params.get("utm_campaign") || "").slice(0, 100),
        active_seconds: 0,
        max_scroll: 0,
        events: []
    };
    let lastSent = "";
    let lastInput = Date.now();

    function send() {
        const body = JSON.stringify(state);
        if (body === lastSent) return;
        lastSent = body;
        // A beacon survives the page closing; fetch is the fallback.
        const blob = new Blob([body], { type: "application/json" });
        if (navigator.sendBeacon && navigator.sendBeacon("/collect", blob)) return;
        fetch("/collect", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: body,
            keepalive: true
        }).catch(function () { });
    }

    function record(name, label) {
        if (!label || state.events.length >= 50) return;
        label = label.slice(0, 200);
        if (state.events.some(function (e) { return e.name === name && e.label === label; })) return;
        state.events.push({ name: name, label: label });
        if (typeof window.gtag === "function") window.gtag("event", name, { label: label });
    }

    function updateScroll() {
        const height = document.documentElement.scrollHeight;
        const seen = Math.min(100, Math.round((scrollY + innerHeight) / height * 100));
        state.max_scroll = Math.max(state.max_scroll, seen);
    }

    // Records an element once it has stayed in view for the given time.
    function watch(selector, attribute, name, ms) {
        const timers = new Map();
        const observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
                const inView = entry.intersectionRatio >= 0.5 || entry.intersectionRect.height >= innerHeight * 0.5;
                if (!inView) {
                    clearTimeout(timers.get(entry.target));
                    timers.delete(entry.target);
                } else if (!timers.has(entry.target)) {
                    timers.set(entry.target, setTimeout(function () {
                        if (!document.hidden) record(name, entry.target.getAttribute(attribute));
                    }, ms));
                }
            });
        }, { threshold: [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.75, 1] });
        document.querySelectorAll(selector).forEach(function (el) { observer.observe(el); });
    }

    function onClick(event) {
        const link = event.target.closest && event.target.closest("a[href]");
        if (!link) return;
        const contact = link.getAttribute("data-contact");
        if (contact) {
            record("contact_click", contact);
        } else if (link.host && link.host !== location.host) {
            record("outbound_click", link.host + link.pathname);
        } else {
            return;
        }
        send();
    }

    ["pointerdown", "pointermove", "keydown", "scroll", "touchstart"].forEach(function (type) {
        addEventListener(type, function () { lastInput = Date.now(); }, { passive: true });
    });
    addEventListener("scroll", updateScroll, { passive: true });
    document.addEventListener("click", onClick);
    document.addEventListener("auxclick", onClick);
    document.addEventListener("visibilitychange", function () { if (document.hidden) send(); });
    addEventListener("pagehide", send);

    // Counts time only while the page is visible and the visitor was active in the last minute.
    setInterval(function () {
        if (document.hidden || Date.now() - lastInput > IDLE_AFTER_MS) return;
        state.active_seconds += 1;
        if (state.active_seconds % FLUSH_EVERY_S === 0) send();
    }, 1000);

    watch("[data-section]", "data-section", "section_seen", 2000);
    watch("[data-project]", "data-project", "project_seen", 3000);
    updateScroll();
    send();
})();
