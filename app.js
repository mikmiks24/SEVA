
// =====================================
// BUILDING INFORMATION
// =====================================

const buildings = [

    {
        id: 1,
        name: "Barangay Hall",
        location: "BF Homes, Parañaque",
        latitude: 14.4485,
        longitude: 121.0190,
        tolerance: 2.0,
        pga: 0,
        magnitude: "N/A",
        status: "Normal"
    },

    {
        id: 2,
        name: "Community Center",
        location: "BF Homes, Parañaque",
        latitude: 14.4500,
        longitude: 121.0210,
        tolerance: 2.0,
        pga: 0,
        magnitude: "N/A",
        status: "Normal"
    },

    {
        id: 3,
        name: "School Building",
        location: "BF Homes, Parañaque",
        latitude: 14.4460,
        longitude: 121.0170,
        tolerance: 2.0,
        pga: 0,
        magnitude: "N/A",
        status: "Normal"
    }

];


// =====================================
// GLOBAL VARIABLES
// =====================================

const SEVA_API_BASE =
    typeof window.SEVA_API_BASE === "string"
        ? window.SEVA_API_BASE
        : (window.location.protocol === "file:" ? "http://127.0.0.1:8000" : "");

const G_TO_MS2 = 9.80665;
const RELAY_POLL_INTERVAL_MS = 1000;
const RMS_GATE_MS2 = 0.015 * G_TO_MS2;
const WARN_DELTA_MS2 = 0.08 * G_TO_MS2;
const CRIT_DELTA_MS2 = 0.20 * G_TO_MS2;

function isCriticalState(state) {
    const s = String(state || "").toUpperCase();
    return s === "CRIT" || s === "CRITICAL";
}

function isWarningState(state) {
    const s = String(state || "").toUpperCase();
    return s === "WARN" || s === "WARNING";
}

let latestRelayTelemetry = null;
let pendingControlAction = null;
let controlRequestInFlight = false;
let historyRecords = [];
let importedHistoryRecords = [];
let visibleHistoryRecords = [];

let latestPGAReading = 0;
let waveformPhase = 0;
let waveformTimer = null;

const PGA_WAVEFORM_POINTS = 90;
const PGA_WAVEFORM_INTERVAL_MS = 100;

const MAP_HOME_CENTER = [14.4482, 121.0190];
const MAP_HOME_ZOOM = 16;

const maps = {};
const mapMarkers = {};
const mapFullscreenButtons = {};
const seismicCharts = {};
let mapShortcutsBound = false;


// =====================================
// HTML ESCAPING
// =====================================

function escapeHTML(value) {

    return String(value ?? "").replace(/[&<>"']/g, character => {

        const replacements = {
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;"
        };

        return replacements[character];

    });

}


// =====================================
// PAGE NAVIGATION
// =====================================

function showPage(pageId) {

    document.querySelectorAll(".page-view").forEach(page => {
        page.classList.add("hidden");
    });

    const selectedPage = document.getElementById(pageId);

    if (!selectedPage) {
        console.warn("Page not found:", pageId);
        return;
    }

    selectedPage.classList.remove("hidden");

    document.querySelectorAll(".sidebar nav a").forEach(link => {
        link.classList.remove("active");
    });

    const activeLink = document.querySelector(
        `.sidebar nav a[data-page="${pageId}"]`
    );

    if (activeLink) {
        activeLink.classList.add("active");
    }

    const visibleMapId = {
        dashboardView: "map",
        activityMonitoringView: "activityMap"
    }[pageId];

    if (visibleMapId) {

        setTimeout(() => {

            if (maps[visibleMapId]) {
                maps[visibleMapId].invalidateSize();
            }

            const visibleChartId = pageId === "dashboardView"
                ? "seismicChart"
                : "activityChart";

            if (seismicCharts[visibleChartId]) {
                seismicCharts[visibleChartId].resize();
                seismicCharts[visibleChartId].update("none");
            }

        }, 150);

    }

    window.scrollTo({
        top: 0,
        behavior: "smooth"
    });

}


// =====================================
// SIDEBAR NAVIGATION
// =====================================

function setupNavigation() {

    document.querySelectorAll(".sidebar nav a[data-page]")

        .forEach(link => {

            link.addEventListener("click", event => {

                event.preventDefault();

                showPage(link.dataset.page);

            });

        });

}


// =====================================
// HAMBURGER / SIDEBAR TOGGLE
// =====================================

function setupMenuToggle() {

    const menuToggle = document.getElementById("menuToggle");

    if (!menuToggle) return;

    function updateMenuButton() {

        const isCollapsed =
            document.body.classList.contains("sidebar-collapsed");

        menuToggle.setAttribute(
            "aria-expanded",
            String(!isCollapsed)
        );

        menuToggle.setAttribute(
            "aria-label",
            isCollapsed
                ? "Expand navigation menu"
                : "Collapse navigation menu"
        );

    }

    menuToggle.addEventListener("click", function () {

        document.body.classList.toggle("sidebar-collapsed");

        updateMenuButton();

    });

    document.querySelectorAll(".sidebar nav a[data-page]")

        .forEach(link => {

            link.addEventListener("click", function () {

                if (
                    window.matchMedia("(max-width: 600px)").matches
                ) {

                    document.body.classList.add("sidebar-collapsed");

                    updateMenuButton();

                }

            });

        });

    window.addEventListener("resize", function () {

        if (window.innerWidth > 600) {
            document.body.classList.remove("sidebar-collapsed");
        }

        updateMenuButton();

    });

    updateMenuButton();

}


// =====================================
// STATUS CLASSIFICATION
// =====================================

function determineStatus(pga, tolerance) {

    if (pga >= tolerance) {
        return "Breached";
    }

    if (pga >= tolerance * 0.60) {
        return "Elevated";
    }

    return "Normal";

}


// =====================================
// LEAFLET MAP INITIALIZATION
// =====================================

function recenterMap(mapId) {

    const mapInstance = maps[mapId];
    if (!mapInstance) return;
    mapInstance.setView(MAP_HOME_CENTER, MAP_HOME_ZOOM, { animate: true });

}


function syncFullscreenButtonState(mapId) {

    const mapElement = document.getElementById(mapId);
    const btn = mapFullscreenButtons[mapId];
    const mapInstance = maps[mapId];
    if (!mapElement) return;

    const isFs =
        document.fullscreenElement === mapElement ||
        mapElement.classList.contains("map-fullscreen");

    if (btn) {
        btn.classList.toggle("is-fullscreen", isFs);
        btn.setAttribute("aria-pressed", String(isFs));
        btn.title = isFs ? "Exit fullscreen" : "Fullscreen map";
        btn.innerHTML = isFs
            ? '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M8 3v3a2 2 0 0 1-2 2H3m18 0h-3a2 2 0 0 1-2-2V3m0 18v-3a2 2 0 0 1 2-2h3M3 16h3a2 2 0 0 1 2 2v3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'
            : '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    }

    if (mapInstance) {
        setTimeout(() => mapInstance.invalidateSize(), 120);
    }

}


function toggleMapFullscreen(mapId) {

    const mapElement = document.getElementById(mapId);
    if (!mapElement) return;

    const isNativeFs = document.fullscreenElement === mapElement;
    const isCssFs = mapElement.classList.contains("map-fullscreen");

    if (isNativeFs && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {
            mapElement.classList.remove("map-fullscreen");
            syncFullscreenButtonState(mapId);
        });
        return;
    }

    if (isCssFs) {
        mapElement.classList.remove("map-fullscreen");
        syncFullscreenButtonState(mapId);
        return;
    }

    if (mapElement.requestFullscreen) {
        mapElement.requestFullscreen().catch(() => {
            mapElement.classList.add("map-fullscreen");
            syncFullscreenButtonState(mapId);
        });
    } else {
        mapElement.classList.add("map-fullscreen");
        syncFullscreenButtonState(mapId);
    }

}


function setupMapShortcuts() {

    if (mapShortcutsBound) return;
    mapShortcutsBound = true;

    document.addEventListener("fullscreenchange", () => {
        Object.keys(maps).forEach(syncFullscreenButtonState);
    });

    document.addEventListener("keydown", event => {

        if (event.key === "Escape") {
            Object.keys(maps).forEach(id => {
                const el = document.getElementById(id);
                if (el && el.classList.contains("map-fullscreen")) {
                    el.classList.remove("map-fullscreen");
                    syncFullscreenButtonState(id);
                }
            });
            return;
        }

        if (event.key !== "Home") return;

        const target = event.target;
        const tag = target && target.tagName ? target.tagName.toUpperCase() : "";
        if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (target && target.isContentEditable)) {
            return;
        }

        const fsEl = document.fullscreenElement || document.querySelector(".map-fullscreen");
        if (fsEl && fsEl.id && maps[fsEl.id]) {
            event.preventDefault();
            recenterMap(fsEl.id);
            return;
        }

        const dashVisible = !document.getElementById("dashboardView")?.classList.contains("hidden");
        const activityVisible = !document.getElementById("activityMonitoringView")?.classList.contains("hidden");

        if (dashVisible && maps.map) {
            event.preventDefault();
            recenterMap("map");
        } else if (activityVisible && maps.activityMap) {
            event.preventDefault();
            recenterMap("activityMap");
        }

    });

}


function initializeMap(mapId = "map") {

    const mapElement = document.getElementById(mapId);

    if (!mapElement || typeof L === "undefined") {

        console.error(
            "Map initialization failed for:",
            mapId,
            "Check Leaflet."
        );

        return;

    }

    if (maps[mapId]) {
        return;
    }

    const mapInstance = L.map(mapId).setView(
        MAP_HOME_CENTER,
        MAP_HOME_ZOOM
    );

    L.tileLayer(
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        {
            maxZoom: 19,
            attribution:
                '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>',
            referrerPolicy: "strict-origin-when-cross-origin"
        }
    ).addTo(mapInstance);

    const HomeControl = L.Control.extend({
        options: { position: "topleft" },
        onAdd() {
            const container = L.DomUtil.create("div", "leaflet-bar leaflet-control seva-map-control");
            const link = L.DomUtil.create("a", "seva-map-btn", container);
            link.href = "#";
            link.setAttribute("role", "button");
            link.title = "Return to target view (Home)";
            link.setAttribute("aria-label", "Return map to target view");
            link.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
            L.DomEvent.disableClickPropagation(container);
            L.DomEvent.on(link, "click", event => {
                L.DomEvent.stop(event);
                recenterMap(mapId);
            });
            return container;
        }
    });

    const FullscreenControl = L.Control.extend({
        options: { position: "topright" },
        onAdd() {
            const container = L.DomUtil.create("div", "leaflet-bar leaflet-control seva-map-control");
            const link = L.DomUtil.create("a", "seva-map-btn", container);
            link.href = "#";
            link.setAttribute("role", "button");
            link.setAttribute("aria-pressed", "false");
            L.DomEvent.disableClickPropagation(container);
            L.DomEvent.on(link, "click", event => {
                L.DomEvent.stop(event);
                toggleMapFullscreen(mapId);
            });
            mapFullscreenButtons[mapId] = link;
            return container;
        }
    });

    mapInstance.addControl(new HomeControl());
    mapInstance.addControl(new FullscreenControl());

    maps[mapId] = mapInstance;
    mapMarkers[mapId] = {};

    syncFullscreenButtonState(mapId);
    setupMapShortcuts();
    updateMapMarkers();

}


// =====================================
// MAP MARKER COLORS
// =====================================

function getMarkerColor(status) {

    if (status === "Breached") {
        return "#DC3545";
    }

    if (status === "Elevated") {
        return "#E5A000";
    }

    if (status === "Offline") {
        return "#64748B";
    }

    return "#198754";

}


// =====================================
// UPDATE GPS MAP MARKERS
// =====================================

function updateMapMarkers() {

    if (
        Object.keys(maps).length === 0 ||
        typeof L === "undefined"
    ) {
        return;
    }

    buildings.forEach(building => {

        const markerColor = getMarkerColor(building.status);

        const markerIcon = L.divIcon({

            className: "",

            html: `
                <div style="
                    background: ${markerColor};
                    width: 18px;
                    height: 18px;
                    border: 3px solid white;
                    border-radius: 50%;
                    box-shadow: 0 1px 5px rgba(0,0,0,0.45);
                "></div>
            `,

            iconSize: [18, 18],
            iconAnchor: [9, 9]

        });

        const popupContent = `
            <strong>${escapeHTML(building.name)}</strong><br>
            Location: ${escapeHTML(building.location)}<br>
            PGA: ${Number(building.pga).toFixed(3)} m/s²<br>
            Tolerance: ${Number(building.tolerance).toFixed(2)} m/s²<br>
            Status: ${escapeHTML(building.status)}
        `;

        Object.entries(maps).forEach(([mapId, mapInstance]) => {

            const markersForMap = mapMarkers[mapId];

            if (markersForMap[building.id]) {

                markersForMap[building.id]
                    .setLatLng([
                        building.latitude,
                        building.longitude
                    ])
                    .setIcon(markerIcon)
                    .setPopupContent(popupContent);

            } else {

                markersForMap[building.id] = L.marker(
                    [
                        building.latitude,
                        building.longitude
                    ],
                    {
                        icon: markerIcon
                    }
                )
                .addTo(mapInstance)
                .bindPopup(popupContent);

            }

        });

    });

}


// =====================================
// BUILDING MONITORING FILTERS
// =====================================

const buildingFilters = {
    building: "all",
    search: ""
};


function getFilteredBuildings() {

    const search = buildingFilters.search.trim().toLowerCase();

    return buildings.filter(building => {

        const buildingMatch =
            buildingFilters.building === "all" ||
            String(building.id) === buildingFilters.building;

        const searchMatch =
            search === "" ||
            building.name.toLowerCase().includes(search) ||
            building.location.toLowerCase().includes(search);

        return buildingMatch && searchMatch;

    });

}


function formatCapture(timestamp) {

    if (!timestamp) {
        return "Waiting...";
    }

    const date = new Date(timestamp);

    return date.toLocaleDateString(undefined, {
        month: "short",
        day: "numeric",
        year: "numeric"
    }) + " · " + date.toLocaleTimeString();

}


function updateLastCapture() {

    const element = document.getElementById("bmLastCapture");

    if (!element) return;

    const latest = Math.max(
        0,
        ...buildings.map(b => b.lastCapture || 0)
    );

    element.textContent = formatCapture(latest);

}


// =====================================
// UPDATE BUILDING TABLES
// =====================================

function updateBuildingTable() {

    const dashboardTable = document.getElementById("buildingTable");

    if (dashboardTable) {

        dashboardTable.innerHTML = buildings.map(building => `
            <tr>
                <td>${escapeHTML(building.name)}</td>
                <td>${escapeHTML(building.location)}</td>
                <td>${Number(building.pga).toFixed(3)} m/s²</td>
                <td>${Number(building.tolerance).toFixed(2)} m/s²</td>
                <td>${escapeHTML(building.magnitude)}</td>
                <td>
                    <span class="status ${building.status}">
                        ${building.status === "Breached" ? "Threshold Breached" : building.status}
                    </span>
                </td>
            </tr>
        `).join("");

    }

    const pageTable = document.getElementById("buildingTablePage");

    if (!pageTable) return;

    const list = getFilteredBuildings();

    if (list.length === 0) {

        pageTable.innerHTML = `
            <tr>
                <td colspan="7" class="empty-state">
                    No buildings match the selected filters.
                </td>
            </tr>
        `;

    } else {

        pageTable.innerHTML = list.map(building => {

            const percent = Math.min(
                (building.pga / building.tolerance) * 100,
                100
            );

            const displayedStatus = building.status === "Breached"
                ? "Threshold Breached"
                : building.status;

            return `
                <tr>
                    <td><strong>${escapeHTML(building.name)}</strong></td>
                    <td>${escapeHTML(building.location)}</td>
                    <td class="pga-cell">
                        ${Number(building.pga).toFixed(3)} m/s²
                        <div class="pga-bar">
                            <div class="pga-fill fill-${building.status}"
                                 style="width:${percent.toFixed(0)}%"></div>
                        </div>
                    </td>
                    <td>${Number(building.tolerance).toFixed(2)} m/s²</td>
                    <td>${escapeHTML(building.magnitude)}</td>
                    <td>
                        <span class="status ${building.status}">
                            ${displayedStatus}
                        </span>
                    </td>
                    <td class="capture-cell">${formatCapture(building.lastCapture)}</td>
                </tr>
            `;

        }).join("");

    }

    const setText = (id, value) => {
        const element = document.getElementById(id);
        if (element) element.textContent = value;
    };

    setText("bmShown", list.length);

    setText(
        "bmNormal",
        list.filter(b => b.status === "Normal").length
    );

    setText(
        "bmElevated",
        list.filter(b => b.status === "Elevated").length
    );

    setText(
        "bmBreached",
        list.filter(b => b.status === "Breached").length
    );

    setText(
        "bmOffline",
        list.filter(b => b.status === "Offline").length
    );

    setText(
        "bmResultCount",
        `Showing ${list.length} of ${buildings.length} buildings.`
    );

    updateLastCapture();

}


// =====================================
// BUILDING SEARCH + DROPDOWN
// =====================================

function setupBuildingFilters() {

    const combo = document.getElementById("bmCombo");
    const input = document.getElementById("bmSearch");
    const toggle = document.getElementById("bmToggle");
    const list = document.getElementById("bmList");

    if (!combo || !input || !toggle || !list) return;

    let activeIndex = -1;
    let visibleItems = [];

    function getItems() {

        const query = buildingFilters.search.trim().toLowerCase();

        const matches = buildings.filter(building =>
            query === "" ||
            building.name.toLowerCase().includes(query) ||
            building.location.toLowerCase().includes(query)
        );

        const items = matches.map(building => ({
            id: String(building.id),
            name: building.name
        }));

        return query === ""
            ? [{ id: "all", name: "All buildings" }, ...items]
            : items;

    }

    function renderList() {

        visibleItems = getItems();

        if (visibleItems.length === 0) {

            list.innerHTML =
                '<li class="combo-empty">No matching buildings</li>';

            return;

        }

        list.innerHTML = visibleItems.map((item, index) => {

            const selected = item.id === buildingFilters.building;

            return `
                <li role="option"
                    data-id="${item.id}"
                    aria-selected="${selected}"
                    class="${selected ? "selected" : ""} ${index === activeIndex ? "active" : ""}">
                    ${escapeHTML(item.name)}
                </li>
            `;

        }).join("");

    }

    function openList() {

        combo.classList.add("open");
        list.hidden = false;

        input.setAttribute("aria-expanded", "true");

        renderList();

    }

    function closeList() {

        combo.classList.remove("open");
        list.hidden = true;

        input.setAttribute("aria-expanded", "false");

        activeIndex = -1;

    }

    function choose(id) {

        buildingFilters.building = id;
        buildingFilters.search = "";

        const selected = buildings.find(
            building => String(building.id) === id
        );

        input.value = selected ? selected.name : "";

        closeList();

        updateBuildingTable();

    }

    input.addEventListener("input", () => {

        buildingFilters.building = "all";
        buildingFilters.search = input.value;

        activeIndex = -1;

        openList();

        updateBuildingTable();

    });

    input.addEventListener("click", () => {

        if (!combo.classList.contains("open")) {
            openList();
        }

    });

    toggle.addEventListener("click", () => {

        if (combo.classList.contains("open")) {

            closeList();

        } else {

            openList();
            input.focus();

        }

    });

    list.addEventListener("mousedown", event => event.preventDefault());

    list.addEventListener("click", event => {

        const option = event.target.closest("li[data-id]");

        if (option) {
            choose(option.dataset.id);
        }

    });

    input.addEventListener("keydown", event => {

        if (event.key === "ArrowDown" || event.key === "ArrowUp") {

            event.preventDefault();

            if (!combo.classList.contains("open")) {
                openList();
            }

            const step = event.key === "ArrowDown" ? 1 : -1;

            activeIndex =
                (activeIndex + step + visibleItems.length) %
                Math.max(visibleItems.length, 1);

            renderList();

        } else if (event.key === "Enter" && activeIndex >= 0) {

            event.preventDefault();

            choose(visibleItems[activeIndex].id);

        } else if (event.key === "Escape") {

            closeList();

        }

    });

    document.addEventListener("click", event => {

        if (!combo.contains(event.target)) {
            closeList();
        }

    });

}


// =====================================
// SUMMARY CARDS
// =====================================

function updateOverview() {

    const totalEvents = document.getElementById("totalEvents");
    const activeAlerts = document.getElementById("activeAlerts");
    const affectedBuildings = document.getElementById("affectedBuildings");
    const monitoredBuildings = document.getElementById("monitoredBuildings");

    if (totalEvents) {
        totalEvents.textContent = historyRecords.length;
    }

    const alertCount = buildings.filter(
        building =>
            building.status === "Elevated" ||
            building.status === "Breached"
    ).length;

    const affectedCount = alertCount;

    if (activeAlerts) {
        activeAlerts.textContent = alertCount;
    }

    if (affectedBuildings) {
        affectedBuildings.textContent = affectedCount;
    }

    if (monitoredBuildings) {
        monitoredBuildings.textContent = buildings.length;
    }

    updateSystemAlert();

}


// =====================================
// CURRENT SYSTEM ALERT
// =====================================

function formatAgeLabel(ageSeconds) {

    if (typeof ageSeconds !== "number" || !Number.isFinite(ageSeconds)) {
        return "--";
    }
    if (ageSeconds < 60) {
        return `${ageSeconds.toFixed(1)}s`;
    }
    const mins = Math.floor(ageSeconds / 60);
    if (mins < 60) {
        const secs = Math.round(ageSeconds % 60);
        return `${mins}m ${secs}s`;
    }
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    return `${hours}h ${remMins}m`;

}


function updateSystemAlert() {

    const alertBox = document.getElementById("systemAlert");

    if (!alertBox) return;

    if (latestRelayTelemetry) {

        const telemetry = latestRelayTelemetry;
        const badgeHTML = telemetry.alarm_badge
            ? ` <span class="alert-badge-inline">${escapeHTML(telemetry.alarm_badge)}</span>`
            : "";

        if (!telemetry.has_data || telemetry.id_ok !== 1) {

            alertBox.className = "alert danger-alert";
            alertBox.innerHTML =
                "Sensor offline: Waiting for valid readings.";
            return;

        }

        if (isCriticalState(telemetry.state)) {

            alertBox.className = "alert danger-alert";
            alertBox.innerHTML =
                `Critical: Severe ground shaking detected (${Number(telemetry.delta_g).toFixed(4)} g` +
                (telemetry.stale ? `, reading ${formatAgeLabel(telemetry.age_s)} old` : "") +
                `).${badgeHTML}`;
            return;

        }

        if (isWarningState(telemetry.state)) {

            alertBox.className = "alert warning-alert";
            alertBox.innerHTML =
                `Warning: Elevated ground shaking detected (${Number(telemetry.delta_g).toFixed(4)} g` +
                (telemetry.stale ? `, reading ${formatAgeLabel(telemetry.age_s)} old` : "") +
                `).${badgeHTML}`;
            return;

        }

        if (telemetry.stale) {

            alertBox.className = "alert warning-alert";
            alertBox.innerHTML =
                `Telemetry stale: Last reading received ${formatAgeLabel(telemetry.age_s)} ago (2.0s limit).`;
            return;

        }

        alertBox.className = "alert normal-alert";
        alertBox.textContent =
            "Normal: All monitored buildings are within safe shaking limits.";
        return;

    }

    const breached = buildings.filter(
        building => building.status === "Breached"
    );

    const elevated = buildings.filter(
        building => building.status === "Elevated"
    );

    if (breached.length > 0) {

        alertBox.className = "alert danger-alert";

        alertBox.textContent =
            "THRESHOLD BREACHED: " +
            breached.map(building => building.name).join(", ");

    } else if (elevated.length > 0) {

        alertBox.className = "alert warning-alert";

        alertBox.textContent =
            "WARNING: Elevated seismic activity detected in " +
            elevated.map(building => building.name).join(", ") + ".";

    } else {

        alertBox.className = "alert normal-alert";

        alertBox.textContent =
            "NORMAL: No threshold breach detected.";

    }

}


// =====================================
// REAL-TIME SENSOR READINGS
// Demonstration values only.
// =====================================

function updateSensorReadings(pga) {

    const x = (
        Math.random() * 0.10 - 0.05
    ).toFixed(3);

    const y = (
        Math.random() * 0.10 - 0.05
    ).toFixed(3);

    const z = (
        9.81 + (Math.random() * 0.10 - 0.05)
    ).toFixed(3);

    const displayedReadings = {

        pgaValue: Number(pga).toFixed(3),
        pgaValuePage: Number(pga).toFixed(3),

        xValue: x,
        xValuePage: x,

        yValue: y,
        yValuePage: y,

        zValue: z,
        zValuePage: z

    };

    Object.entries(displayedReadings).forEach(([elementId, value]) => {

        const element = document.getElementById(elementId);

        if (element) {
            element.textContent = value;
        }

    });

    const onlineElement = document.getElementById("onlineSensors");
    const offlineElement = document.getElementById("offlineSensors");
    const transmissionElement = document.getElementById("lastTransmission");

    if (onlineElement) {
        onlineElement.textContent = buildings.length;
    }

    if (offlineElement) {
        offlineElement.textContent = 0;
    }

    if (transmissionElement) {
        transmissionElement.textContent = new Date().toLocaleTimeString();
    }

}


// =====================================
// CHART.JS INITIALIZATION & SEISMIC OVERLAY
// =====================================

function formatClockHMS(item) {

    const iso = item && (item.local_iso || item.utc_iso);
    if (iso) {
        const match = String(iso).match(/T(\d{2}:\d{2}:\d{2})/);
        if (match) return match[1];
        const parsed = new Date(iso);
        if (!Number.isNaN(parsed.getTime())) {
            return parsed.toTimeString().slice(0, 8);
        }
    }
    return String(item?.ts ?? "");

}


function formatTooltipTimestamp(item) {

    const iso = item && (item.local_iso || item.utc_iso);
    if (iso) {
        const match = String(iso).match(/T(\d{2}:\d{2}:\d{2}(?:\.\d+)?)/);
        if (match) return match[1];
        const parsed = new Date(iso);
        if (!Number.isNaN(parsed.getTime())) {
            return parsed.toTimeString().slice(0, 8);
        }
    }
    return String(item?.ts ?? "");

}


const sevaSeismicOverlayPlugin = {
    id: "sevaSeismicOverlay",
    afterDatasetsDraw(chart) {

        const { ctx, chartArea, scales } = chart;
        const yScale = scales?.y;
        if (!chartArea || !yScale) return;

        const isDark = document.documentElement.getAttribute("data-theme") === "dark";
        const thresholds = [
            {
                value: RMS_GATE_MS2,
                label: "Gate 0.015 g",
                color: isDark ? "rgba(148, 163, 184, 0.45)" : "rgba(100, 116, 139, 0.45)"
            },
            {
                value: WARN_DELTA_MS2,
                label: "WARN 0.08 g",
                color: isDark ? "rgba(251, 191, 36, 0.55)" : "rgba(217, 119, 6, 0.50)"
            },
            {
                value: CRIT_DELTA_MS2,
                label: "CRIT 0.20 g",
                color: isDark ? "rgba(248, 113, 113, 0.60)" : "rgba(220, 38, 38, 0.50)"
            }
        ];

        ctx.save();
        ctx.font = "600 10px Arial, Helvetica, sans-serif";
        ctx.textAlign = "right";
        ctx.textBaseline = "bottom";

        thresholds.forEach(ref => {

            if (ref.value < yScale.min || ref.value > yScale.max) return;
            const yPos = yScale.getPixelForValue(ref.value);
            if (!Number.isFinite(yPos) || yPos < chartArea.top + 8 || yPos > chartArea.bottom - 2) {
                return;
            }

            ctx.beginPath();
            ctx.setLineDash([4, 4]);
            ctx.lineWidth = 1;
            ctx.strokeStyle = ref.color;
            ctx.moveTo(chartArea.left, yPos);
            ctx.lineTo(chartArea.right, yPos);
            ctx.stroke();

            ctx.setLineDash([]);
            ctx.fillStyle = ref.color;
            ctx.fillText(ref.label, chartArea.right - 4, yPos - 2);

        });

        const meta = chart.getDatasetMeta(0);
        const points = meta?.data || [];
        let lastPoint = null;
        for (let i = points.length - 1; i >= 0; i--) {
            const pt = points[i];
            if (pt && !pt.skip && Number.isFinite(pt.x) && Number.isFinite(pt.y)) {
                lastPoint = pt;
                break;
            }
        }

        if (lastPoint) {

            const isStale = Boolean(latestRelayTelemetry && (latestRelayTelemetry.stale || latestRelayTelemetry.offline));
            const coreColor = isStale ? "#b45309" : "#7a0c12";
            const haloColor = isStale ? "rgba(180, 83, 9, 0.22)" : "rgba(122, 12, 18, 0.22)";

            ctx.beginPath();
            ctx.arc(lastPoint.x, lastPoint.y, 6, 0, Math.PI * 2);
            ctx.fillStyle = haloColor;
            ctx.fill();

            ctx.beginPath();
            ctx.arc(lastPoint.x, lastPoint.y, 3, 0, Math.PI * 2);
            ctx.fillStyle = coreColor;
            ctx.fill();
            ctx.lineWidth = 1.5;
            ctx.strokeStyle = isDark ? "#0F172A" : "#FFFFFF";
            ctx.stroke();

        }

        ctx.restore();

    }
};


function initializeChart(canvasId = "seismicChart") {

    const canvas = document.getElementById(canvasId);

    if (!canvas || typeof Chart === "undefined") {

        console.error(
            "Chart initialization failed. Check Chart.js."
        );

        return;

    }

    if (seismicCharts[canvasId]) return;

    const context = canvas.getContext("2d");

    seismicCharts[canvasId] = new Chart(context, {

        type: "line",

        plugins: [sevaSeismicOverlayPlugin],

        data: {

            labels: [],

            datasets: [

                {

                    label: "PGA (m/s²)",

                    data: [],

                    borderColor: "#7a0c12",

                    backgroundColor(ctx) {

                        const { chartArea, ctx: canvasCtx } = ctx.chart;
                        if (!chartArea) {
                            return "rgba(122, 12, 18, 0.14)";
                        }
                        const gradient = canvasCtx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
                        gradient.addColorStop(0, "rgba(122, 12, 18, 0.24)");
                        gradient.addColorStop(0.65, "rgba(122, 12, 18, 0.07)");
                        gradient.addColorStop(1, "rgba(122, 12, 18, 0.0)");
                        return gradient;

                    },

                    borderWidth: 1.85,

                    borderCapStyle: "round",

                    borderJoinStyle: "round",

                    pointRadius: 0,

                    pointHitRadius: 10,

                    pointHoverRadius: 4.5,

                    pointHoverBorderWidth: 2,

                    pointHoverBackgroundColor: "#ffffff",

                    pointHoverBorderColor: "#7a0c12",

                    fill: true,

                    tension: 0.14

                }

            ]

        },

        options: {

            responsive: true,

            maintainAspectRatio: false,

            animation: false,

            interaction: {

                intersect: false,

                mode: "nearest"

            },

            plugins: {

                legend: {

                    display: false

                },

                tooltip: {

                    displayColors: false,

                    callbacks: {

                        title(items) {

                            if (!items || items.length === 0) return "";
                            const idx = items[0].dataIndex;
                            const sample = items[0].chart.$sevaSamples?.[idx];
                            return sample ? sample.tooltipTime : items[0].label;

                        },

                        label(ctx) {

                            const sample = ctx.chart.$sevaSamples?.[ctx.dataIndex];
                            const pga = Number(ctx.parsed.y || 0).toFixed(3);
                            if (!sample) return `PGA: ${pga} m/s²`;
                            return `PGA: ${pga} m/s² (delta_g: ${Number(sample.deltaG).toFixed(4)} g)`;

                        },

                        afterLabel(ctx) {

                            const sample = ctx.chart.$sevaSamples?.[ctx.dataIndex];
                            if (!sample) return "";
                            return `RMS: ${Number(sample.rmsG).toFixed(4)} g · Gate: ${sample.gateStatus} · State: ${sample.state}`;

                        }

                    }

                }

            },

            scales: {

                y: {

                    beginAtZero: true,

                    suggestedMax: 0.18,

                    border: {
                        display: false
                    },

                    grid: {
                        color: "rgba(148, 163, 184, 0.16)",
                        drawTicks: false
                    },

                    title: {

                        display: true,

                        text: "PGA (m/s²)",

                        color: "#64748B",

                        font: {
                            size: 10,
                            weight: "600"
                        }

                    },

                    ticks: {
                        color: "#64748B",
                        padding: 6,
                        maxTicksLimit: 5,
                        font: {
                            size: 10
                        }
                    }

                },

                x: {

                    border: {
                        color: "rgba(148, 163, 184, 0.25)"
                    },

                    grid: {
                        display: false
                    },

                    title: {

                        display: false

                    },

                    afterBuildTicks(axis) {

                        const labels = axis.chart.data.labels || [];
                        const uniqueIndices = [];
                        let lastLabel = null;

                        for (let i = 0; i < labels.length; i++) {
                            const lbl = labels[i];
                            if (lbl !== lastLabel) {
                                uniqueIndices.push(i);
                                lastLabel = lbl;
                            }
                        }

                        const maxTicks = 6;
                        let selected = uniqueIndices;

                        if (uniqueIndices.length > maxTicks) {
                            selected = [];
                            const step = (uniqueIndices.length - 1) / (maxTicks - 1);
                            for (let k = 0; k < maxTicks; k++) {
                                selected.push(uniqueIndices[Math.round(k * step)]);
                            }
                        }

                        axis.ticks = selected.map(idx => ({ value: idx }));

                    },

                    ticks: {

                        autoSkip: false,

                        maxRotation: 0,

                        color: "#64748B",

                        padding: 4,

                        font: {
                            size: 10
                        },

                        callback(value) {

                            return this.chart.data.labels?.[value] ?? "";

                        maxRotation: 0,

                        font: {
                            size: 10
                        }

                    }

                }

            }

        }

    });

}


// =====================================
// CONTINUOUS PGA WAVEFORM
// =====================================

function updateChart(pga) {

    const numericPGA = Number(pga);

    if (Number.isFinite(numericPGA)) {

        latestPGAReading = Math.max(0, numericPGA);

    }

}


function startPGAWaveform() {

    if (waveformTimer) {
        clearInterval(waveformTimer);
    }

    waveformTimer = setInterval(() => {

        waveformPhase += 0.20;

        const peak = Math.max(0, latestPGAReading);

        const waveEnvelope =
            0.12 + (0.88 * Math.abs(Math.sin(waveformPhase)));

        const smallVariation =
            0.96 + (Math.random() * 0.04);

        const pgaSample = Number(
            (peak * waveEnvelope * smallVariation).toFixed(3)
        );

        const timestamp = new Date().toLocaleTimeString();

        Object.values(seismicCharts).forEach(chart => {

            chart.data.labels.push(timestamp);

            chart.data.datasets[0].data.push(pgaSample);

            while (chart.data.labels.length > PGA_WAVEFORM_POINTS) {

                chart.data.labels.shift();

                chart.data.datasets[0].data.shift();

            }

            chart.options.scales.y.suggestedMax =
                Math.max(0.1, peak * 1.15);

            chart.update("none");

        });

    }, PGA_WAVEFORM_INTERVAL_MS);

}


// =====================================
// CREATE HISTORY RECORD
// =====================================

function addHistory(building) {

    const record = {

        timestamp: Date.now(),

        building: building.name,

        street: building.location,

        pga: Number(building.pga).toFixed(3),

        status: building.status

    };

    historyRecords.unshift(record);

    if (historyRecords.length > 500) {

        historyRecords = historyRecords.slice(0, 500);

    }

}


// =====================================
// DATE AND TIME FORMATTING
// =====================================

function getRecordDate(record) {

    if (
        typeof record.timestamp === "number" &&
        Number.isFinite(record.timestamp)
    ) {

        return new Date(record.timestamp).toLocaleDateString();

    }

    return record.dateText || "N/A";

}


function getRecordTime(record) {

    if (
        typeof record.timestamp === "number" &&
        Number.isFinite(record.timestamp)
    ) {

        return new Date(record.timestamp).toLocaleTimeString();

    }

    return record.timeText || "N/A";

}


function getRecordDateKey(record) {

    if (
        typeof record.timestamp !== "number" ||
        !Number.isFinite(record.timestamp)
    ) {
        return "";
    }

    const date = new Date(record.timestamp);

    const year = date.getFullYear();

    const month = String(
        date.getMonth() + 1
    ).padStart(2, "0");

    const day = String(
        date.getDate()
    ).padStart(2, "0");

    return `${year}-${month}-${day}`;

}


function getRecordTimeKey(record) {

    if (
        typeof record.timestamp !== "number" ||
        !Number.isFinite(record.timestamp)
    ) {
        return "";
    }

    const date = new Date(record.timestamp);

    const hours = String(
        date.getHours()
    ).padStart(2, "0");

    const minutes = String(
        date.getMinutes()
    ).padStart(2, "0");

    return `${hours}:${minutes}`;

}


// =====================================
// SEISMIC HISTORY TABLE
// =====================================

function updateHistoryTable(records = historyRecords) {

    const table = document.getElementById("historyTable");

    if (!table) return;

    table.innerHTML = "";

    if (records.length === 0) {

        const row = document.createElement("tr");

        row.innerHTML = `
            <td colspan="6" class="empty-state">
                No matching records found.
            </td>
        `;

        table.appendChild(row);

        return;

    }

    records.forEach(record => {

        const row = document.createElement("tr");

        row.innerHTML = `

            <td>${escapeHTML(getRecordDate(record))}</td>

            <td>${escapeHTML(getRecordTime(record))}</td>

            <td>${escapeHTML(record.building)}</td>

            <td>${escapeHTML(record.street || record.location || "")}</td>

            <td>${escapeHTML(record.pga)} m/s²</td>

            <td>
                <span class="status ${record.status}">
                    ${escapeHTML(record.status)}
                </span>
            </td>

        `;

        table.appendChild(row);

    });

}


// =====================================
// HISTORY FILTER FUNCTION
// =====================================

function filterHistoryRecords() {

    const searchInput = document.getElementById("searchHistory");

    const filterSelect = document.getElementById("historyFilter");

    const resultCount = document.getElementById("filterResultCount");

    if (!searchInput || !filterSelect) return;

    const searchValue = searchInput.value.trim().toLowerCase();

    const selectedFilter = filterSelect.value;

    const placeholders = {

        all: "Search all records...",

        date: "Enter date (YYYY-MM-DD)...",

        building: "Enter building name...",

        street: "Enter street or location...",

        time: "Enter time (e.g. 17:30 or 5:30 PM)..."

    };

    searchInput.placeholder =
        placeholders[selectedFilter] || "Search records...";

    const filteredRecords = historyRecords.filter(record => {

        const recordDate = getRecordDate(record).toLowerCase();

        const recordTime = getRecordTime(record).toLowerCase();

        const dateKey = getRecordDateKey(record).toLowerCase();

        const timeKey = getRecordTimeKey(record).toLowerCase();

        const buildingName =
            (record.building || "").toLowerCase();

        const streetLocation =
            (record.street || record.location || "").toLowerCase();

        const pgaValue =
            String(record.pga || "").toLowerCase();

        const statusValue =
            String(record.status || "").toLowerCase();

        if (searchValue === "") {
            return true;
        }

        switch (selectedFilter) {

            case "all":

                return (
                    recordDate.includes(searchValue) ||
                    recordTime.includes(searchValue) ||
                    dateKey.includes(searchValue) ||
                    timeKey.includes(searchValue) ||
                    buildingName.includes(searchValue) ||
                    streetLocation.includes(searchValue) ||
                    pgaValue.includes(searchValue) ||
                    statusValue.includes(searchValue)
                );

            case "date":

                return (
                    recordDate.includes(searchValue) ||
                    dateKey.includes(searchValue)
                );

            case "building":

                return buildingName.includes(searchValue);

            case "street":

                return streetLocation.includes(searchValue);

            case "time":

                return (
                    recordTime.includes(searchValue) ||
                    timeKey.includes(searchValue)
                );

            default:

                return true;

        }

    });

    // Save matching records for export
    visibleHistoryRecords = filteredRecords;

    updateHistoryTable(filteredRecords);

    if (resultCount) {

        resultCount.textContent =
            `Showing ${filteredRecords.length} of ${historyRecords.length} records.`;

    }

}


// =====================================
// HISTORY SEARCH AND FILTER EVENTS
// =====================================

function setupHistoryFilters() {

    const searchInput = document.getElementById("searchHistory");

    const filterSelect = document.getElementById("historyFilter");

    if (!searchInput || !filterSelect) return;

    searchInput.addEventListener("input", function () {

        filterHistoryRecords();

    });

    filterSelect.addEventListener("change", function () {

        filterHistoryRecords();

        searchInput.focus();

    });

    filterHistoryRecords();

}


// =====================================
// HISTORY EXPORT: PDF AND EXCEL
// =====================================

function getHistoryExportRows() {

    return visibleHistoryRecords.map(record => [

        getRecordDate(record),

        getRecordTime(record),

        record.building || "",

        record.street || record.location || "",

        Number(record.pga ?? 0),

        record.status || ""

    ]);

}


// =====================================
// CLOSE EXPORT MENU
// =====================================

function closeExportMenu() {

    const menu = document.getElementById("exportOptions");

    const toggle = document.getElementById("exportToggle");

    if (menu) {
        menu.hidden = true;
    }

    if (toggle) {
        toggle.setAttribute("aria-expanded", "false");
    }

}


// =====================================
// SETUP EXPORT DROPDOWN
// =====================================

function setupExportMenu() {

    const dropdown = document.getElementById("exportDropdown");

    const toggle = document.getElementById("exportToggle");

    const menu = document.getElementById("exportOptions");

    if (!dropdown || !toggle || !menu) return;

    toggle.addEventListener("click", event => {

        event.stopPropagation();

        const shouldOpen = menu.hidden;

        menu.hidden = !shouldOpen;

        toggle.setAttribute(
            "aria-expanded",
            String(shouldOpen)
        );

    });

    document.addEventListener("click", event => {

        if (!dropdown.contains(event.target)) {
            closeExportMenu();
        }

    });

    document.addEventListener("keydown", event => {

        if (event.key === "Escape") {
            closeExportMenu();
        }

    });

}


// =====================================
// EXPORT PDF
// =====================================

function exportHistoryPDF() {

    closeExportMenu();

    const rows = getHistoryExportRows();

    if (rows.length === 0) {

        alert("There are no matching seismic history records to export.");

        return;

    }

    if (!window.jspdf || !window.jspdf.jsPDF) {

        alert(
            "The PDF export library could not be loaded. Check your internet connection and reload the page."
        );

        return;

    }

    const { jsPDF } = window.jspdf;

    const report = new jsPDF({
        orientation: "landscape"
    });

    report.setFontSize(16);

    report.text(
        "SEVA - Seismic Activity History",
        14,
        16
    );

    report.setFontSize(9);

    report.text(
        `Generated: ${new Date().toLocaleString()}`,
        14,
        23
    );

    report.text(
        `Records: ${rows.length}`,
        14,
        28
    );

    if (typeof report.autoTable !== "function") {

        alert(
            "The PDF table plugin could not be loaded. Check your internet connection and reload the page."
        );

        return;

    }

    report.autoTable({

        startY: 34,

        head: [[
            "Date",
            "Time",
            "Building",
            "Street / Location",
            "PGA (m/s²)",
            "Status"
        ]],

        body: rows,

        theme: "grid",

        styles: {

            font: "helvetica",

            fontSize: 8,

            cellPadding: 3,

            overflow: "linebreak"

        },

        headStyles: {

            fillColor: [128, 0, 0],

            textColor: [255, 255, 255],

            fontStyle: "bold"

        },

        alternateRowStyles: {

            fillColor: [248, 244, 244]

        },

        margin: {

            left: 14,

            right: 14

        }

    });

    report.save("SEVA_Seismic_History.pdf");

}


// =====================================
// EXPORT EXCEL
// =====================================

function exportHistoryExcel() {

    closeExportMenu();

    const rows = getHistoryExportRows();

    if (rows.length === 0) {

        alert("There are no matching seismic history records to export.");

        return;

    }

    if (typeof XLSX === "undefined") {

        alert(
            "The Excel export library could not be loaded. Check your internet connection and reload the page."
        );

        return;

    }

    const headers = [

        "Date",

        "Time",

        "Building",

        "Street / Location",

        "PGA (m/s²)",

        "Status"

    ];

    const worksheet = XLSX.utils.aoa_to_sheet([

        headers,

        ...rows

    ]);

    worksheet["!cols"] = [

        { wch: 14 },

        { wch: 14 },

        { wch: 22 },

        { wch: 28 },

        { wch: 15 },

        { wch: 16 }

    ];

    const workbook = XLSX.utils.book_new();

    XLSX.utils.book_append_sheet(

        workbook,

        worksheet,

        "Seismic History"

    );

    XLSX.writeFile(

        workbook,

        "SEVA_Seismic_History.xlsx"

    );

}


// =====================================
// DEMONSTRATION SENSOR DATA
//
// Generates simulated PGA readings.
// NOT actual ADXL355 readings.
// =====================================

function simulateSensorData() {

    buildings.forEach(building => {

        // Simulated PGA from 0.00 to 2.40 m/s²
        building.pga = Math.random() * 2.4;

        // Determine building status
        building.status = determineStatus(

            building.pga,

            building.tolerance

        );

        // Record capture time
        building.lastCapture = Date.now();

        // Add historical record
        addHistory(building);

    });

    // Limit history to 500 records
    if (historyRecords.length > 500) {

        historyRecords = historyRecords.slice(0, 500);

    }

    // Update building tables
    updateBuildingTable();

    // Update GPS maps
    updateMapMarkers();

    // Update summary cards
    updateOverview();

    // Get highest PGA
    const highestPGA = Math.max(

        ...buildings.map(building => building.pga)

    );

    // Update sensor readings
    updateSensorReadings(highestPGA);

    // Update PGA waveform source value
    updateChart(highestPGA);

    // Refresh history table and filters
    filterHistoryRecords();
    

    // Settings: show the alert banner and play the ringtone
    if (typeof sevaNotify === "function") {
        sevaNotify(buildings);
    }

}

// =====================================
// RELAY TELEMETRY POLLING & RENDERING
// =====================================

function renderRelayPanelVariant(suffix, data) {

    const sourceBadge = document.getElementById(`relaySourceBadge${suffix}`);
    const benchBadge = document.getElementById(`benchVerificationBadge${suffix}`);
    const deltaGElement = document.getElementById(`deltaGValue${suffix}`);
    const rmsGElement = document.getElementById(`rmsGValue${suffix}`);
    const gateBadge = document.getElementById(`gateStatusBadge${suffix}`);
    const stateBadge = document.getElementById(`relayStateBadge${suffix}`);
    const ageNote = document.getElementById(`relayAgeNote${suffix}`);

    if (sourceBadge) {

        if (data.offline) {
            const isSensorDown = !data.has_data || data.id_ok !== 1;
            sourceBadge.textContent = isSensorDown ? "Offline" : "Stale (>2.0s)";
            sourceBadge.className = isSensorDown
                ? "telemetry-pill pill-crit"
                : "telemetry-pill pill-warn";
        } else if (data.source === "fixture") {
            sourceBadge.textContent = "Sample Feed";
            sourceBadge.className = "telemetry-pill pill-ok";
        } else {
            sourceBadge.textContent = "Online";
            sourceBadge.className = "telemetry-pill pill-ok";
        }

    }

    if (benchBadge) {

        if (data.alarm_badge) {

            benchBadge.textContent = data.alarm_badge;
            benchBadge.classList.remove("hidden");

        } else {

            benchBadge.classList.add("hidden");

        }

    }

    const hasData = Boolean(data.has_data);

    if (deltaGElement) {

        deltaGElement.textContent = hasData && typeof data.delta_g === "number"
            ? data.delta_g.toFixed(4)
            : "--";

    }

    if (rmsGElement) {

        rmsGElement.textContent = hasData && typeof data.rms_g === "number"
            ? data.rms_g.toFixed(4)
            : "--";

    }

    if (gateBadge) {

        const gate = hasData && data.gate_status ? data.gate_status : "--";
        gateBadge.textContent = gate;

        if (gate === "PASS") {
            gateBadge.className = "telemetry-pill pill-pass";
        } else if (gate === "GATED") {
            gateBadge.className = "telemetry-pill pill-gated";
        } else {
            gateBadge.className = "telemetry-pill pill-muted";
        }

    }

    if (stateBadge) {

        const stateText = data.state || "OFFLINE";
        stateBadge.textContent = stateText;

        if (isCriticalState(stateText)) {
            stateBadge.className = "telemetry-pill pill-crit";
        } else if (isWarningState(stateText)) {
            stateBadge.className = "telemetry-pill pill-warn";
        } else if (stateText === "OK" || stateText === "NOMINAL") {
            stateBadge.className = "telemetry-pill pill-ok";
        } else {
            stateBadge.className = "telemetry-pill pill-muted";
        }

    }

    if (ageNote) {

        if (!hasData || typeof data.age_s !== "number") {
            ageNote.textContent = "No readings available";
        } else if (data.id_ok !== 1) {
            ageNote.textContent = "Sensor offline";
        } else if (data.stale) {
            ageNote.textContent = `Stale · ${formatAgeLabel(data.age_s)} ago`;
        } else {
            ageNote.textContent = `Updated ${formatAgeLabel(data.age_s)} ago`;
        }

    }

}


function updateChartFooterStatus(data) {

    let text;
    let cssClass = "chart-note";

    if (!data || data.backend_unreachable) {

        text = "Stale / Offline · Telemetry service unreachable";
        cssClass = "chart-note is-stale";

    } else if (!data.has_data || data.id_ok !== 1) {

        text = "Stale / Offline · Sensor disconnected";
        cssClass = "chart-note is-stale";

    } else if (data.stale || data.offline) {

        text = `Stale / Offline · Last reading ${formatAgeLabel(data.age_s)} ago`;
        cssClass = "chart-note is-stale";

    } else if (data.source === "live") {

        text = "Live sensor stream · Primary unit";
        cssClass = "chart-note is-live";

    } else {

        text = "Sample waveform · Demonstration feed";
        cssClass = "chart-note is-live";

    }

    ["chartFooterStatus", "chartFooterStatusPage"].forEach(id => {

        const el = document.getElementById(id);
        if (el) {
            el.textContent = text;
            el.className = cssClass;
        }

    });

}


function renderRelayLatest(data) {

    latestRelayTelemetry = data;

    ["", "Page"].forEach(suffix => renderRelayPanelVariant(suffix, data));
    updateChartFooterStatus(data);

    const hasData = Boolean(data.has_data);

    if (hasData) {

        const pgaMs2 = (data.delta_g || 0) * G_TO_MS2;
        const xMs2 = typeof data.gx === "number" ? (data.gx * G_TO_MS2).toFixed(3) : "0.000";
        const yMs2 = typeof data.gy === "number" ? (data.gy * G_TO_MS2).toFixed(3) : "0.000";
        const zMs2 = typeof data.gz === "number" ? (data.gz * G_TO_MS2).toFixed(3) : "0.000";

        const displayedReadings = {
            pgaValue: pgaMs2.toFixed(3),
            pgaValuePage: pgaMs2.toFixed(3),
            xValue: xMs2,
            xValuePage: xMs2,
            yValue: yMs2,
            yValuePage: yMs2,
            zValue: zMs2,
            zValuePage: zMs2
        };

        Object.entries(displayedReadings).forEach(([elementId, value]) => {
            const element = document.getElementById(elementId);
            if (element) element.textContent = value;
        });

        const parsedDate = new Date(data.local_iso || data.utc_iso);
        const captureMs = Number.isNaN(parsedDate.getTime())
            ? Date.now()
            : parsedDate.getTime();

        if (buildings.length > 0) {

            buildings[0].pga = Number(pgaMs2.toFixed(3));
            buildings[0].lastCapture = captureMs;

            if (data.offline) {
                buildings[0].status = "Offline";
            } else if (isCriticalState(data.state)) {
                buildings[0].status = "Breached";
            } else if (isWarningState(data.state)) {
                buildings[0].status = "Elevated";
            } else {
                buildings[0].status = "Normal";
            }

        }

    } else if (buildings.length > 0) {

        buildings[0].status = "Offline";

    }

    const onlineElement = document.getElementById("onlineSensors");
    const offlineElement = document.getElementById("offlineSensors");
    const transmissionElement = document.getElementById("lastTransmission");
    const overviewBadge = document.getElementById("overviewRelayBadge");
    const overviewBenchBadge = document.getElementById("overviewBenchBadge");

    renderRelayControlState(data);

    if (overviewBadge) {

        const statusText = !hasData || data.id_ok !== 1
            ? "Offline"
            : (data.stale ? "Stale" : (data.source === "fixture" ? "Sample" : "Online"));

        if (hasData) {

            overviewBadge.textContent =
                `${statusText} · ${data.state} · ${data.gate_status}`;

        } else {

            overviewBadge.textContent = "Sensor Offline";

        }

        overviewBadge.className = !hasData || data.id_ok !== 1
            ? "telemetry-pill pill-crit"
            : (data.offline
                ? "telemetry-pill pill-warn"
                : (isCriticalState(data.state)
                    ? "telemetry-pill pill-crit"
                    : (isWarningState(data.state) ? "telemetry-pill pill-warn" : "telemetry-pill pill-ok")));

    }

    if (overviewBenchBadge) {

        if (data.alarm_badge) {

            overviewBenchBadge.textContent = data.alarm_badge;
            overviewBenchBadge.classList.remove("hidden");

        } else {

            overviewBenchBadge.classList.add("hidden");

        }

    }

    if (onlineElement) {
        onlineElement.textContent = data.offline ? 0 : 1;
    }

    if (offlineElement) {
        offlineElement.textContent = data.offline ? 1 : 0;
    }

    if (transmissionElement) {

        if (hasData && data.local_iso) {

            const parsedDate = new Date(data.local_iso);
            transmissionElement.textContent = Number.isNaN(parsedDate.getTime())
                ? data.local_iso
                : parsedDate.toLocaleTimeString();

        } else {

            transmissionElement.textContent = "Offline";

        }

    }

    updateBuildingTable();
    updateMapMarkers();
    updateOverview();

    if (!data.offline && typeof sevaNotify === "function") {
        sevaNotify(buildings);
    }

}


function renderRelayHistory(historyPayload) {

    const items = Array.isArray(historyPayload.items) ? historyPayload.items : [];
    const chronological = items.slice(0, PGA_WAVEFORM_POINTS).reverse();

    const chartLabels = chronological.map(item => formatClockHMS(item));

    const chartValues = chronological.map(item =>
        Number(((item.delta_g || 0) * G_TO_MS2).toFixed(3))
    );

    const chartSamples = chronological.map(item => ({
        tooltipTime: formatTooltipTimestamp(item),
        deltaG: item.delta_g || 0,
        rmsG: item.rms_g || 0,
        gateStatus: item.gate_status || "--",
        state: item.state || "--"
    }));

    const latestValue = chartValues.length > 0 ? chartValues[chartValues.length - 1] : null;
    const peakValue = chartValues.length > 0 ? Math.max(...chartValues) : 0;

    ["chartLatestReadout", "chartLatestReadoutPage"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = latestValue === null ? "--" : `${latestValue.toFixed(3)} m/s²`;
    });

    ["chartPeakReadout", "chartPeakReadoutPage"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.textContent = chartValues.length === 0 ? "--" : `${peakValue.toFixed(3)} m/s²`;
    });

    Object.values(seismicCharts).forEach(chart => {

        chart.$sevaSamples = chartSamples;
        chart.data.labels = chartLabels;
        chart.data.datasets[0].data = chartValues;
        chart.options.scales.y.suggestedMax = Math.max(RMS_GATE_MS2 * 1.25, peakValue * 1.2);
        chart.update("none");

    });

    const mappedStatus = item => {

        if (item.id_ok !== 1) return "Offline";
        if (isCriticalState(item.state)) return "Breached";
        if (isWarningState(item.state)) return "Elevated";
        return "Normal";

    };

    const relayHistoryRecords = items.map(item => {

        const parsed = new Date(item.local_iso || item.utc_iso);
        const timestamp = Number.isNaN(parsed.getTime())
            ? Math.round((item.ts || 0) * 1000)
            : parsed.getTime();

        return {
            timestamp,
            building: "Barangay Hall",
            street: "BF Homes, Parañaque",
            pga: ((item.delta_g || 0) * G_TO_MS2).toFixed(3),
            status: mappedStatus(item)
        };

    });

    historyRecords = [...importedHistoryRecords, ...relayHistoryRecords].slice(0, 500);

    const totalEvents = document.getElementById("totalEvents");
    if (totalEvents) {
        totalEvents.textContent = historyRecords.length;
    }

    filterHistoryRecords();

}


function renderRelayOfflineError(error) {

    const errorPayload = {
        source: "live",
        backend_unreachable: true,
        has_data: false,
        id_ok: 0,
        offline: true,
        stale: true,
        tower_wired: false,
        alarm_badge: null,
        state: "OFFLINE",
        relays: null,
        gpio_levels: null
    };

    ["", "Page"].forEach(suffix => {

        renderRelayPanelVariant(suffix, errorPayload);

        const sourceBadge = document.getElementById(`relaySourceBadge${suffix}`);
        if (sourceBadge) {
            sourceBadge.textContent = "Service Offline";
            sourceBadge.className = "telemetry-pill pill-crit";
        }

    });
    updateChartFooterStatus(errorPayload);

    const onlineElement = document.getElementById("onlineSensors");
    const offlineElement = document.getElementById("offlineSensors");
    const overviewBadge = document.getElementById("overviewRelayBadge");
    const overviewBenchBadge = document.getElementById("overviewBenchBadge");

    if (overviewBadge) {
        overviewBadge.textContent = "Service Offline";
        overviewBadge.className = "telemetry-pill pill-crit";
    }
    if (overviewBenchBadge) {
        overviewBenchBadge.classList.add("hidden");
    }
    renderRelayControlState(errorPayload);

    if (onlineElement) onlineElement.textContent = 0;
    if (offlineElement) offlineElement.textContent = 1;

    if (buildings.length > 0) {
        buildings[0].status = "Offline";
        updateBuildingTable();
        updateMapMarkers();
    }

    latestRelayTelemetry = errorPayload;
    updateSystemAlert();

    console.warn("Relay telemetry fetch failed:", error);

}


const EVENT_ACTION_CONFIG = {
    "dismiss-false-alarm": {
        header: "Dismiss: False Alarm",
        body: "Clears the active alert and returns the system to normal. If motion is still detected, the alert will turn back on.",
        confirmLabel: "Confirm: False Alarm",
        confirmClass: "btn-secondary",
        endpoint: "dismiss-false-alarm",
        statusText: "False alarm dismissed — system returned to normal.",
        statusClass: "operator-status is-normal"
    },
    "initiate-emergency": {
        header: "Initiate Emergency",
        body: "Escalates to a full emergency and extends warning lights and sirens. Current sound setting stays as is. Proceed to evacuation.",
        confirmLabel: "Confirm: Emergency",
        confirmClass: "btn-danger",
        endpoint: "initiate-emergency",
        statusText: "Emergency active — alert escalated and extended.",
        statusClass: "operator-status is-emergency"
    }
};


function showOperatorStatus(text, cssClass = "operator-status") {

    const statusEl = document.getElementById("operatorControlStatus");
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.className = cssClass;
    statusEl.classList.remove("hidden");

}


function renderRelayControlState(data) {

    const control = (data && data.control) || {};
    const isMuted = Boolean(control.mute_buzzer);
    const isDrill = Boolean(control.drill_mode);
    const isCritical = Boolean(data && data.has_data && isCriticalState(data.state));
    const isWarning = Boolean(data && data.has_data && isWarningState(data.state));
    const isEventTriggered = isCritical || isWarning;
    const eventStatus = String(control.event_status || "pending").toLowerCase();
    const showEventBanner = isEventTriggered && eventStatus === "pending";

    ["overviewMutedBadge", "relayMutedBadge", "relayMutedBadgePage"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle("hidden", !isMuted);
    });

    ["overviewDrillBadge", "relayDrillBadge", "relayDrillBadgePage"].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle("hidden", !isDrill);
    });

    document.querySelectorAll('[data-control="mute-buzzer"]').forEach(btn => {
        btn.textContent = isMuted ? "Unmute Sound" : "Mute Sound";
        btn.classList.toggle("is-active", isMuted);
    });

    document.querySelectorAll('[data-control="drill-mode"]').forEach(btn => {
        btn.textContent = isDrill ? "Drill Mode: On" : "Drill Mode: Off";
        btn.classList.toggle("is-active", isDrill);
    });

    const banner = document.getElementById("criticalEventBanner");
    const bannerText = document.getElementById("criticalBannerText");
    if (banner) {
        banner.classList.toggle("hidden", !showEventBanner);
        banner.classList.toggle("is-warn", !isCritical && isWarning);
    }
    if (bannerText) {
        bannerText.textContent = isCritical ? "CRITICAL MOTION DETECTED" : "ELEVATED MOTION DETECTED";
    }

    const decisionHeader = document.getElementById("criticalDecisionHeader");
    const decisionBody = document.getElementById("criticalDecisionBody");
    if (decisionHeader && decisionBody && isEventTriggered) {
        decisionHeader.textContent = isCritical ? "Critical Motion Alert" : "Elevated Motion Alert";
        decisionBody.textContent = isCritical
            ? "Strong ground motion was detected. Choose whether to dismiss this alert as a false alarm or initiate an emergency."
            : "Elevated ground motion was detected. Choose whether to dismiss this alert as a false alarm or initiate an emergency.";
    }

    const modal = document.getElementById("criticalEventModal");
    if (modal && !modal.classList.contains("hidden") && eventStatus !== "pending") {
        closeCriticalEventModal();
    }

}


function openEventDecisionModal() {

    const modal = document.getElementById("criticalEventModal");
    const stepDecision = document.getElementById("modalStepDecision");
    const stepConfirm = document.getElementById("modalStepConfirm");
    if (!modal || !stepDecision || !stepConfirm) return;

    pendingControlAction = null;
    stepDecision.classList.remove("hidden");
    stepConfirm.classList.add("hidden");
    modal.classList.remove("hidden");

}


function openOperatorConfirmModal(actionKey) {

    const cfg = EVENT_ACTION_CONFIG[actionKey];
    const modal = document.getElementById("criticalEventModal");
    const stepDecision = document.getElementById("modalStepDecision");
    const stepConfirm = document.getElementById("modalStepConfirm");
    const headerEl = document.getElementById("criticalConfirmHeader");
    const bodyEl = document.getElementById("criticalConfirmBody");
    const submitBtn = document.getElementById("btnConfirmSubmit");
    if (!cfg || !modal || !stepDecision || !stepConfirm || !headerEl || !bodyEl || !submitBtn) return;

    pendingControlAction = actionKey;
    headerEl.textContent = cfg.header;
    bodyEl.textContent = cfg.body;
    submitBtn.textContent = cfg.confirmLabel;
    submitBtn.className = cfg.confirmClass;
    stepDecision.classList.add("hidden");
    stepConfirm.classList.remove("hidden");
    modal.classList.remove("hidden");

}


function closeCriticalEventModal() {

    if (controlRequestInFlight) return;
    const modal = document.getElementById("criticalEventModal");
    const stepDecision = document.getElementById("modalStepDecision");
    const stepConfirm = document.getElementById("modalStepConfirm");
    pendingControlAction = null;
    if (stepDecision) stepDecision.classList.remove("hidden");
    if (stepConfirm) stepConfirm.classList.add("hidden");
    if (modal) modal.classList.add("hidden");

}


async function postRelayControl(endpoint) {

    controlRequestInFlight = true;
    const submitBtn = document.getElementById("btnConfirmSubmit");
    const cancelBtn = document.getElementById("btnConfirmCancel");
    if (submitBtn) submitBtn.disabled = true;
    if (cancelBtn) cancelBtn.disabled = true;

    try {

        const res = await fetch(`${SEVA_API_BASE}/api/relay/control/${endpoint}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" }
        });

        if (!res.ok) {
            throw new Error(`HTTP ${res.status} on /api/relay/control/${endpoint}`);
        }

        return await res.json();

    } finally {

        controlRequestInFlight = false;
        if (submitBtn) submitBtn.disabled = false;
        if (cancelBtn) cancelBtn.disabled = false;

    }

}


function setupRelayControlUI() {

    const banner = document.getElementById("criticalEventBanner");
    const modal = document.getElementById("criticalEventModal");
    const closeBtn = document.getElementById("criticalModalCloseBtn");
    const confirmCloseBtn = document.getElementById("criticalConfirmCloseBtn");
    const cancelBtn = document.getElementById("btnConfirmCancel");
    const submitBtn = document.getElementById("btnConfirmSubmit");

    if (banner) {
        banner.addEventListener("click", openEventDecisionModal);
        banner.addEventListener("keydown", event => {
            if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                openEventDecisionModal();
            }
        });
    }

    document.querySelectorAll("[data-event-action]").forEach(btn => {
        btn.addEventListener("click", () => {
            openOperatorConfirmModal(btn.dataset.eventAction);
        });
    });

    if (closeBtn) {
        closeBtn.addEventListener("click", closeCriticalEventModal);
    }

    if (confirmCloseBtn) {
        confirmCloseBtn.addEventListener("click", closeCriticalEventModal);
    }

    if (cancelBtn) {
        cancelBtn.addEventListener("click", closeCriticalEventModal);
    }

    if (modal) {
        modal.addEventListener("click", event => {
            if (event.target === modal) {
                closeCriticalEventModal();
            }
        });
    }

    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && modal && !modal.classList.contains("hidden")) {
            closeCriticalEventModal();
        }
    });

    if (submitBtn) {
        submitBtn.addEventListener("click", async () => {
            const cfg = EVENT_ACTION_CONFIG[pendingControlAction];
            if (!cfg || controlRequestInFlight) return;
            try {
                await postRelayControl(cfg.endpoint);
                closeCriticalEventModal();
                showOperatorStatus(cfg.statusText, cfg.statusClass);
                await pollRelayTelemetry();
            } catch (error) {
                console.error("Failed to apply operator control action:", error);
            }
        });
    }

    document.querySelectorAll("[data-control]").forEach(btn => {
        btn.addEventListener("click", async () => {
            if (controlRequestInFlight) return;
            const action = btn.dataset.control;
            try {
                const res = await postRelayControl(action);
                if (action === "mute-buzzer") {
                    const muted = Boolean(res?.control?.mute_buzzer);
                    showOperatorStatus(
                        muted ? "Sound muted — active alerts remain visible." : "Sound unmuted.",
                        "operator-status"
                    );
                } else if (action === "drill-mode") {
                    const drill = Boolean(res?.control?.drill_mode);
                    showOperatorStatus(
                        drill ? "Drill mode enabled." : "Drill mode disabled.",
                        "operator-status"
                    );
                }
                await pollRelayTelemetry();
            } catch (error) {
                console.error("Failed to toggle operator control:", error);
            }
        });
    });

}


async function pollRelayTelemetry() {

    try {

        const [latestRes, historyRes] = await Promise.all([
            fetch(`${SEVA_API_BASE}/api/relay/latest`, { cache: "no-store" }),
            fetch(`${SEVA_API_BASE}/api/relay/history?limit=100&order=desc`, { cache: "no-store" })
        ]);

        if (!latestRes.ok) {
            throw new Error(`HTTP ${latestRes.status} on /api/relay/latest`);
        }

        const latestData = await latestRes.json();
        renderRelayLatest(latestData);

        if (historyRes.ok) {
            const historyData = await historyRes.json();
            renderRelayHistory(historyData);
        }

    } catch (error) {

        renderRelayOfflineError(error);

    }

}

}

/* =====================================
   INITIALIZE APPLICATION
===================================== */

document.addEventListener("DOMContentLoaded", function () {

    // Sidebar navigation
    setupNavigation();

    // Sidebar hamburger toggle
    setupMenuToggle();

    // History filter and search
    setupHistoryFilters();

    // Export format menu
    setupExportMenu();

    // Building search + dropdown
    setupBuildingFilters();

    // Critical event modal & software relay controls
    setupRelayControlUI();

    // Initialize dashboard charts
    initializeChart("seismicChart");

    initializeChart("activityChart");

    // Initialize maps
    initializeMap("map");

    initializeMap("activityMap");

    // Initial building table
    updateBuildingTable();

    // Initial summary cards
    updateOverview();

    // Fetch live or fixture relay telemetry and poll every second
    pollRelayTelemetry();
    setInterval(pollRelayTelemetry, RELAY_POLL_INTERVAL_MS);

});


// =====================================
// HTML BUTTON ACCESS
// =====================================

window.showPage = showPage;

window.exportHistoryPDF = exportHistoryPDF;

window.exportHistoryExcel = exportHistoryExcel;
