(function () {
    "use strict";

    function start() {
        const box = document.getElementById("schedule-clash-warning");
        if (!box) {
            return;
        }

        const url = box.dataset.checkUrl;
        const quoteId = box.dataset.quoteId;
        const startDate = document.getElementById("id_scheduled_start_0");
        const startTime = document.getElementById("id_scheduled_start_1");
        const endDate = document.getElementById("id_scheduled_end_0");
        const endTime = document.getElementById("id_scheduled_end_1");

        if (!startDate || !startTime) {
            return;
        }

        const quietClass = "text-sm font-semibold";
        const clashClass = "text-sm font-semibold p-3 rounded border border-amber-400 bg-amber-100 text-amber-900";
        const clearClass = "text-sm font-semibold p-3 rounded border border-emerald-400 bg-emerald-50 text-emerald-800";

        function joined(dateField, timeField) {
            if (!dateField || !timeField) {
                return "";
            }
            const date = dateField.value.trim();
            const time = timeField.value.trim();
            if (!date || !time) {
                return "";
            }
            return date + "T" + time;
        }

        function show(text, className) {
            box.textContent = text;
            box.className = className;
        }

        function render(clashes) {
            if (!clashes.length) {
                show("No other job is booked in this time.", clearClass);
                return;
            }
            const parts = clashes.map(function (clash) {
                const window = clash.start + (clash.end ? " to " + clash.end : "");
                return "#" + clash.id + " " + clash.customer + " (" + window + ")";
            });
            show("This time overlaps " + parts.join(", ") + ".", clashClass);
        }

        async function check() {
            const start = joined(startDate, startTime);
            if (!start) {
                show("", quietClass);
                return;
            }
            const params = new URLSearchParams({
                start: start,
                end: joined(endDate, endTime) || start,
            });
            if (quoteId) {
                params.set("exclude", quoteId);
            }
            try {
                const response = await fetch(url + "?" + params.toString());
                if (!response.ok) {
                    return;
                }
                const data = await response.json();
                render(data.clashes || []);
            } catch (error) {
                show("", quietClass);
            }
        }

        let timer = null;
        function scheduleCheck() {
            window.clearTimeout(timer);
            timer = window.setTimeout(check, 250);
        }

        [startDate, startTime, endDate, endTime].forEach(function (field) {
            if (!field) {
                return;
            }
            field.addEventListener("input", scheduleCheck);
            field.addEventListener("change", scheduleCheck);
        });

        check();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
