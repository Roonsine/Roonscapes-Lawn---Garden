(function () {
    "use strict";

    function clean(text) {
        return (text || "").replace(/\s+/g, " ").trim();
    }

    function makeLabel(name, address) {
        return [clean(name), clean(address)].filter(Boolean).join(" - ").slice(0, 100);
    }

    function bind(label, getName, getAddress, sources) {
        if (!label || label.dataset.propertyLabelBound === "1") {
            return;
        }
        label.dataset.propertyLabelBound = "1";

        function update() {
            const value = makeLabel(getName(), getAddress());
            if (!value) {
                return;
            }
            if (label.value.trim() === "" || label.dataset.autofilled === "1") {
                label.value = value;
                label.dataset.autofilled = "1";
            }
        }

        label.addEventListener("input", function () {
            label.dataset.autofilled = label.value === makeLabel(getName(), getAddress()) ? "1" : "";
        });
        label.addEventListener("blur", update);

        sources.forEach(function (source) {
            source.addEventListener("input", update);
            source.addEventListener("change", update);
        });
        update();
    }

    function setupStandalone() {
        const customer = document.getElementById("id_customer");
        const address = document.getElementById("id_service_address");
        const label = document.getElementById("id_label");
        if (!customer || !address || !label) {
            return;
        }
        const getName = function () {
            const option = customer.options[customer.selectedIndex];
            return option ? option.textContent : "";
        };
        bind(label, getName, function () { return address.value; }, [customer, address]);
    }

    function setupInlines() {
        const customerName = document.getElementById("id_name");
        document.querySelectorAll('[name$="-service_address"]').forEach(function (address) {
            const prefix = address.name.slice(0, -"-service_address".length);
            const label = document.querySelector('[name="' + prefix + '-label"]');
            if (!label) {
                return;
            }
            const getName = function () { return customerName ? customerName.value : ""; };
            const sources = customerName ? [address, customerName] : [address];
            bind(label, getName, function () { return address.value; }, sources);
        });
    }

    function setupAll() {
        setupStandalone();
        setupInlines();
    }

    document.addEventListener("formset:added", setupAll);
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", setupAll);
    } else {
        setupAll();
    }
})();
