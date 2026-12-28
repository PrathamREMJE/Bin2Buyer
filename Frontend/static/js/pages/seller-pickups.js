document.addEventListener("DOMContentLoaded", function () {
    const filterPanel = document.querySelector("[data-pickup-filters]");
    const searchInput = document.getElementById("pickup-search");
    const statusSelect = document.getElementById("pickup-status");
    const rows = Array.from(document.querySelectorAll("[data-pickup-row]"));
    const resultCount = document.querySelector("[data-pickup-count]");
    const emptyResults = document.querySelector("[data-pickup-empty]");

    if (!filterPanel || !searchInput || !statusSelect || !rows.length) return;

    function updatePickupResults() {
        const query = searchInput.value.trim().toLocaleLowerCase();
        const selectedStatus = statusSelect.value;
        let visibleCount = 0;

        rows.forEach(function (row) {
            const matchesText = (row.dataset.search || "").toLocaleLowerCase().includes(query);
            const matchesStatus = !selectedStatus || row.dataset.status === selectedStatus;
            const isVisible = matchesText && matchesStatus;
            row.hidden = !isVisible;
            if (isVisible) visibleCount += 1;
        });

        if (resultCount) {
            resultCount.textContent = visibleCount + " of " + rows.length + " request" + (rows.length === 1 ? "" : "s");
        }
        if (emptyResults) emptyResults.hidden = visibleCount !== 0;
    }

    filterPanel.hidden = false;
    searchInput.addEventListener("input", updatePickupResults);
    statusSelect.addEventListener("change", updatePickupResults);
    updatePickupResults();
});
