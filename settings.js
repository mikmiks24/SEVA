/* =====================================
   SEVA SETTINGS (load BEFORE app.js)

   Works on its own. Optional hooks into app.js:
   - showPage()   -> opening page
   - sevaNotify() -> call from simulateSensorData()
===================================== */
/* =====================================
   SEVA SETTINGS (load BEFORE app.js)

   Works on its own. Optional hooks into app.js:
   - showPage()   -> opening page
   - buildings    -> "buildings monitored" count
   - sevaNotify() -> call from simulateSensorData()
===================================== */
(function () {
    "use strict";

    var KEY = "seva-prefs-v1";
    var CUSTOM_KEY = "seva-custom-ringtone";

    function getCustom() {
        try { return JSON.parse(localStorage.getItem(CUSTOM_KEY)); } catch (e) { return null; }
    }

    var DEFAULTS = {
        alertLevel: "all", banner: true, sound: false, ringtone: "beep", volume: 70,
        theme: window.SEVA_DEFAULT_THEME || "light",
        legend: true, startPage: "dashboardView",
        name: "Authorized Personnel", email: "", twoFactor: false,
        location: "Barangay BF Homes, Parañaque City"
    };

    var prefs = Object.assign({}, DEFAULTS);

    try {
        var raw = localStorage.getItem(KEY);
        if (raw) Object.assign(prefs, JSON.parse(raw));
    } catch (e) { /* storage unavailable: use defaults */ }

    function $(s, r) { return (r || document).querySelector(s); }
    function $$(s, r) { return [].slice.call((r || document).querySelectorAll(s)); }
    function setText(id, t) { var el = document.getElementById(id); if (el) el.textContent = t; }


    /* ---------- Toast ---------- */

    var toastEl = document.createElement("div");
    toastEl.className = "st-toast";
    toastEl.setAttribute("role", "status");
    toastEl.setAttribute("aria-live", "polite");
    document.body.appendChild(toastEl);

    var toastTimer;
    function toast(message, kind, ms) {
        toastEl.textContent = message;
        toastEl.className = "st-toast show " + (kind || "");
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { toastEl.className = "st-toast"; }, ms || 1800);
    }


    /* ---------- Apply preferences ---------- */

    var mq = window.matchMedia("(prefers-color-scheme: dark)");

    function applyTheme() {
        var t = prefs.theme === "system" ? (mq.matches ? "dark" : "light") : prefs.theme;
        document.documentElement.setAttribute("data-theme", t);
    }
    if (mq.addEventListener) {
        mq.addEventListener("change", function () { if (prefs.theme === "system") applyTheme(); });
    }

    function initials(name) {
        return name.trim().split(/\s+/).slice(0, 2).map(function (w) { return w[0] || ""; }).join("").toUpperCase() || "?";
    }

    function applyAll() {
        applyTheme();
        document.body.classList.toggle("hide-legend", !prefs.legend);

        $$(".user-info").forEach(function (el) {
            var last = el.lastChild;
            if (last && last.nodeType === Node.TEXT_NODE) last.textContent = " " + prefs.name + " ";
        });

        setText("stAvatar", initials(prefs.name));
        $$("[data-location]").forEach(function (el) { el.textContent = prefs.location; });

        var box = document.getElementById("stToneBox");
        if (box) {
            box.hidden = !prefs.sound;
        }
        setText("stVolVal", prefs.volume + "%");
        var custom = getCustom();
        setText("stToneName", custom ? custom.name : "No file chosen");
    }

    function persist() {
        try {
            localStorage.setItem(KEY, JSON.stringify(prefs));
            return true;
        } catch (e) {
            return false;
        }
    }

    applyTheme();


    /* ---------- Alerts ---------- */

    var TONES = {
        beep:  [{ f: 880, t: 0, d: .4, w: "square" }],
        pulse: [{ f: 700, t: 0, d: .12, w: "square" }, { f: 700, t: .22, d: .12, w: "square" }, { f: 700, t: .44, d: .12, w: "square" }],
        chime: [{ f: 659, t: 0, d: .3, w: "sine" }, { f: 784, t: .25, d: .3, w: "sine" }, { f: 988, t: .5, d: .5, w: "sine" }],
        siren: [{ f: 600, to: 1000, t: 0, d: .5, w: "sawtooth" }, { f: 1000, to: 600, t: .5, d: .5, w: "sawtooth" }],
        alarm: [{ f: 800, t: 0, d: .15, w: "square" }, { f: 600, t: .15, d: .15, w: "square" }, { f: 800, t: .3, d: .15, w: "square" }, { f: 600, t: .45, d: .15, w: "square" }]
    };

    var audioCtx;

    function playRingtone(id) {
        var vol = Math.max(0, Math.min(100, Number(prefs.volume))) / 100;

        if (id === "custom") {
            var c = getCustom();
            if (c) {
                try {
                    var audio = new Audio(c.data);
                    audio.volume = vol;
                    var p = audio.play();
                    if (p && p.catch) p.catch(function () {});
                } catch (e) { /* audio blocked */ }
                return;
            }
            id = "beep";
        }

        try {
            audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
            var now = audioCtx.currentTime;
            (TONES[id] || TONES.beep).forEach(function (n) {
                var osc = audioCtx.createOscillator(), gain = audioCtx.createGain();
                osc.type = n.w;
                osc.frequency.setValueAtTime(n.f, now + n.t);
                if (n.to) osc.frequency.linearRampToValueAtTime(n.to, now + n.t + n.d);
                gain.gain.setValueAtTime(0.2 * vol, now + n.t);
                gain.gain.linearRampToValueAtTime(0, now + n.t + n.d);
                osc.connect(gain); gain.connect(audioCtx.destination);
                osc.start(now + n.t); osc.stop(now + n.t + n.d);
            });
        } catch (e) { /* audio blocked */ }
    }

    var lastSignature = "", lastTime = 0;

    // Call with the buildings array from app.js.
    window.sevaNotify = function (list) {
        if (prefs.alertLevel === "off") return;

        var rank = { Normal: 0, Elevated: 1, Breached: 2 };
        var min = prefs.alertLevel === "breached" ? 2 : 1;
        var hits = list.filter(function (b) { return rank[b.status] >= min; });
        if (hits.length === 0) return;

        var signature = hits.map(function (b) { return b.name + b.status; }).join("|");
        if (signature === lastSignature && Date.now() - lastTime < 60000) return;
        lastSignature = signature; lastTime = Date.now();

        var worst = hits.some(function (b) { return b.status === "Breached"; }) ? "Breached" : "Elevated";
        var names = hits.map(function (b) { return b.name; }).join(", ");

        if (prefs.banner) toast(worst + ": " + names, worst === "Breached" ? "err" : "warn", 5000);
        if (prefs.sound) playRingtone(prefs.ringtone);
    };


    /* ---------- Page wiring ---------- */

    document.addEventListener("DOMContentLoaded", function () {

        var view = document.getElementById("settingsView");

        applyAll();

        if (prefs.startPage !== "dashboardView" && typeof showPage === "function") {
            setTimeout(function () { showPage(prefs.startPage); }, 0);
        }

        if (!view) return;


        // Fill the form from saved preferences
        $$("[data-pref]", view).forEach(function (el) {
            var k = el.dataset.pref;
            if (el.type === "checkbox") el.checked = !!prefs[k];
            else if (el.type === "radio") el.checked = el.value === prefs[k];
            else el.value = prefs[k];
        });
        applyAll();


        // Autosave on every change
        view.addEventListener("change", function (e) {
            var el = e.target, k = el.dataset && el.dataset.pref;
            if (!k) return;

            if (el.type === "checkbox") prefs[k] = el.checked;
            else if (k === "name" || k === "location") {
                prefs[k] = el.value.trim() || DEFAULTS[k];
                el.value = prefs[k];
            } else prefs[k] = el.value;

            applyAll();
            if (k === "ringtone") playRingtone(el.value);
            if (k === "volume") playRingtone(prefs.ringtone);
            if (persist()) toast("Saved"); else toast("Could not save in this browser", "err", 3000);
        });


        // Category tabs
        var tabs = $$(".st-tab", view), panels = $$(".st-panel", view);

        function showTab(name) {
            tabs.forEach(function (t) {
                var on = t.dataset.tab === name;
                t.classList.toggle("active", on);
                t.setAttribute("aria-current", on ? "true" : "false");
            });
            panels.forEach(function (p) { p.classList.toggle("active", p.dataset.panel === name); });
        }
        tabs.forEach(function (t) { t.addEventListener("click", function () { showTab(t.dataset.tab); }); });
        showTab("notifications");


        // Search across every section
        var layout = $("#stLayout", view), empty = $("#stEmpty", view);

        $("#stSearch", view).addEventListener("input", function (e) {
            var q = e.target.value.trim().toLowerCase(), anyVisible = false;
            layout.classList.toggle("searching", q !== "");

            panels.forEach(function (p) {
                var hit = false;
                $$(".st-row", p).forEach(function (row) {
                    var match = q === "" || row.textContent.toLowerCase().indexOf(q) !== -1;
                    row.classList.toggle("st-hide", !match);
                    hit = hit || match;
                });
                p.classList.toggle("st-hide", q !== "" && !hit);
                anyVisible = anyVisible || hit;
            });

            empty.hidden = q === "" || anyVisible;
        });


        // Ringtones: preview buttons, live volume label, custom upload
        $$(".st-play", view).forEach(function (b) {
            b.addEventListener("click", function () { playRingtone(b.dataset.play); });
        });

        view.addEventListener("input", function (e) {
            if (e.target.dataset && e.target.dataset.pref === "volume") setText("stVolVal", e.target.value + "%");
        });

        var fileInput = $("#stToneFile", view);

        fileInput.addEventListener("change", function () {
            var f = fileInput.files[0];
            if (!f) return;
            if (!/^audio\//.test(f.type)) return toast("Please choose an audio file", "err", 3000);
            if (f.size > 600 * 1024) return toast("File is too large. Choose one under 600 KB.", "err", 3500);

            var reader = new FileReader();
            reader.onload = function () {
                try {
                    localStorage.setItem(CUSTOM_KEY, JSON.stringify({ name: f.name, data: reader.result }));
                } catch (err) {
                    return toast("Could not store this file in your browser", "err", 3500);
                }
                prefs.ringtone = "custom";
                $$("[data-pref=ringtone]", view).forEach(function (el) { el.checked = el.value === "custom"; });
                applyAll(); persist(); toast("Custom ringtone set"); playRingtone("custom");
            };
            reader.readAsDataURL(f);
            fileInput.value = "";
        });


        // Password
        var pwNew = $("#pwNew", view), pwBar = $("#pwBar", view), pwLabel = $("#pwLabel", view), pwMsg = $("#pwMsg", view);
        var colors = ["#DC3545", "#DC3545", "#E5A000", "#198754", "#198754"];
        var words = ["Too short", "Weak", "Fair", "Good", "Strong"];

        function strength(p) {
            var s = 0;
            if (p.length >= 8) s++;
            if (/[a-z]/.test(p) && /[A-Z]/.test(p)) s++;
            if (/\d/.test(p)) s++;
            if (/[^A-Za-z0-9]/.test(p)) s++;
            return p.length >= 12 && s >= 3 ? 4 : s;
        }

        pwNew.addEventListener("input", function () {
            var p = pwNew.value, s = strength(p);
            pwBar.style.width = p ? Math.max(s, 1) * 25 + "%" : "0";
            pwBar.style.background = colors[s];
            pwLabel.textContent = p ? words[s] : "Enter a new password";
        });

        function pwSay(text, cls) { pwMsg.textContent = text; pwMsg.className = cls || ""; }

        $("#pwSave", view).addEventListener("click", function () {
            var oldP = $("#pwOld", view).value, newP = pwNew.value, conf = $("#pwConfirm", view).value;

            if (!oldP) return pwSay("Enter your current password.", "err");
            if (newP.length < 8) return pwSay("New password needs at least 8 characters.", "err");
            if (newP !== conf) return pwSay("Passwords do not match.", "err");

            // Demo only: send these values to your backend here.
            ["#pwOld", "#pwNew", "#pwConfirm"].forEach(function (s) { $(s, view).value = ""; });
            pwBar.style.width = "0"; pwLabel.textContent = "Enter a new password";
            pwSay("");
            toast("Password updated");
        });

        $("#stSignOut", view).addEventListener("click", function () {
            toast("Signed out of other devices");
        });
    });
})();