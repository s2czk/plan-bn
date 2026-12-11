# AUDYT PDF: pełne ponowne parsowanie i porównanie z opublikowanym schedule.json.
# AUDYT PDF v7: kontrola granic kolumn na tygodniowych stronach, w tym pustych dni.
# AUDYT PDF: ponowne pobranie źródła i niezależne porównanie całego opublikowanego harmonogramu.
# AUDIT RUN: trigger one controlled end-to-end Push delivery test.
# AUDIT RUN: fresh source-PDF download and end-to-end update verification.
import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from urllib.parse import urljoin

import pdfplumber
import requests
from bs4 import BeautifulSoup

COURSE_URL = "https://www.edukacja.pans-koszalin.pl/course/view.php?id=9443"
HASH_FILE = "last_hash.txt"
OUTPUT_JSON = "schedule.json"
NOTIFICATIONS_JSON = "notifications.json"
PUSH_PAYLOAD_FILE = "push_payload.json"
PENDING_PUSH_FILE = "pending_push.json"
UPDATE_SEQUENCE_FILE = "update_sequence.txt"
PARSER_VERSION_FILE = "parser_version.txt"
PARSER_VERSION = "13"
WARSAW_TZ = ZoneInfo("Europe/Warsaw")


def local_now():
    """Zwraca lokalny czas Warszawy jako naiwny datetime do istniejącego formatu JSON."""
    return datetime.now(WARSAW_TZ).replace(tzinfo=None)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Cache-Control": "no-cache, no-store, max-age=0",
    "Pragma": "no-cache",
}


def uncached_url(url):
    """Dodaje unikalny parametr, aby pośredni cache nie zwrócił starej strony/PDF."""
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}_plan_check={time.time_ns()}"
MONTHS_MAP = {
    "sty": "01", "lut": "02", "mar": "03", "kwi": "04", "maj": "05", "cze": "06",
    "lip": "07", "sie": "08", "wrz": "09", "paź": "10", "paz": "10", "lis": "11", "gru": "12",
}


def select_bn_resource_candidate(candidates):
    """Wybiera najnowszy jednoznaczny plan BN I stopnia — studia stacjonarne."""
    eligible = []
    for item in candidates:
        searchable = " ".join((item.get("label", ""), item.get("title", ""))).casefold()
        tokens = set(re.findall(r"[a-z0-9]+", searchable))
        if not {"bn", "1", "stacjonarne"}.issubset(tokens):
            continue
        if "mgr" in tokens or "niestacjonarne" in tokens:
            continue
        eligible.append(item)

    if not eligible:
        raise RuntimeError(
            "Na stronie kursu nie znaleziono planu BN I stopnia dla studiów stacjonarnych. "
            "Nie używam starego adresu zapasowego, aby nie opublikować nieaktualnego planu."
        )

    dated = []
    undated = []
    for item in eligible:
        searchable = " ".join((item.get("label", ""), item.get("title", "")))
        match = re.search(
            r"\b(20\d{2})[\s._/-]+([01]?\d)[\s._/-]+([0-3]?\d)\b",
            searchable,
        )
        parsed_date = None
        if match:
            try:
                parsed_date = datetime.strptime(
                    f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}",
                    "%Y-%m-%d",
                ).date()
            except ValueError:
                parsed_date = None
        if parsed_date is None:
            undated.append(item)
        else:
            dated.append((parsed_date, item))

    if dated and undated:
        raise RuntimeError(
            "Znaleziono zarówno datowane, jak i niedatowane plany BN I stacjonarne. "
            "Nie można bezpiecznie ustalić najnowszego dokumentu."
        )
    if not dated:
        if len(eligible) != 1:
            raise RuntimeError(
                "Znaleziono kilka planów BN I stacjonarne bez daty w nazwie. "
                "Wybór pierwszego dokumentu byłby niebezpieczny."
            )
        return eligible[0]

    newest_date = max(entry[0] for entry in dated)
    newest = [item for candidate_date, item in dated if candidate_date == newest_date]
    if len(newest) != 1:
        raise RuntimeError(
            f"Znaleziono {len(newest)} planów BN I stacjonarne z tą samą najnowszą datą "
            f"{newest_date:%Y-%m-%d}; wybór jest niejednoznaczny."
        )
    return newest[0]


def get_course_page():
    """Pobiera stronę Moodle z ponowieniami na przejściowe błędy sieci i serwera."""
    max_attempts = 4
    for attempt in range(1, max_attempts + 1):
        try:
            response = requests.get(uncached_url(COURSE_URL), headers=HEADERS, timeout=(15, 30))
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            status_code = getattr(getattr(exc, "response", None), "status_code", None)
            retryable = (
                not isinstance(exc, requests.HTTPError)
                or status_code == 429
                or (status_code is not None and status_code >= 500)
            )
            if not retryable or attempt == max_attempts:
                raise

            delay = 5 * (2 ** (attempt - 1))
            print(
                f"Przejściowy błąd pobierania strony PANS "
                f"(próba {attempt}/{max_attempts}): {exc}. "
                f"Ponawiam za {delay} s."
            )
            time.sleep(delay)


def find_bn_resource_link():
    """Pobiera stronę kursu i wybiera najnowszy, jednoznaczny plan BN I stacjonarne."""
    try:
        response = get_course_page()
    except requests.RequestException as exc:
        raise RuntimeError(
            "Nie udało się odczytać strony kursu PANS po ponowieniach. "
            "Aktualizacja została zatrzymana; nie zostanie użyty stary adres PDF."
        ) from exc

    soup = BeautifulSoup(response.text, "html.parser")
    candidates = []
    for anchor in soup.find_all("a", href=True):
        label = " ".join(anchor.get_text().split()).casefold()
        href = anchor["href"]
        if "mod/resource/view.php" in href:
            candidates.append({
                "label": label,
                "url": urljoin(COURSE_URL, href),
                "title": " ".join(str(anchor.get("title", "")).split()),
            })

    print("ZASOBY PDF NA STRONIE KURSU: " + json.dumps(candidates, ensure_ascii=False))
    selected = select_bn_resource_candidate(candidates)
    print("WYBRANY PDF BN: " + json.dumps(selected, ensure_ascii=False))
    return selected["url"], selected["label"]


def time_to_minutes(value):
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value))
    if not match:
        raise ValueError(f"Nieprawidłowy czas: {value}")
    return int(match.group(1)) * 60 + int(match.group(2))


def clean_subject_title(value):
    """Usuwa z końca tytułu techniczne dopiski PDF: godziny, typ zajęć, grupę i rok."""
    title = str(value or "")
    title = re.sub(r"\b\d{1,2}:\d{2}\b", " ", title)
    title = re.sub(r"\b(?:grupa|gr\.?)\s*[A-Za-z0-9IVX/-]+\b", " ", title, flags=re.IGNORECASE)
    title = re.sub(r"\s*\([^)]*\b20\d{2}\s*/\s*20\d{2}\b[^)]*\)\s*$", "", title, flags=re.IGNORECASE)

    type_suffix = re.search(
        r"\s*(?:[-–—]\s*)?(?:wykład|wykł\.?|wykładowy|ćwiczenia|ćwiczeń|ćw\.?)"
        r"(?:\s+[IVXLCDM]+)?\s*$",
        title,
        flags=re.IGNORECASE,
    )
    if type_suffix:
        title = title[:type_suffix.start()]
        # PDF occasionally places a room number directly before the class type.
        title = re.sub(
            r"\s+(?:020|104|105|106|107|11|3|H\d{1,3}|aula\s*\d+|10-biblioteka|hala\s+sportowa|brak\s+sal(?:i|ę))\s*$",
            "",
            title,
            flags=re.IGNORECASE,
        )

    title = re.sub(r"\s+(?:zdalnie|zda\s*dalnie|stacjonarnie)\s*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title).strip(" .-–—,:;")
    return title


def normalize_subject_title(value):
    """Porównawcza nazwa przedmiotu niezależna od typu zajęć i numeru grupy."""
    title = clean_subject_title(value).casefold()
    return re.sub(r"[^0-9a-ząćęłńóśźż]+", " ", title).strip()


def unique_values(values):
    result = []
    seen = set()
    for value in values:
        value = str(value or "").strip()
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            result.append(value)
    return result


def extract_group_labels(text):
    groups = []
    for match in re.finditer(r"\b(?:grupa|gr\.?)\s*((?:[A-Z]?\d+[A-Z]?(?:[/,-][A-Z]?\d+[A-Z]?)?|[IVX]{1,4}|[A-Z]))\b", text or "", re.IGNORECASE):
        groups.append("grupa " + match.group(1))
    return unique_values(groups)


def extract_class_types(text):
    labels = []
    if re.search(r"\bwyk[łl](?:ad|\.?)", text or "", re.IGNORECASE):
        labels.append("wykład")
    if re.search(r"\b(?:ćwiczen\w*|ćw\.?)", text or "", re.IGNORECASE):
        labels.append("ćwiczenia")
    return labels or ["zajęcia"]


def merge_adjacent_blocks(raw_blocks):
    """Łączy tylko ciągłe, aktywne bloki o identycznych metadanych. Odwołane pozycje zachowuje osobno."""
    ordered = sorted(raw_blocks, key=lambda item: (time_to_minutes(item["start"]), time_to_minutes(item["end"])))
    grouped = []

    for source in ordered:
        block = dict(source)
        block["title"] = clean_subject_title(block.get("title"))
        block.setdefault("group", "")
        block.setdefault("room", "")
        block.setdefault("lecturer", "PANS")
        block.setdefault("type", "zajęcia")
        key = normalize_subject_title(block["title"])
        if grouped:
            current = grouped[-1]
            same_metadata = all(
                current.get(field, "") == block.get(field, "")
                for field in ("lecturer", "type", "group", "room", "remote", "status", "status_reason")
            )
            contiguous = time_to_minutes(current["end"]) == time_to_minutes(block["start"])
            # Czerwone/odwołane pola są osobnymi wpisami i nie wolno ich scalać.
            if not block.get("status") and not current.get("status") and normalize_subject_title(current["title"]) == key and same_metadata and contiguous:
                current["end"] = block["end"]
                continue
        grouped.append(block)

    result = []
    for block in grouped:
        item = {
            "start": block["start"],
            "end": block["end"],
            "title": block["title"],
            "lecturer": block.get("lecturer", "PANS"),
            "type": block.get("type", "zajęcia"),
            "group": block.get("group", ""),
            "room": block.get("room", ""),
            "mode": "ZDALNE" if block.get("remote") else "STACJONARNE",
        }
        for field in ("status", "status_reason", "status_source"):
            if block.get(field):
                item[field] = block[field]
        result.append(item)
    return result



def detect_cancellation_status(chunk, red_frame=False):
    """Rozpoznaje anulowanie wpisu na podstawie tekstu i obramowania z oryginalnego PDF."""
    value = " ".join(str(chunk or "").split())
    if re.search(r"zwolnienie\s+lekar", value, re.IGNORECASE):
        source = "PDF_TEXT_AND_RED_FRAME" if red_frame else "PDF_TEXT"
        return "ODWOŁANE", "Zwolnienie lekarskie", source
    if re.search(r"\b(?:odwołan\w*|nie\s+odbęd\w*|zawieszon\w*)\b", value, re.IGNORECASE):
        return "ODWOŁANE", "Odwołanie wskazane w PDF", "PDF_TEXT"
    if red_frame:
        return "ODWOŁANE", "Czerwona ramka w źródłowym PDF", "PDF_RED_FRAME"
    return None, None, None


def extract_red_status_boxes(page):
    """Zwraca czerwone obramowania kart z PDF, niezależnie od typu obiektu PDF."""
    boxes = []
    # pdfplumber rozpoznaje prostokąty jako page.rects, a złożone obrysy jako
    # page.curves. Ograniczenie do curves pomijało zwykłe czerwone prostokąty.
    candidates = list(getattr(page, "rects", []) or []) + list(getattr(page, "curves", []) or [])
    seen = set()
    for shape in candidates:
        color = shape.get("stroking_color")
        if not (isinstance(color, (tuple, list)) and len(color) >= 3):
            continue
        red, green, blue = (float(color[0]), float(color[1]), float(color[2]))
        if not (red >= 0.75 and green <= 0.18 and blue <= 0.20 and shape.get("stroke")):
            continue
        x0, x1 = float(shape["x0"]), float(shape["x1"])
        top, bottom = float(shape["top"]), float(shape["bottom"])
        width, height = x1 - x0, bottom - top
        # Karta zajęć ma szeroki, niski kontur; odrzucamy kreski i małe ikony.
        if width < 50 or not 14 <= height <= 60 or width < height * 2:
            continue
        key = (round(x0, 1), round(x1, 1), round(top, 1), round(bottom, 1))
        if key not in seen:
            seen.add(key)
            boxes.append({"x0": x0, "x1": x1, "top": top, "bottom": bottom})
    return boxes

def extract_red_frame_flags(words, red_boxes):
    """Mapuje czerwone obramowania PDF na karty według środka wiersza z godziną."""
    time_pattern = re.compile(r"\d{1,2}:\d{2}[–—-]\d{1,2}:\d{2}")
    time_words = [
        word for word in words
        if time_pattern.fullmatch(str(word.get("text", "")).strip())
    ]
    time_words.sort(key=lambda word: (float(word.get("top", 0)), float(word.get("x0", 0))))

    flags = []
    for word in time_words:
        x0 = float(word["x0"])
        x1 = float(word.get("x1", x0))
        top = float(word.get("top", 0))
        bottom = float(word.get("bottom", top))
        cx = (x0 + x1) / 2
        cy = (top + bottom) / 2
        flags.append(any(
            box["x0"] - 1 <= cx <= box["x1"] + 1
            and box["top"] - 1 <= cy <= box["bottom"] + 1
            for box in (red_boxes or [])
        ))
    return flags



def parse_single_page(text, red_frame_flags=None):
    """Wyciąga datę i zajęcia z jednej strony PDF."""
    if not text:
        return None, None

    date_match = re.search(
        r"(sty|lut|mar|kwi|maj|cze|lip|sie|wrz|paź|paz|lis|gru)\s+(\d{1,2})\s*,\s*(\d{4})",
        text,
        re.IGNORECASE,
    )
    if not date_match:
        return None, None

    month = MONTHS_MAP[date_match.group(1).lower()]
    day_number = int(date_match.group(2))
    year_number = int(date_match.group(3))
    iso_date = f"{year_number}-{month}-{day_number:02d}"
    datetime.strptime(iso_date, "%Y-%m-%d")

    pattern = re.compile(r"(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})")
    matches = list(pattern.finditer(text))
    if not matches:
        return iso_date, None

    raw_blocks = []
    for index, match in enumerate(matches):
        start_time = match.group(1).zfill(5)
        end_time = match.group(2).zfill(5)
        chunk_start = match.end()
        chunk_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chunk = " ".join(text[chunk_start:chunk_end].split())

        class_types = extract_class_types(chunk)
        groups = extract_group_labels(chunk)
        remote = bool(re.search(r"Zdalnie|Zda\s*dalnie", chunk, re.IGNORECASE))
        red_frame = bool(red_frame_flags and index < len(red_frame_flags) and red_frame_flags[index])
        status, status_reason, status_source = detect_cancellation_status(chunk, red_frame)

        lecturer_match = re.search(
            r"((?:prof\.|dr\s+hab\.|dr|mgr|mor|mar)\s+[A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż]+\s+[A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż\-]+)",
            chunk,
            re.IGNORECASE,
        )
        lecturer = (
            lecturer_match.group(1).replace("mor ", "mgr ").replace("mar ", "mgr ")
            if lecturer_match else "PANS"
        )

        title_source = chunk[:lecturer_match.start()] if lecturer_match else chunk
        title = clean_subject_title(title_source)
        title = re.sub(r"\bWszyscy\b|\bBezpieczeństwo\s*Narodowe\b", "", title, flags=re.IGNORECASE)
        title = re.sub(r"\s+", " ", title).strip(" .-–—")
        if not title:
            raise RuntimeError(
                f"{iso_date} {match.group(0)}: karta PDF zawiera godzinę, ale nie udało się odczytać nazwy przedmiotu."
            )

        room = ""
        if not remote:
            # Godziny w tekście PDF nie mogą zostać błędnie odczytane jako numer sali.
            room_text = re.sub(r"\b\d{1,2}:\d{2}\b", " ", chunk)
            if re.search(r"Br[aą]k\s*sal", room_text, re.IGNORECASE):
                room = "BRAK SALI"
            elif re.search(r"HALA\s*SPORTOWA", room_text, re.IGNORECASE):
                room = "HALA SPORTOWA"
            elif re.search(r"10-BIBLIOTEKA", room_text, re.IGNORECASE):
                room = "10-BIBLIOTEKA"
            elif re.search(r"Aula\s*\d+", room_text, re.IGNORECASE):
                room_match = re.search(r"Aula\s*\d+", room_text, re.IGNORECASE)
                room = room_match.group(0) if room_match else ""
            elif re.search(r"\bH\d+\b", room_text):
                room_match = re.search(r"\bH\d+\b", room_text)
                room = room_match.group(0) if room_match else ""
            else:
                room_text = re.sub(r"\b20\d{2}\s*/\s*20\d{2}\b", " ", room_text)
                room_match = re.search(r"\b(0\d{2}|[1-9]\d{2})\b", room_text)
                room = room_match.group(1) if room_match else ""

        raw_block = {
            "start": start_time,
            "end": end_time,
            "title": title,
            "lecturer": lecturer,
            "type": " / ".join(class_types),
            "group": " / ".join(groups),
            "remote": remote,
            "room": room,
        }
        if status:
            raw_block.update({"status": status, "status_reason": status_reason, "status_source": status_source})
        raw_blocks.append(raw_block)

    grouped = merge_adjacent_blocks(raw_blocks)
    modes = {item["mode"] for item in grouped}
    day_mode = "MIESZANE" if len(modes) > 1 or "MIESZANE" in modes else (next(iter(modes)) if modes else "STACJONARNE")
    items = []
    for block in grouped:
        item = {
            "time": f'{block["start"]}-{block["end"]}',
            "title": block["title"],
            "lecturer": block["lecturer"],
            "type": block["type"],
            "mode": block["mode"],
        }
        if block.get("group"):
            item["group"] = block["group"]
        if block.get("room"):
            item["room"] = block["room"]
        for field in ("status", "status_reason", "status_source"):
            if block.get(field):
                item[field] = block[field]
        items.append(item)
    return iso_date, {"mode": day_mode, "items": items}


def extract_room(chunk, remote=False):
    if remote:
        return ""
    room_text = re.sub(r"\b\d{1,2}:\d{2}\b", " ", chunk)
    if re.search(r"Br[aą]k\s*sal", room_text, re.IGNORECASE):
        return "BRAK SALI"
    if re.search(r"HALA\s*SPORTOWA", room_text, re.IGNORECASE):
        return "HALA SPORTOWA"
    if re.search(r"10-BIBLIOTEKA", room_text, re.IGNORECASE):
        return "10-BIBLIOTEKA"
    if re.search(r"Aula\s*\d+", room_text, re.IGNORECASE):
        return re.search(r"Aula\s*\d+", room_text, re.IGNORECASE).group(0)
    if re.search(r"\bH\d+\b", room_text):
        return re.search(r"\bH\d+\b", room_text).group(0)
    room_text = re.sub(r"\b20\d{2}\s*/\s*20\d{2}\b", " ", room_text)
    match = re.search(r"\b(0\d{2}|[1-9]\d{2})\b", room_text)
    return match.group(1) if match else ""


def _coalesce_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    return [tuple(value) for value in merged]


def validate_day_source_text(date, source_text, day, red_frame_flags=None):
    """Obowiązkowe porównanie każdej karty w PDF z odpowiadającym jej rekordem."""
    pattern = re.compile(r"(\d{1,2}:\d{2})\s*[-–—]\s*(\d{1,2}:\d{2})")
    matches = list(pattern.finditer(source_text or ""))
    items = list((day or {}).get("items", []))
    if red_frame_flags is not None and len(red_frame_flags) != len(matches):
        raise RuntimeError(f"{date}: liczba czerwonych ramek nie zgadza się z liczbą kart.")

    source_intervals = [
        (time_to_minutes(match.group(1)), time_to_minutes(match.group(2)))
        for match in matches
    ]
    output_intervals = []
    for item in items:
        start, end = item["time"].split("-", 1)
        output_intervals.append((time_to_minutes(start), time_to_minutes(end)))
    if _coalesce_intervals(source_intervals) != _coalesce_intervals(output_intervals):
        raise RuntimeError(f"{date}: przedziały godzin w JSON nie odpowiadają kartom w PDF.")

    for index, match in enumerate(matches):
        start = time_to_minutes(match.group(1))
        end = time_to_minutes(match.group(2))
        candidates = []
        for item in items:
            item_start, item_end = item["time"].split("-", 1)
            if time_to_minutes(item_start) <= start and time_to_minutes(item_end) >= end:
                candidates.append(item)
        if len(candidates) != 1:
            raise RuntimeError(f"{date} {match.group(0)}: karta PDF nie ma dokładnie jednego rekordu JSON.")
        item = candidates[0]
        chunk_end = matches[index + 1].start() if index + 1 < len(matches) else len(source_text or "")
        chunk = (source_text or "")[match.end():chunk_end]

        lecturer_match = re.search(
            r"((?:prof\.|dr\s+hab\.|dr|mgr|mor|mar)\s+[A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż]+\s+[A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż\-]+)",
            chunk, re.IGNORECASE,
        )
        expected_lecturer = (
            lecturer_match.group(1).replace("mor ", "mgr ").replace("mar ", "mgr ")
            if lecturer_match else "PANS"
        )
        title_source = chunk[:lecturer_match.start()] if lecturer_match else chunk
        expected_title = clean_subject_title(title_source)
        expected_title = re.sub(
            r"\bWszyscy\b|\bBezpieczeństwo\s*Narodowe\b", "", expected_title, flags=re.IGNORECASE
        )
        expected_title = re.sub(r"\s+", " ", expected_title).strip(" .-–—")
        if not expected_title:
            raise RuntimeError(f"{date} {match.group(0)}: karta PDF nie zawiera rozpoznanej nazwy przedmiotu.")

        remote = bool(re.search(r"Zdalnie|Zda\s*dalnie", chunk, re.IGNORECASE))
        red_frame = bool(red_frame_flags[index]) if red_frame_flags is not None else False
        expected_status, expected_reason, expected_status_source = detect_cancellation_status(chunk, red_frame)
        # Zwolnienie lekarskie w planie PANS jest oznaczone jednocześnie tekstem
        # i czerwoną ramką. Brak ramki oznacza niepewny odczyt PDF — nie publikujemy.
        if expected_reason == "Zwolnienie lekarskie" and not red_frame:
            raise RuntimeError(
                f"{date} {match.group(0)}: nie można potwierdzić statusu ODWOŁANE — "
                "wykryto zwolnienie lekarskie w tekście, ale nie wykryto czerwonej ramki karty PDF."
            )
        expected = {
            "przedmiot": (normalize_subject_title(item.get("title", "")), normalize_subject_title(expected_title)),
            "prowadzący": (item.get("lecturer", "PANS"), expected_lecturer),
            "rodzaj": (item.get("type", "zajęcia"), " / ".join(extract_class_types(chunk))),
            "grupa": (item.get("group", ""), " / ".join(extract_group_labels(chunk))),
            "tryb": (item.get("mode", "STACJONARNE"), "ZDALNE" if remote else "STACJONARNE"),
            "sala": (item.get("room", ""), extract_room(chunk, remote)),
            "status": (item.get("status"), expected_status),
            "powód": (item.get("status_reason"), expected_reason),
            "źródło statusu": (item.get("status_source"), expected_status_source),
        }
        for field, (actual, expected_value) in expected.items():
            if actual != expected_value:
                raise RuntimeError(
                    f"{date} {match.group(0)}: niezgodność pola {field}; "
                    f"PDF={expected_value!r}, JSON={actual!r}, karta={item.get('title')!r}."
                )
    return True


def extract_weekday_labels(words):
    labels = set()
    for word in words:
        label = re.sub(r"[^\wąćęłńóśźż]", "", str(word.get("text", "")).casefold())
        if label in WEEKDAY_LABELS:
            labels.add(label)
    return labels


WEEKDAY_LABELS = ("pon", "wt", "śr", "czw", "pt", "sob", "niedz")
MONTH_ABBR = {
    1: "sty", 2: "lut", 3: "mar", 4: "kwi", 5: "maj", 6: "cze",
    7: "lip", 8: "sie", 9: "wrz", 10: "paź", 11: "lis", 12: "gru",
}


def parse_week_page_words(week_start_iso, words, page_width, red_boxes=None):
    """Rozdziela stronę tygodniowego PDF na siedem kolumn dni według współrzędnych X."""
    week_start = datetime.strptime(week_start_iso, "%Y-%m-%d").date()
    if week_start.weekday() != 0:
        return None

    # Nagłówki dni są wyśrodkowane w kolumnach. Granice liczymy z ich
    # środków, a nie z położenia godzin zajęć: pusty poniedziałek nie może
    # przesunąć wtorkowych zajęć do poniedziałkowej daty.
    headers = {}
    for word in words:
        if float(word.get("top", 999)) > 80:
            continue
        label = re.sub(r"[^\wąćęłńóśźż]", "", str(word.get("text", "")).casefold())
        if label in WEEKDAY_LABELS:
            x0 = float(word["x0"])
            x1 = float(word.get("x1", x0))
            headers[label] = (x0 + x1) / 2

    if len(headers) != 7:
        return None

    header_centers = [headers[label] for label in WEEKDAY_LABELS]
    if any(right <= left for left, right in zip(header_centers, header_centers[1:])):
        return None

    column_bounds = []
    for index, center in enumerate(header_centers):
        previous_gap = center - header_centers[index - 1] if index > 0 else header_centers[1] - center
        next_gap = header_centers[index + 1] - center if index < 6 else center - header_centers[index - 1]
        left = center - previous_gap / 2 if index == 0 else (header_centers[index - 1] + center) / 2
        right = center + next_gap / 2 if index == 6 else (center + header_centers[index + 1]) / 2
        left = max(0.0, left)
        right = min(float(page_width) + 1, right)
        if right <= left:
            return None
        column_bounds.append((left, right))

    days = {}
    for index, (left, right) in enumerate(column_bounds):
        day_date = week_start + timedelta(days=index)
        iso_date = day_date.isoformat()
        date_label = f"{MONTH_ABBR[day_date.month]} {day_date.day}, {day_date.year}"

        cell_words = [
            word for word in words
            if float(word.get("top", 0)) > 60
            and left <= float(word["x0"]) < right
        ]
        cell_words.sort(key=lambda word: (float(word.get("top", 0)), float(word.get("x0", 0))))
        cell_text = " ".join(str(word.get("text", "")) for word in cell_words)

        red_frame_flags = extract_red_frame_flags(cell_words, red_boxes)

        parsed_date, day_obj = parse_single_page(date_label + " " + cell_text, red_frame_flags)
        if parsed_date != iso_date:
            raise ValueError(f"Nieprawidłowa data kolumny PDF: oczekiwano {iso_date}, otrzymano {parsed_date}")
        day_obj = day_obj or {"mode": "STACJONARNE", "items": []}
        validate_day_source_text(iso_date, cell_text, day_obj, red_frame_flags)
        days[iso_date] = day_obj

    return days


def parse_week_page(page):
    """Parsuje nowy układ PDF: jedna strona zawiera kolumny od poniedziałku do niedzieli."""
    text = page.extract_text() or ""
    if not text:
        return None

    date_match = re.search(
        r"(sty|lut|mar|kwi|maj|cze|lip|sie|wrz|paź|paz|lis|gru)\s+(\d{1,2})\s*,\s*(\d{4})",
        text,
        re.IGNORECASE,
    )
    if not date_match:
        return None

    month = MONTHS_MAP[date_match.group(1).lower()]
    week_start_iso = f"{date_match.group(3)}-{month}-{int(date_match.group(2)):02d}"
    words = page.extract_words(
        x_tolerance=2,
        y_tolerance=3,
        keep_blank_chars=False,
        use_text_flow=False,
    )
    return parse_week_page_words(week_start_iso, words, page.width, extract_red_status_boxes(page))

def event_mode(item, day):
    return item.get("mode") or day.get("mode", "STACJONARNE")


def item_fingerprint(item, day):
    return (
        item.get("time", ""),
        item.get("title", "").strip().casefold(),
        item.get("lecturer", "").strip().casefold(),
        item.get("type", "").strip().casefold(),
        event_mode(item, day),
        item.get("room", "").strip().casefold(),
        item.get("group", "").strip().casefold(),
        item.get("status", ""),
        item.get("status_reason", "").strip().casefold(),
    )


def change_score(old_item, old_day, new_item, new_day):
    score = 0
    if old_item.get("title", "").strip().casefold() == new_item.get("title", "").strip().casefold():
        score += 40
    if old_item.get("lecturer", "").strip().casefold() == new_item.get("lecturer", "").strip().casefold():
        score += 25
    if old_item.get("time", "") == new_item.get("time", ""):
        score += 30
    elif old_item.get("time", "").split("-")[0] == new_item.get("time", "").split("-")[0]:
        score += 18
    if old_item.get("type", "") == new_item.get("type", ""):
        score += 8
    if old_item.get("group", "").strip().casefold() == new_item.get("group", "").strip().casefold():
        score += 8
    if event_mode(old_item, old_day) == event_mode(new_item, new_day):
        score += 8
    return score


def build_change_notifications(old_days, new_days, update_id, created_at=None):
    """Porównuje plany i zwraca wyłącznie rzeczywiste zmiany w zajęciach."""
    created_at = created_at or local_now().strftime("%Y-%m-%d %H:%M")
    changes = []
    for date in sorted(set(old_days) | set(new_days)):
        old_day = old_days.get(date) or {"mode": "STACJONARNE", "items": []}
        new_day = new_days.get(date) or {"mode": "STACJONARNE", "items": []}
        old_items = list(old_day.get("items") or [])
        new_items = list(new_day.get("items") or [])

        old_remaining = list(range(len(old_items)))
        new_remaining = list(range(len(new_items)))

        # Usuń pozycje identyczne, aby nie generować fałszywych alarmów.
        for old_index in list(old_remaining):
            fingerprint = item_fingerprint(old_items[old_index], old_day)
            match = next((new_index for new_index in new_remaining
                          if item_fingerprint(new_items[new_index], new_day) == fingerprint), None)
            if match is not None:
                old_remaining.remove(old_index)
                new_remaining.remove(match)

        # Dopasuj najbardziej podobne pozostałe pozycje i wykryj zmianę danych.
        candidates = []
        for oi in old_remaining:
            for ni in new_remaining:
                candidates.append((change_score(old_items[oi], old_day, new_items[ni], new_day), oi, ni))
        candidates.sort(reverse=True)
        paired_old, paired_new = set(), set()
        for score, oi, ni in candidates:
            if score < 30 or oi in paired_old or ni in paired_new:
                continue
            paired_old.add(oi)
            paired_new.add(ni)
            old_item, new_item = old_items[oi], new_items[ni]
            details = []
            if old_item.get("time") != new_item.get("time"):
                details.append(f'Godzina: {old_item.get("time", "—")} → {new_item.get("time", "—")}')
            if old_item.get("title") != new_item.get("title"):
                details.append(f'Przedmiot: {old_item.get("title", "—")} → {new_item.get("title", "—")}')
            if old_item.get("lecturer") != new_item.get("lecturer"):
                details.append(f'Prowadzący: {old_item.get("lecturer", "—")} → {new_item.get("lecturer", "—")}')
            if old_item.get("type") != new_item.get("type"):
                details.append(f'Typ zajęć: {old_item.get("type", "—")} → {new_item.get("type", "—")}')
            if old_item.get("group", "") != new_item.get("group", ""):
                details.append(f'Grupa: {old_item.get("group") or "—"} → {new_item.get("group") or "—"}')
            old_mode, new_mode = event_mode(old_item, old_day), event_mode(new_item, new_day)
            if old_mode != new_mode:
                details.append(f'Tryb: {old_mode} → {new_mode}')
            if old_item.get("room", "") != new_item.get("room", ""):
                details.append(f'Sala: {old_item.get("room") or "—"} → {new_item.get("room") or "—"}')
            old_status, new_status = old_item.get("status", ""), new_item.get("status", "")
            if old_status != new_status:
                details.append(f'Status: {old_status or "AKTYWNE"} → {new_status or "AKTYWNE"}')
            old_reason, new_reason = old_item.get("status_reason", ""), new_item.get("status_reason", "")
            if old_reason != new_reason and (old_reason or new_reason):
                details.append(f'Powód: {old_reason or "—"} → {new_reason or "—"}')
            if details:
                event_type = "cancelled" if new_status == "ODWOŁANE" and old_status != "ODWOŁANE" else (
                    "restored" if old_status == "ODWOŁANE" and new_status != "ODWOŁANE" else "changed"
                )
                event_title = "Odwołano zajęcia" if event_type == "cancelled" else (
                    "Przywrócono zajęcia" if event_type == "restored" else "Zmieniono zajęcia"
                )
                changes.append({
                    "id": f"{update_id}-{date}-change-{len(changes)+1}",
                    "date": date,
                    "type": event_type,
                    "title": event_title,
                    "message": new_item.get("title") or old_item.get("title") or "Zajęcia",
                    "details": details,
                    "created_at": created_at,
                })

        for oi in old_remaining:
            if oi in paired_old:
                continue
            item = old_items[oi]
            changes.append({
                "id": f"{update_id}-{date}-cancelled-{len(changes)+1}",
                "date": date,
                "type": "cancelled",
                "title": "Odwołano zajęcia",
                "message": item.get("title", "Zajęcia") + " · " + item.get("time", ""),
                "details": [item.get("lecturer", "Prowadzący niepodany")] + (["Grupa: " + item["group"]] if item.get("group") else []),
                "created_at": created_at,
            })

        for ni in new_remaining:
            if ni in paired_new:
                continue
            item = new_items[ni]
            mode = event_mode(item, new_day)
            details = [item.get("lecturer", "Prowadzący niepodany")]
            details.append("Tryb: " + mode)
            if item.get("room"):
                details.append("Sala: " + item["room"])
            if item.get("group"):
                details.append("Grupa: " + item["group"])
            changes.append({
                "id": f"{update_id}-{date}-added-{len(changes)+1}",
                "date": date,
                "type": "added",
                "title": "Dodano nowe zajęcia",
                "message": item.get("title", "Zajęcia") + " · " + item.get("time", ""),
                "details": details,
                "created_at": created_at,
            })
    return changes[:150]


def group_change_notifications(changes, update_id, created_at):
    """Grupuje wszystkie wykryte zmiany z jednego dnia w jeden komunikat."""
    grouped = {}
    for change in changes:
        grouped.setdefault(change.get("date", ""), []).append(change)

    summaries = []
    for date, events in sorted(grouped.items()):
        count = len(events)
        count_text = f"Wykryto {count} zmianę" if count == 1 else (
            f"Wykryto {count} zmiany" if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14
            else f"Wykryto {count} zmian"
        )
        push_labels = {"added": "DODANO", "cancelled": "ODWOŁANO", "restored": "PRZYWRÓCONO", "changed": "ZMIENIONO"}
        push_parts = []
        for event in events:
            label = push_labels.get(event.get("type"), "ZMIANA")
            part = f"{label}: {event.get('message') or event.get('title') or 'Zajęcia'}"
            details = "; ".join(event.get("details") or [])
            if details:
                part += " — " + details
            push_parts.append(part)

        summaries.append({
            "id": f"{update_id}-{date}",
            "date": date,
            "type": "summary",
            "title": "Zmiany w planie zajęć",
            "message": count_text + " w planie zajęć.",
            "push_message": (count_text + ": " + " | ".join(push_parts))[:3000],
            "events": events,
            "created_at": created_at,
            "url": f"./?date={date}",
        })
    return summaries


def build_plan_publication_notification(update_id, created_at, source_label=""):
    """Tworzy alert, gdy pojawił się nowy plik planu, choć dane zajęć się nie zmieniły."""
    publication_date = created_at.split(" ", 1)[0]
    source_detail = f"Nowy dokument źródłowy: {source_label}." if source_label else "Zmieniono dokument źródłowy planu."
    event = {
        "id": f"{update_id}-published",
        "date": publication_date,
        "type": "published",
        "title": "Opublikowano nowy plan",
        "message": "Plan BN I stacjonarne",
        "details": [
            source_detail,
            "Nie wykryto zmian w odczytanych zajęciach względem poprzedniej wersji.",
        ],
        "created_at": created_at,
    }
    return [{
        "id": f"{update_id}-publication",
        "date": publication_date,
        "type": "summary",
        "title": "Opublikowano nowy plan zajęć",
        "message": "PANS opublikowała nową wersję planu BN I stacjonarne. Nie wykryto zmian w odczytanych zajęciach.",
        "push_message": (
            "NOWY PLAN: opublikowano nową wersję planu BN I stacjonarne. "
            "Odczytany harmonogram nie różni się od poprzedniej wersji. Sprawdź aktualny plan."
        ),
        "events": [event],
        "created_at": created_at,
        "url": f"./?date={publication_date}",
    }]


def build_update_notifications(
    old_days,
    new_days,
    old_hash,
    current_hash,
    publication_changed,
    parser_only_refresh,
    update_id,
    created_at,
    source_label="",
):
    """Łączy diff zajęć z alertem o nowej publikacji PDF bez zmian w harmonogramie."""
    if parser_only_refresh or not old_days or not old_hash:
        return []

    raw_changes = build_change_notifications(old_days, new_days, update_id, created_at)
    if raw_changes:
        return group_change_notifications(raw_changes, update_id, created_at)
    if publication_changed:
        return build_plan_publication_notification(update_id, created_at, source_label)
    return []


def keep_recent_notifications(notifications, now=None):
    """Pozostawia tylko siedmiodniową historię powiadomień."""
    now = now or local_now()
    cutoff = now - timedelta(days=7)
    kept = []
    seen = set()
    for item in notifications or []:
        try:
            created = datetime.strptime(item.get("created_at", ""), "%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            continue
        if created < cutoff or created > now + timedelta(days=1):
            continue
        identifier = item.get("id")
        if not identifier or identifier in seen:
            continue
        seen.add(identifier)
        kept.append(item)
    return sorted(kept, key=lambda item: item.get("created_at", ""))


def validate_schedule(days):
    if not isinstance(days, dict) or not days:
        raise RuntimeError("Parser nie odczytał żadnego dnia — poprzedni schedule.json pozostaje bez zmian.")

    allowed_modes = {"ZDALNE", "STACJONARNE", "MIESZANE"}
    allowed_status_sources = {"PDF_TEXT", "PDF_RED_FRAME", "PDF_TEXT_AND_RED_FRAME"}

    for date, day in days.items():
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise ValueError(f"Nieprawidłowa data w planie: {date}")
        datetime.strptime(date, "%Y-%m-%d")
        if not isinstance(day, dict) or not isinstance(day.get("items"), list):
            raise ValueError(f"Nieprawidłowa struktura dnia {date}: oczekiwano tablicy items.")

        for item in day["items"]:
            if not isinstance(item, dict):
                raise ValueError(f"Nieprawidłowy rekord zajęć dla {date}.")
            title = item.get("title")
            if not isinstance(title, str) or not title.strip():
                raise ValueError(f"Brak nazwy przedmiotu dla {date}")

            item_mode = item.get("mode", day.get("mode", "STACJONARNE"))
            if item_mode not in allowed_modes:
                raise ValueError(f"Nieprawidłowy tryb zajęć {item_mode!r} dla {date}.")

            time_value = item.get("time", "")
            time_match = re.fullmatch(r"(\d{1,2}:\d{2})-(\d{1,2}:\d{2})", str(time_value))
            if not time_match:
                raise ValueError(f"Nieprawidłowy format czasu {time_value!r} dla {date}.")
            start, end = time_match.groups()
            if time_to_minutes(start) >= time_to_minutes(end):
                raise ValueError(f"Nieprawidłowy przedział czasu {time_value} dla {date}")

            status = item.get("status")
            reason = item.get("status_reason")
            source = item.get("status_source")
            if status:
                if status != "ODWOŁANE":
                    raise ValueError(f"Nieznany status wpisu {status} dla {date}")
                if not isinstance(reason, str) or not reason.strip():
                    raise ValueError(f"Brak powodu odwołania dla {date}: {title}")
                if source not in allowed_status_sources:
                    raise ValueError(f"Brak lub nieznane źródło statusu dla {date}: {title}")
            elif reason or source:
                raise ValueError(f"Rekord {date} {title} ma przyczynę/źródło statusu bez statusu ODWOŁANE.")

    total_items = sum(len(day["items"]) for day in days.values())
    print(f"Kontrola danych: {len(days)} dni, {total_items} bloków zajęć.")


def validate_pdf_page_coverage(page_count, parsed_page_count, weekly_page_count, parsed_day_count):
    """Nie pozwala opublikować częściowo odczytanego PDF."""
    if page_count < 1:
        raise RuntimeError("Źródłowy PDF nie zawiera żadnych stron.")
    if parsed_page_count != page_count:
        raise RuntimeError(
            f"Nie wszystkie strony PDF przeszły walidację: {parsed_page_count}/{page_count}."
        )
    if weekly_page_count < 0 or weekly_page_count > page_count:
        raise RuntimeError("Nieprawidłowa liczba stron tygodniowych w raporcie parsera.")
    if weekly_page_count == page_count and parsed_day_count != page_count * 7:
        raise RuntimeError(
            f"PDF tygodniowy: oczekiwano {page_count * 7} dat, odczytano {parsed_day_count}."
        )


def read_json_if_exists(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json_atomic(path, payload):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def write_push_payload(notifications):
    write_json_atomic(PUSH_PAYLOAD_FILE, {"notifications": notifications})


def merge_pending_notifications(pending, new_notifications):
    """Zachowuje wszystkie niewysłane powiadomienia i scala je bez duplikowania ID."""
    merged = []
    seen_ids = set()
    for notification in list(pending or []) + list(new_notifications or []):
        if not isinstance(notification, dict):
            raise ValueError("Nieprawidłowa pozycja w kolejce powiadomień Push.")
        identifier = notification.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError("Każde powiadomienie Push musi mieć niepuste ID.")
        if identifier not in seen_ids:
            seen_ids.add(identifier)
            merged.append(notification)
    return merged


def read_pending_notifications():
    payload = read_json_if_exists(PENDING_PUSH_FILE, {"notifications": []})
    if not isinstance(payload, dict) or not isinstance(payload.get("notifications", []), list):
        raise ValueError("Plik pending_push.json ma nieprawidłowy format.")
    return payload.get("notifications", [])


def write_pending_notifications(notifications, updated_at=None):
    payload = {"notifications": notifications}
    if updated_at:
        payload["updated_at"] = updated_at
    write_json_atomic(PENDING_PUSH_FILE, payload)


def source_identity_changed(old_payload, source_url, source_label):
    """Wykrywa zmianę identyfikatora/nazwy zasobu Moodle, również przy identycznym PDF."""
    if not isinstance(old_payload, dict):
        return False
    old_url = str(old_payload.get("source_url") or "").strip()
    old_label = str(old_payload.get("source_label") or "").strip()
    return bool(
        (old_url and old_url != str(source_url or "").strip())
        or (old_label and old_label != str(source_label or "").strip())
    )


def main():
    parser_version = ""
    if os.path.exists(PARSER_VERSION_FILE):
        with open(PARSER_VERSION_FILE, "r", encoding="utf-8") as handle:
            parser_version = handle.read().strip()
    parser_changed = parser_version != PARSER_VERSION

    url, label = find_bn_resource_link()
    print(f"Pobieranie planu z: {url} ({label})")
    response = requests.get(uncached_url(url), headers=HEADERS, timeout=45, allow_redirects=True)
    response.raise_for_status()
    pdf_bytes = response.content
    if b"%PDF-" not in pdf_bytes[:1024]:
        raise RuntimeError("Pobrany zasób nie wygląda na plik PDF — poprzedni plan pozostaje bez zmian.")
    current_hash = hashlib.sha256(pdf_bytes).hexdigest()

    old_payload = read_json_if_exists(OUTPUT_JSON, {"days": {}})
    old_days = old_payload.get("days") or {}
    source_changed = source_identity_changed(old_payload, url, label)

    old_hash = ""
    if os.path.exists(HASH_FILE):
        with open(HASH_FILE, "r", encoding="utf-8") as handle:
            old_hash = handle.read().strip()

    try:
        with open(UPDATE_SEQUENCE_FILE, "r", encoding="utf-8") as handle:
            update_sequence = max(0, int(handle.read().strip() or "0"))
    except (OSError, ValueError):
        update_sequence = 0

    publication_changed = bool(old_hash and (old_hash != current_hash or source_changed))
    if publication_changed:
        update_sequence += 1
    transition_id = f"{update_sequence}-{current_hash[:12]}"

    if old_hash == current_hash and not source_changed and not parser_changed and os.path.exists(OUTPUT_JSON):
        print("PDF, źródło i wersja parsera nie zmieniły się — pomijam przetwarzanie.")
        pending_notifications = read_pending_notifications()
        write_pending_notifications(pending_notifications)
        write_push_payload(pending_notifications)
        existing = read_json_if_exists(NOTIFICATIONS_JSON, {"changes": []})
        existing_changes = existing.get("changes", [])
        recent_changes = keep_recent_notifications(existing_changes, local_now())
        if len(recent_changes) != len(existing_changes):
            existing["changes"] = recent_changes
            write_json_atomic(NOTIFICATIONS_JSON, existing)
        return

    days_dict = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        if not pdf.pages:
            raise RuntimeError("Źródłowy PDF nie zawiera żadnych stron.")
        parsed_page_count = 0
        weekly_page_count = 0
        for page_number, page in enumerate(pdf.pages, start=1):
            weekly_days = parse_week_page(page)
            if weekly_days is not None:
                if len(weekly_days) != 7:
                    raise RuntimeError(f"Strona {page_number}: oczekiwano siedmiu dat w układzie tygodniowym.")
                weekly_page_count += 1
                for iso_date, day_obj in weekly_days.items():
                    if iso_date in days_dict:
                        raise RuntimeError(f"PDF zawiera więcej niż jedną stronę dla daty {iso_date}; przerwano zapis.")
                    days_dict[iso_date] = day_obj
                parsed_page_count += 1
                print(f"Strona {page_number}: zweryfikowano tydzień {min(weekly_days)} — {max(weekly_days)}.")
                continue

            page_words = page.extract_words(
                x_tolerance=2, y_tolerance=3, keep_blank_chars=False, use_text_flow=False
            )
            weekday_labels = extract_weekday_labels(page_words)
            if weekday_labels:
                raise RuntimeError(
                    f"Strona {page_number}: wykryto nagłówki dni {sorted(weekday_labels)}, "
                    "ale parser nie rozpoznał bezpiecznie wszystkich siedmiu kolumn."
                )

            page_text = page.extract_text() or ""
            red_frame_flags = extract_red_frame_flags(page_words, extract_red_status_boxes(page))
            iso_date, day_obj = parse_single_page(page_text, red_frame_flags)
            if not iso_date:
                raise RuntimeError(
                    f"Strona {page_number}: nie udało się przypisać treści PDF do daty. "
                    "Poprzedni plan pozostaje bez zmian."
                )
            if iso_date in days_dict:
                raise RuntimeError(f"PDF zawiera więcej niż jedną stronę dla daty {iso_date}; przerwano zapis.")
            day_obj = day_obj or {"mode": "STACJONARNE", "items": []}
            validate_day_source_text(iso_date, page_text, day_obj, red_frame_flags)
            days_dict[iso_date] = day_obj
            parsed_page_count += 1

        validate_pdf_page_coverage(len(pdf.pages), parsed_page_count, weekly_page_count, len(days_dict))

    validate_schedule(days_dict)
    now = local_now()
    now_text = now.strftime("%Y-%m-%d %H:%M")
    payload = {
        "last_updated": now_text,
        "source_label": label,
        "source_url": url,
        "source_sha256": current_hash,
        "parser_version": PARSER_VERSION,
        "days": days_dict,
    }

    # Zmiana samego parsera nie jest zmianą planu. Jeśli równocześnie zmienił się PDF,
    # porównujemy jednak stary i nowy plan, aby nie zgubić prawdziwej aktualizacji.
    previous = read_json_if_exists(NOTIFICATIONS_JSON, {"changes": []})
    history = keep_recent_notifications(previous.get("changes", []), now)
    parser_only_refresh = parser_changed and old_hash == current_hash and not source_changed
    current_notifications = build_update_notifications(
        old_days=old_days,
        new_days=days_dict,
        old_hash=old_hash,
        current_hash=current_hash,
        publication_changed=publication_changed,
        parser_only_refresh=parser_only_refresh,
        update_id=transition_id,
        created_at=now_text,
        source_label=label,
    )
    if parser_only_refresh or not old_days or not old_hash:
        print("Przeliczenie parsera / inicjalizacja danych — bez powiadomienia o zmianach.")
    elif publication_changed and not current_notifications:
        print("Wykryto nową publikację PDF, ale nie utworzono powiadomienia — sprawdź logikę diff.")

    known_ids = {item.get("id") for item in history}
    history.extend(item for item in current_notifications if item.get("id") not in known_ids)
    history = keep_recent_notifications(history, now)

    notifications = {
        "schema_version": 1,
        "update_id": transition_id,
        "last_updated": now_text,
        "changes": history,
    }

    pending_notifications = merge_pending_notifications(
        read_pending_notifications(),
        current_notifications,
    )
    write_pending_notifications(pending_notifications, now_text)

    write_json_atomic(OUTPUT_JSON, payload)
    write_json_atomic(NOTIFICATIONS_JSON, notifications)
    write_push_payload(pending_notifications)
    with open(HASH_FILE + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(current_hash)
    os.replace(HASH_FILE + ".tmp", HASH_FILE)
    with open(PARSER_VERSION_FILE + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(PARSER_VERSION)
    os.replace(PARSER_VERSION_FILE + ".tmp", PARSER_VERSION_FILE)
    with open(UPDATE_SEQUENCE_FILE + ".tmp", "w", encoding="utf-8") as handle:
        handle.write(str(update_sequence))
    os.replace(UPDATE_SEQUENCE_FILE + ".tmp", UPDATE_SEQUENCE_FILE)

    total_items = sum(len(day.get("items", [])) for day in days_dict.values())
    print(f"Zapisano {len(days_dict)} dni i {total_items} bloków. Nowe powiadomienia: {len(current_notifications)}.")


if __name__ == "__main__":
    main()
