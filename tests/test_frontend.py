import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendChecks(unittest.TestCase):
    def test_python_dependencies_file_exists_and_is_used(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        for package in ("requests", "beautifulsoup4", "pdfplumber"):
            self.assertRegex(requirements, rf"(?m)^{package}([<=>!~]|$)")
        schedule_workflow = (ROOT / ".github" / "workflows" / "update_schedule.yml").read_text(encoding="utf-8")
        tests_workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        for workflow in (schedule_workflow, tests_workflow):
            self.assertIn("cache-dependency-path: requirements.txt", workflow)
            self.assertIn("python -m pip install -r requirements.txt", workflow)

    def test_fluid_color_theme_is_defined_and_accessible(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("--remote:#00ff00", html)
        self.assertIn("--onsite:#ff3030", html)
        self.assertIn("--terminal-green:#00ff00", html)
        self.assertIn(".class-card.cancelled{", html)
        self.assertIn(".class-card.cancelled{", html)
        self.assertIn("background:var(--terminal-bg)!important", html)
        self.assertIn('<meta name="theme-color" content="#050806">', html)

    def test_terminal_palette_uses_high_contrast_status_colors(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for token in (
            "--terminal-green:#00ff00",
            "--terminal-red:#ff3030",
            "--terminal-remote:#00ff00",
            "--terminal-cyan:#00e5ff",
            "--terminal-amber:#ffbf00",
            ".calendar-day .dots i{width:6px;height:6px;border-radius:1px;background:var(--terminal-red)",
            ".calendar-day .dots i.remote{background:var(--terminal-green)",
            ".legend i.onsite{background:var(--terminal-red)",
            ".legend i.remote{background:var(--terminal-green)",
        ):
            self.assertIn(token, html)

    def test_manifest_is_valid_and_pwa_ready(self):
        manifest = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["background_color"], "#050806")
        self.assertEqual(manifest["theme_color"], "#050806")
        self.assertTrue(manifest["start_url"])
        self.assertTrue(manifest["icons"])

    def test_page_contains_requested_layout_and_author(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for required in (
            "linear-gradient(180deg,#070918 0%,#0c1230 52%,#111a43 100%)",
            "Bezpieczeństwo Narodowe",
            "weekStrip",
            "weekGrid",
            "monthGrid",
            "szymon@mandaro.eu",
            "notifications.json",
            "Włącz powiadomienia",
            "push-config.js",
            "STACJONARNE",
            "ZDALNE",
        ):
            self.assertIn(required, html)
        self.assertNotIn(">BN1<", html)

    def test_search_is_global_and_not_embedded_in_main_toolbar(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="openGlobalSearch"', html)
        self.assertIn('id="searchOverlay"', html)
        self.assertIn('id="globalSearchInput"', html)
        self.assertIn("function searchPlan(query)", html)
        self.assertIn("group.occurrences.forEach", html)
        self.assertNotIn('id="openSearchFromMonth"', html)
        self.assertNotIn('id="subjectSearch"', html)
        self.assertNotIn('id="openFilters"', html)
        header = html.split('<header class="topbar surface">', 1)[1].split("</header>", 1)[0]
        self.assertIn('id="openGlobalSearch"', header)
        self.assertNotIn('id="subjectSearch"', header)

    def test_week_view_hides_day_navigation_and_uses_compact_week_toolbar(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="dayNavigation"', html)
        self.assertIn("$('dayNavigation').hidden=view!=='day'", html)
        self.assertIn('class="week-nav"', html)
        self.assertIn("week-nav-button", html)
        self.assertIn("week-download", html)
        self.assertIn('white-space:nowrap;font-size:12px', html)

    def test_mobile_week_view_stacks_all_seven_days_without_horizontal_scrolling(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn(".week-grid{grid-template-columns:minmax(0,1fr);gap:9px}", html)
        self.assertIn(".week-view-scroll{overflow-x:visible;overflow-y:visible;padding-bottom:0}", html)
        self.assertIn(".week-day-header{display:flex;align-items:center;justify-content:space-between", html)

    def test_default_date_stays_on_today_until_midnight(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        match = re.search(r"function defaultSelectedISODate\(now=new Date\(\)\)\{.*?\n    \}", html, re.S)
        self.assertIsNotNone(match, "Brak funkcji wyboru domyślnej daty")
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed in this environment")
        script = match.group(0) + """
console.log(defaultSelectedISODate(new Date(2026, 10, 15, 14, 47)));
console.log(defaultSelectedISODate(new Date(2026, 10, 15, 19, 31)));
console.log(defaultSelectedISODate(new Date(2026, 10, 16, 0, 1)));
"""
        result = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.strip().splitlines(), [
            "2026-11-15",
            "2026-11-15",
            "2026-11-16",
        ])

    def test_day_chip_captures_its_own_date_when_clicked(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        strip = re.search(r"function renderWeekStrip\(\)\{.*?\n    \}", html, re.S)
        self.assertIsNotNone(strip)
        code = strip.group(0)
        self.assertIn("const dayISO=iso", code)
        self.assertIn("btn.addEventListener('click',()=>selectedDateChange(btn.dataset.date))", code)
        self.assertNotIn("btn.addEventListener('click',()=>selectedDateChange(iso))", code)
        self.assertIn("btn.dataset.date=dayISO", code)

    def test_clicking_tuesday_17_renders_only_its_own_schedule(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        schedule = json.loads((ROOT / "schedule.json").read_text(encoding="utf-8"))
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed in this environment")

        selected = re.search(r"function selectedDateChange\(iso\)[^\n]*", html)
        strip = re.search(r"function renderWeekStrip\(\)\{.*?\n    \}", html, re.S)
        day = re.search(r"function renderDay\(\)\{.*?\n    \}", html, re.S)
        day_data = re.search(r"function dayData\(iso\)\{.*?\}", html)
        item_mode = re.search(r"function itemMode\(item,day\)\{.*?\}", html)
        filtered = re.search(r"function filteredItems\(day\)\{.*?\}", html)
        is_cancelled = re.search(r"function isCancelledItem\(item\)\{.*?\}", html)
        parse_iso = re.search(r"function parseISO\(iso\)\{.*?\}", html)
        add_days = re.search(r"function addDays\(iso,n\)\{.*?\}", html)
        iso_date = re.search(r"function isoDate\(d\)\{.*?\}", html)
        polish_date = re.search(r"function polishDate\(iso\)\{.*?\}", html)
        weekdays = re.search(r"const weekdays=\[[^;]+;", html)
        weekdays_short = re.search(r"const weekdaysShort=\[[^;]+;", html)

        for name, match in (
            ("selectedDateChange", selected), ("renderWeekStrip", strip), ("renderDay", day),
            ("dayData", day_data), ("itemMode", item_mode), ("filteredItems", filtered),
            ("isCancelledItem", is_cancelled), ("parseISO", parse_iso), ("addDays", add_days), ("isoDate", iso_date), ("polishDate", polish_date),
            ("weekdays", weekdays), ("weekdaysShort", weekdays_short),
        ):
            self.assertIsNotNone(match, f"Brak funkcji/stałej {name}")

        fixture = json.dumps({date: schedule["days"][date] for date in ("2026-11-16", "2026-11-17")}, ensure_ascii=False)
        script = r'''
const state = {
  selectedDate: "2026-11-16",
  hasUserSelectedDate: false,
  month: 10,
  days: FIXTURE,
  isLoading: false,
  loadError: false
};
const dayCount = {textContent: ""};
const dayClasses = {innerHTML: ""};
const container = {children: [], clientWidth: 1200, scrollLeft: 0};
Object.defineProperty(container, "innerHTML", {
  get() { return ""; },
  set(_) { this.children = []; }
});
container.append = function(button) {
  button.offsetLeft = this.children.length * 68;
  button.offsetWidth = 60;
  this.children.push(button);
};
container.querySelector = function(selector) {
  if (selector !== ".date-chip.active") return null;
  return this.children.find(button => button.className.includes("active")) || null;
};
function $(id) {
  if (id === "weekStrip") return container;
  if (id === "dayCount") return dayCount;
  if (id === "dayClasses") return dayClasses;
  throw new Error("Unexpected DOM id: " + id);
}
global.window = {scrollTo() {}};
global.document = {
  createElement() {
    return {
      dataset: {},
      className: "",
      innerHTML: "",
      offsetLeft: 0,
      offsetWidth: 0,
      setAttribute() {},
      addEventListener(name, callback) { if (name === "click") this.click = callback; },
      append() {}
    };
  }
};
function classCard(item) {
  return item.time + "|" + item.title + "\\n";
}
function renderUpcomingLessons() {}
function renderAll() { renderWeekStrip(); renderDay(); }
''' .replace("FIXTURE", fixture) + "\n" + "\n".join(
            match.group(0) for match in (
                parse_iso, add_days, iso_date, polish_date, day_data, item_mode, filtered,
                weekdays, weekdays_short, selected, strip, day, is_cancelled
            )
        ) + r'''
renderAll();
const tuesday = container.children.find(button => button.dataset.date === "2026-11-17");
if (!tuesday) throw new Error("Nie znaleziono przycisku dla 17.11.2026");
tuesday.click();
const renderedItems = dayClasses.innerHTML.trim().split("\\n").filter(Boolean).map(row => { const [time, title] = row.split("|"); return {time, title}; });
console.log(JSON.stringify({
  selectedDate: state.selectedDate,
  buttonDate: tuesday.dataset.date,
  dayCount: dayCount.textContent,
  renderedItems
}));
'''
        result = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
        output = json.loads(result.stdout)
        self.assertEqual(output["selectedDate"], "2026-11-17")
        self.assertEqual(output["buttonDate"], "2026-11-17")
        self.assertEqual(output["dayCount"], "2 zajęcia")
        self.assertEqual(
            output["renderedItems"],
            [
                {"time": "16:45-18:15", "title": "Elementy samoobrony"},
                {"time": "18:30-19:15", "title": "Elementy samoobrony"},
            ],
        )

    def test_cancelled_classes_render_red_and_are_not_counted_as_normal_lessons(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        source_day = {
            "mode": "STACJONARNE",
            "items": [
                {"time": "15:00-15:45", "title": "Podstawy ekonomii", "lecturer": "dr Małgorzata Guziń",
                 "type": "ćwiczenia", "mode": "STACJONARNE", "status": "ODWOŁANE",
                 "status_reason": "Zwolnienie lekarskie", "status_source": "PDF_TEXT_AND_RED_FRAME"},
                {"time": "15:45-16:30", "title": "Podstawy ekonomii", "lecturer": "dr Małgorzata Guziń",
                 "type": "ćwiczenia", "mode": "STACJONARNE", "status": "ODWOŁANE",
                 "status_reason": "Zwolnienie lekarskie", "status_source": "PDF_TEXT_AND_RED_FRAME"},
                {"time": "16:45-17:30", "title": "Podstawy ekonomii", "lecturer": "dr Małgorzata Guziń",
                 "type": "ćwiczenia", "mode": "STACJONARNE", "status": "ODWOŁANE",
                 "status_reason": "Zwolnienie lekarskie", "status_source": "PDF_TEXT_AND_RED_FRAME"},
                {"time": "17:30-18:15", "title": "Podstawy ekonomii", "lecturer": "dr Małgorzata Guziń",
                 "type": "ćwiczenia", "mode": "STACJONARNE", "status": "ODWOŁANE",
                 "status_reason": "Zwolnienie lekarskie", "status_source": "PDF_TEXT_AND_RED_FRAME"},
                {"time": "18:30-20:00", "title": "Wspólna polityka zagraniczna i bezpieczeństwo",
                 "lecturer": "dr Jolanta Martuszewska", "type": "ćwiczenia", "mode": "STACJONARNE", "room": "105"},
            ],
        }
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn(".class-card.cancelled{", html)
        self.assertIn(".class-status{", html)

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed in this environment")
        card = re.search(r"function classCard\(item,day\)\{.*?\n\s+\}", html, re.S)
        item_mode = re.search(r"function itemMode\(item,day\)\{.*?\}", html)
        is_cancelled = re.search(r"function isCancelledItem\(item\)\{.*?\}", html)
        for name, match in (("classCard", card), ("itemMode", item_mode), ("isCancelledItem", is_cancelled)):
            self.assertIsNotNone(match, f"Brak funkcji {name}")
        script = r"""
const day = __DAY__;
function esc(value){return String(value??'');}
""" .replace("__DAY__", json.dumps(source_day, ensure_ascii=False)) + "\n" + "\n".join(
            match.group(0) for match in (item_mode,is_cancelled,card)
        ) + r"""
const html = day.items.map(item => classCard(item,day)).join("");
console.log(JSON.stringify({
  html,
  cancelled: day.items.filter(isCancelledItem).length,
  active: day.items.filter(item => !isCancelledItem(item)).length
}));
"""
        result = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
        output = json.loads(result.stdout)
        self.assertEqual(output["cancelled"], 4)
        self.assertEqual(output["active"], 1)
        self.assertEqual(output["html"].count("class-card cancelled"), 4)
        self.assertEqual(output["html"].count("Zwolnienie lekarskie"), 4)
        self.assertEqual(output["html"].count("ODWOŁANE"), 4)
        self.assertIn("Wspólna polityka zagraniczna", output["html"])

    def test_explicit_date_deep_links_override_automatic_date(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("hasExplicitDate?queryDate:localISODate()", html)
        self.assertIn("!state.hasExplicitDate&&!state.hasUserSelectedDate", html)

    def test_day_strip_is_horizontally_scrollable_and_covers_schedule_dates(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn(".week-strip{display:flex", html)
        self.assertIn("overflow-x:auto", html)
        self.assertIn("touch-action:pan-x", html)
        self.assertIn("scroll-snap-type:x proximity", html)
        self.assertIn("const dates=Object.keys(state.days).sort()", html)
        self.assertIn("container.scrollLeft=Math.max(0,active.offsetLeft-(container.clientWidth-active.offsetWidth)/2)", html)

    def test_open_notification_restores_day_navigation(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("state.view='day';$('dayNavigation').hidden=false", html)

    def test_global_header_search_and_icon_only_day_actions(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="openGlobalSearch"', html)
        self.assertIn('id="copyDay"', html)
        self.assertIn('id="downloadDay"', html)
        self.assertIn('aria-label="Kopiuj plan wybranego dnia"', html)
        self.assertIn('aria-label="Pobierz plan wybranego dnia jako TXT"', html)
        self.assertNotIn('id="openSearchFromMonth"', html)
        self.assertNotIn("Kopiuj TXT", html)
        self.assertNotIn("Pobierz .txt", html)

    def test_global_subject_search_groups_all_matching_dates(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("const groups=new Map()", html)
        self.assertIn("group.occurrences.forEach", html)
        self.assertIn("search-occurrence-date", html)
        self.assertIn("search-occurrence-time", html)
        self.assertIn("weekdays[parseISO(date).getDay()]", html)

    def test_day_navigation_shows_weekday_chips_without_selected_datebar(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        navigation = html.split('<div class="day-navigation" id="dayNavigation">', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="weekStrip"', navigation)
        self.assertNotIn('id="selectedDateLabel"', html)
        self.assertNotIn('id="selectedWeekdayLabel"', html)
        self.assertNotIn('id="selectedModeBadge"', html)
        self.assertNotIn('id="previousDay"', html)
        self.assertNotIn('id="nextDay"', html)
        self.assertNotIn("function renderDateHeader", html)

    def test_copy_download_icons_are_in_header_and_not_below_day_strip(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        header = html.split('<header class="topbar surface">', 1)[1].split("</header>", 1)[0]
        day_navigation = html.split('<div class="day-navigation" id="dayNavigation">', 1)[1].split('<main>', 1)[0]
        self.assertIn('id="copyDay"', header)
        self.assertIn('id="downloadDay"', header)
        self.assertNotIn('id="copyDay"', day_navigation)
        self.assertNotIn('id="downloadDay"', day_navigation)

    def test_brand_name_uses_regular_not_bold_weight(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('.brand-title{font-size:14px!important;font-weight:600!important', html)

    def test_day_view_shows_loading_skeleton_before_schedule_arrives(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("isLoading:true", html)
        self.assertIn("function renderLoadingDay(host)", html)
        self.assertIn('class="skeleton-card"', html)
        self.assertIn("state.isLoading=false", html)

    def test_empty_day_shows_the_next_available_lessons(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("function renderUpcomingLessons(host)", html)
        self.assertIn("Najbliższe zajęcia", html)
        self.assertIn("items.slice(0,3)", html)
        self.assertIn("Przejdź do planu tego dnia", html)
        self.assertIn("date>=anchor", html)

    def test_sync_bar_distinguishes_plan_change_from_browser_fetch(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("Plan ostatnio zmieniono:", html)
        self.assertIn("Dane pobrano:", html)
        self.assertIn("state.lastFetchedAt=new Date()", html)
        self.assertIn(r"/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})$/", html)
        self.assertNotIn("Ostatnia synchronizacja:", html)
        sync_css = html.split(".syncbar{", 1)[1].split("}", 1)[0]
        self.assertNotIn("margin-top:auto", sync_css)

    def test_terminal_header_actions_have_distinct_colors(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for token in (
            ".header-actions #copyDay{color:var(--terminal-green)",
            ".header-actions #downloadDay{color:var(--terminal-amber)",
            ".header-actions #openGlobalSearch{color:var(--terminal-cyan)",
            ".header-actions #openNotifications{color:var(--terminal-violet)",
            ".header-actions #openSettings{color:var(--terminal-pink)",
        ):
            self.assertIn(token, html)

    def test_every_javascript_element_reference_exists(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        defined_ids = set(re.findall(r'\bid="([^"]+)"', html))
        referenced_ids = set(re.findall(r"\$\('([^']+)'\)", html))
        missing = sorted(referenced_ids - defined_ids)
        self.assertFalse(missing, f"JavaScript references missing DOM IDs: {missing}")

    def test_inline_javascript_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed in this environment")
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        self.assertTrue(scripts, "Brak skryptu aplikacji w index.html")
        with tempfile.TemporaryDirectory() as temp_dir:
            script_path = Path(temp_dir) / "app.js"
            script_path.write_text("\n".join(scripts), encoding="utf-8")
            subprocess.run([node, "--check", str(script_path)], check=True, capture_output=True, text=True)

    def test_cloudflare_worker_syntax_and_config(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed in this environment")
        worker = ROOT / "cloudflare" / "src" / "index.js"
        subprocess.run([node, "--check", str(worker)], check=True, capture_output=True, text=True)
        config = (ROOT / "cloudflare" / "wrangler.toml").read_text(encoding="utf-8")
        self.assertIn('binding = "PUSH_KV"', config)
        self.assertIn('name = "plan-bn-push"', config)
        self.assertIn('previews = { }', config)
        self.assertIn('crons = ["*/10 * * * *"]', config)
        self.assertIn('MONITOR_BASELINE_URL = "https://www.edukacja.pans-koszalin.pl/mod/resource/view.php?id=136886"', config)
        self.assertIn('MONITOR_BASELINE_SHA256 = "7c59ce3af271d635838eb3e57683dbd4e90765b7e34e290175ee199a0033eb04"', config)
        self.assertIn('PUBLISHED_SCHEDULE_URL = "https://raw.githubusercontent.com/s2czk/plan-bn/main/schedule.json"', config)

        package_data = json.loads((ROOT / "cloudflare" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package_data["scripts"]["deploy"], "wrangler deploy")
        self.assertEqual(package_data["scripts"]["preview"], "wrangler preview")
        self.assertEqual(package_data["devDependencies"]["wrangler"], "4.170.0")
        self.assertNotIn("web-push", package_data["devDependencies"])
        self.assertGreaterEqual(int(package_data["engines"]["node"].replace(">=", "")), 22)

    def test_new_plan_publication_has_a_distinct_notification_label(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("type==='published'?'NOWY PLAN'", html)

    def test_schedule_polling_avoids_top_of_hour_and_has_three_checks_per_hour(self):
        workflow = (ROOT / ".github" / "workflows" / "update_schedule.yml").read_text(encoding="utf-8")
        self.assertIn("cron: '5,25,45 6-23 * * *'", workflow)
        self.assertIn("timezone: 'Europe/Warsaw'", workflow)

    def test_workflow_contains_push_alert_for_automation_failures(self):
        workflow = (ROOT / ".github" / "workflows" / "update_schedule.yml").read_text(encoding="utf-8")
        self.assertIn("if: ${{ failure() }}", workflow)
        self.assertIn("Błąd aktualizacji planu PANS", workflow)

    def test_schedule_audit_checks_source_identity_and_checksum(self):
        audit = (ROOT / "audit_plan.py").read_text(encoding="utf-8")
        self.assertIn('stored_payload.get("source_url") != resource_url', audit)
        self.assertIn('stored_payload.get("source_sha256") != source_hash', audit)

    def test_service_worker_fetches_push_config_from_network_first(self):
        service_worker = (ROOT / "sw.js").read_text(encoding="utf-8")
        self.assertIn('pans-plan-shell-v15', service_worker)
        self.assertIn('const isNavigation = request.mode === "navigate" || url.pathname.endsWith("/index.html")', service_worker)
        self.assertIn('const liveRequest = new Request(request, { cache: "no-store" })', service_worker)
        self.assertIn('const isPushConfig = url.pathname.endsWith("/push-config.js")', service_worker)
        self.assertIn('new Request(request, { cache: "no-store" })', service_worker)
        self.assertIn('const response = await fetch(liveRequest)', service_worker)
        self.assertIn('const stableRequest = new Request(url.origin + url.pathname', service_worker)
        self.assertIn('await cache.put(stableRequest, response.clone())', service_worker)
        self.assertIn('caches.match(stableRequest)', service_worker)


    def test_full_pdf_audit_is_mandatory_before_schedule_publication(self):
        workflow = (ROOT / ".github" / "workflows" / "update_schedule.yml").read_text(encoding="utf-8")
        audit_pos = workflow.find("run: python audit_plan.py")
        publish_pos = workflow.find("name: Zapisz plan, historię i oczekujące powiadomienia")
        self.assertGreaterEqual(audit_pos, 0)
        self.assertGreater(publish_pos, audit_pos)
        audit_section = workflow[workflow.rfind("- name:", 0, audit_pos):audit_pos]
        self.assertNotIn("if:", audit_section)

    def test_push_backend_setup_is_documented(self):
        setup = (ROOT / "cloudflare" / "README.md").read_text(encoding="utf-8")
        for value in ("PUSH_WORKER_URL", "PUSH_DISPATCH_TOKEN", "VAPID_PRIVATE_KEY", "PUSH_KV",
                      "Root directory", "npm install --no-audit --no-fund",
                      "npm run deploy", "Enable Preview Builds"):
            self.assertIn(value, setup)



    def test_ci_uses_current_setup_node_major(self):
        workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("uses: actions/setup-node@v7", workflow)
        self.assertIn("node-version: '26'", workflow)
        self.assertIn("python-version: '3.15'", workflow)


    def test_production_updater_uses_current_stable_python_line(self):
        workflow = (ROOT / ".github" / "workflows" / "update_schedule.yml").read_text(encoding="utf-8")
        self.assertIn("python-version: '3.15'", workflow)


    def test_terminal_green_interface_uses_monospace_and_plain_dark_surfaces(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("TERMINAL UI", html)
        self.assertIn('font-family:"JetBrains Mono"', html)
        self.assertIn("--terminal-green:#00ff00", html)
        self.assertIn("body:before,body:after", html)
        self.assertIn("backdrop-filter:none!important", html)
        self.assertIn('id="weekStrip"', html)
        self.assertIn('id="searchOverlay"', html)
        self.assertIn('id="notificationsOverlay"', html)

    def test_pwa_terminal_icon_and_cache_are_updated(self):
        icon = (ROOT / "icon.svg").read_text(encoding="utf-8")
        manifest = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
        service_worker = (ROOT / "sw.js").read_text(encoding="utf-8")
        self.assertIn("#00ff00", icon)
        self.assertEqual(manifest["theme_color"], "#050806")
        self.assertIn("pans-plan-shell-v15", service_worker)


    def test_terminal_options_have_distinct_phosphor_color_coding(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        for value in (
            "--terminal-green:#00ff00",
            "--terminal-cyan:#00e5ff",
            "--terminal-amber:#ffbf00",
            "--terminal-violet:#c17aff",
            "--terminal-pink:#ff62d5",
            '.tabs .tab:nth-child(1)',
            '.tabs .tab:nth-child(2)',
            '.tabs .tab:nth-child(3)',
            '#copyDay',
            '#downloadDay',
            '#openGlobalSearch',
            '#openNotifications',
            '#openSettings',
        ):
            self.assertIn(value, html)

    def test_jetbrains_mono_is_the_only_loaded_ui_font(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("family=JetBrains+Mono", html)
        self.assertNotIn("family=Inter", html)
        self.assertIn('button,input,select,textarea{', html)
        self.assertIn('font-family:"JetBrains Mono"', html)


    def test_day_chips_show_uppercase_weekday_and_day_month(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("weekdaysShort[d.getDay()].toUpperCase()", html)
        self.assertIn("String(d.getDate()).padStart(2,'0')+'.'+String(d.getMonth()+1).padStart(2,'0')", html)

    def test_week_view_is_a_rolling_seven_day_window_starting_on_selected_date(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        week_dates = re.search(r"function weekDates\(startISO\)\{.*?\}", html)
        week = re.search(r"function renderWeek\(\)\{.*?\n    \}", html, re.S)
        export = re.search(r"function weekTxt\(\)\{.*?\n    \}", html, re.S)
        self.assertIsNotNone(week_dates)
        self.assertIsNotNone(week)
        self.assertIsNotNone(export)
        self.assertIn("weekDates(state.selectedDate)", week.group(0))
        self.assertIn("weekDates(state.selectedDate)", export.group(0))
        self.assertNotIn("mondayOf(state.selectedDate)", week.group(0))
        self.assertIn("plan_tydzien_od_", html)

    def test_clicking_calendar_date_switches_to_day_view(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        month = re.search(r"function renderMonth\(\)\{.*?\n    \}", html, re.S)
        self.assertIsNotNone(month)
        self.assertIn("setView('day',false);selectedDateChange(iso)", month.group(0))
        self.assertIn("function setView(view,shouldRender=true)", html)

    def test_calendar_and_week_legends_use_explicit_stationary_and_remote_swatches(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('<i class="onsite"></i>Stacjonarne</span><span><i class="remote"></i>Zdalne</span>'), 2)
        self.assertIn("dot.className='onsite'", html)
        self.assertIn("dot.className='remote'", html)

    def test_search_results_have_a_dedicated_scrollable_flex_region(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn(".search-panel{", html)
        self.assertIn("height:calc(100dvh - 24px)", html)
        self.assertIn("overflow:hidden!important", html)
        self.assertIn("flex:1 1 0", html)
        self.assertIn("overflow-y:auto", html)
        self.assertIn("overscroll-behavior:contain", html)
        search = re.search(r"function searchPlan\(query\)\{.*?\n    \}", html, re.S)
        self.assertIsNotNone(search)
        self.assertIn("for(const [date,day] of Object.entries(state.days||{}))", search.group(0))
        self.assertIn("for(const item of day.items||[])", search.group(0))
        self.assertNotIn("slice(", search.group(0))


if __name__ == "__main__":
    unittest.main()
