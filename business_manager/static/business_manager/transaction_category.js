(function () {
    function initCategoryFilter() {
        const typeSelect = document.getElementById('id_transaction_type');
        const categorySelect = document.getElementById('id_category');

        if (!typeSelect || !categorySelect) {
            return;
        }

        function firstEnabledOption() {
            return Array.from(categorySelect.options).find(function (option) {
                const group = option.parentElement;
                return !(group && group.tagName === 'OPTGROUP' && group.disabled);
            });
        }

        function applyFilter() {
            const isIncome = typeSelect.value === 'income';
            Array.from(categorySelect.querySelectorAll('optgroup')).forEach(function (group) {
                const groupIsIncome = group.label === 'Income';
                group.disabled = isIncome ? !groupIsIncome : groupIsIncome;
            });

            const selected = categorySelect.options[categorySelect.selectedIndex];
            const selectedGroup = selected && selected.parentElement;
            if (selectedGroup && selectedGroup.tagName === 'OPTGROUP' && selectedGroup.disabled) {
                const fallback = firstEnabledOption();
                if (fallback) {
                    categorySelect.value = fallback.value;
                }
            }
        }

        typeSelect.addEventListener('change', applyFilter);
        applyFilter();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initCategoryFilter);
    } else {
        initCategoryFilter();
    }
})();
